"""The local web server: one page + a small JSON API on 127.0.0.1 only.

Security: the Host header must be 127.0.0.1:<port> / localhost:<port> (DNS rebinding), every /api call needs the
per-launch token from the page's <meta> tag in an X-Reachout-Token header (other websites cannot read it), foreign
Origin / cross-site requests are refused, and the page runs under a strict Content-Security-Policy. All data is put
into the page with textContent (business names, findings and replies are untrusted).
"""

import argparse
import json
import os
import queue
import re
import secrets
import socket
import sys
import threading
import time
import traceback
import webbrowser
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from reachout import (config, emailreplies, helpdesk, importers, learning, mailboxes, market, replies, reports, segment, scraper_exports, steer, store, unsubscribe, vault, warmup_list,
                      wa_accounts, writer)
from reachout.config import Settings, data_dir, in_window, iso, now_ist
from reachout.contacts import clean_email, phone_info
from reachout.mailwork import MailWorker, mailbox_stats, warmup_today
from reachout.sender import CHANNELS, Sender, queue_rows, sent_today

STATIC = Path(__file__).resolve().parent / "static"
_STATIC_FILES = {"app.js": "text/javascript; charset=utf-8", "app.css": "text/css; charset=utf-8",
                 "fonts/plusjakarta.woff2": "font/woff2", "fonts/dmsans.woff2": "font/woff2"}
_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
OUTCOMES = ("replied", "interested", "not_interested", "opted_out")


def mailbox_state_text(mb: dict[str, Any], stats: dict[str, Any] | None, now: datetime) -> str:
    """One plain line about what a mailbox is doing right now."""
    if mb.get("paused_reason"):
        return f"paused: {mb['paused_reason']}"
    if not mb.get("enabled"):
        return "off"
    if mb.get("role") == "warmup_partner":
        return "warm-up partner"
    if stats and stats.get("outreach_cap", 0) <= 0 and stats.get("day", 15) <= 14:
        return f"warming up - day {stats['day']} of 14, outreach from {stats.get('outreach_from', '')}"
    return "sending"


def body_limit(path: str) -> int:
    """Largest POST body: 1 MB, except the sheet upload (a base64 .xlsx), which may be 6 MB."""
    return 6_000_000 if path == "/api/ecom/upload" else 1_000_000


class ApiError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


# ====================================================================================================================
# background drafting
# ====================================================================================================================
class Drafter(threading.Thread):
    def __init__(self, settings: Settings) -> None:
        super().__init__(name="reachout-drafter", daemon=True)
        self.settings = settings
        self.jobs: queue.Queue[int] = queue.Queue()
        self.current = ""
        self.pending: set[int] = set()
        self.lock = threading.Lock()

    def add(self, lead_id: int) -> bool:
        """Queue a lead once: a second click while it is still waiting does not draft it twice."""
        with self.lock:
            if lead_id in self.pending:
                return False
            self.pending.add(lead_id)
        self.jobs.put(lead_id)
        return True

    def run(self) -> None:
        while True:
            lead_id = self.jobs.get()
            try:
                with store.db() as conn:
                    lead = store.get_lead(conn, lead_id)
                    if lead is None or lead["stage"] not in ("ready", "drafted", "approved"):
                        continue  # skipped, answered or contacted while it waited: leave it alone
                    self.current = lead["name"]
                    try:
                        writer.draft_first(conn, lead_id, self.settings.load())
                    except writer.DraftError as exc:
                        with conn:
                            conn.execute("UPDATE leads SET last_error = ? WHERE id = ?", (str(exc), lead_id))
            except Exception as exc:
                traceback.print_exc()
                with store.db() as conn, conn:
                    conn.execute("UPDATE leads SET last_error = ? WHERE id = ?", (f"drafting failed: {exc}", lead_id))
            finally:
                with self.lock:
                    self.pending.discard(lead_id)
                self.current = ""


# ====================================================================================================================
# hiring brands finder (Adzuna job search -> website / email check): one background run at a time
# ====================================================================================================================
class JobsRunner:
    """Runs "search then process" (or just "process") on one background thread; the page polls ``snapshot``."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.state: dict[str, Any] = {"running": False, "mode": "", "text": "", "last": "", "last_ecom": "", "error": "",
                                      "stopping": False, "progress": None}
        self._t0 = 0.0

    def snapshot(self, kind: str = "jobs") -> dict[str, Any]:
        """The state for the Hiring brands screen ("jobs") or the Amazon sellers screen ("ecom"): each has its own
        last-run text; ``progress`` (Amazon only) is a copy with the live stopping flag."""
        with self.lock:
            snap = dict(self.state)
            ecom_last = snap.pop("last_ecom", "")
            progress = snap.get("progress")
            if kind == "ecom":
                snap["last"] = ecom_last
                snap["progress"] = None if progress is None else {**progress, "stopping": bool(snap["stopping"])}
            else:
                snap.pop("progress", None)
            return snap

    def _on_event(self, mode: str, ev: dict[str, Any]) -> None:
        """Structured progress from ecomleads.process: add the mode, start time and a time-left estimate."""
        done, total = int(ev.get("done") or 0), int(ev.get("total") or 0)
        elapsed = time.monotonic() - self._t0
        eta = int(round(elapsed / done * max(0, total - done))) if done > 0 else None
        with self.lock:
            started = (self.state.get("progress") or {}).get("started_at") or iso()
            self.state["progress"] = {
                "mode": mode, "done": done, "total": total, "brand": str(ev.get("brand") or ""),
                "step": str(ev.get("step") or ""), "tally": dict(ev.get("tally") or {}),
                "recent": list(ev.get("recent") or [])[:30], "started_at": started, "eta_seconds": eta,
                "stopping": bool(self.state["stopping"])}

    def _set(self, **kw: Any) -> None:
        with self.lock:
            self.state.update(kw)

    def stopping(self) -> bool:
        with self.lock:
            return bool(self.state["stopping"])

    def stop(self) -> bool:
        with self.lock:
            if not self.state["running"]:
                return False
            self.state["stopping"] = True
            return True

    def start(self, mode: str, ids: list[int] | None = None, arg: str | None = None) -> bool:
        """False when a run is already going. ``ids`` (modes "find_email", "ecom_contacts") limits the check to those
        candidates; ``arg`` is the file path for "ecom_score"."""
        with self.lock:
            if self.state["running"]:
                return False
            self.state.update(running=True, mode=mode, text="starting...", error="", stopping=False, progress=None)
            self._t0 = time.monotonic()
        self.thread = threading.Thread(target=self._run, args=(mode, ids, arg), name="reachout-jobs", daemon=True)
        self.thread.start()
        return True

    def _maps(self, cfg: dict[str, Any]) -> Callable[[str, str, str], Any] | None:
        jobs = cfg["jobs"]
        if not jobs.get("maps_fallback"):
            return None

        def call(company: str, city: str, country: str) -> Any:
            from reachout import maps_lookup

            try:
                return maps_lookup.lookup(company, city, country, mapsscraper_dir=str(jobs.get("mapsscraper_dir") or ""),
                                          should_stop=self.stopping)
            except maps_lookup.MapsLookupError as exc:
                if self.stopping():
                    return None
                from reachout import jobleads

                raise jobleads.MapsUnavailable(str(exc)) from exc

        return call

    @staticmethod
    def _scrub(text: str, cfg: dict[str, Any]) -> str:
        """Never let a key or the app password reach the status text."""
        jobs = cfg.get("jobs") or {}
        for secret in (jobs.get("adzuna_app_key"), jobs.get("jooble_key"), jobs.get("careerjet_key"),
                       jobs.get("careerjet_affid"), (jobs.get("alerts") or {}).get("app_password"),
                       *((jobs.get(f"alerts_{n}") or {}).get("app_password") for n in range(2, 11))):
            if secret and len(str(secret)) >= 4:
                text = text.replace(str(secret), "...")
                if " " in str(secret) and len(str(secret).replace(" ", "")) >= 4:
                    text = text.replace(str(secret).replace(" ", ""), "...")
        return text

    @staticmethod
    def _line(label: str, out: dict[str, Any]) -> str:
        from reachout.config import plural
        extra = [plural(out[k], one, many) for k, one, many in (("agencies", "agency", "agencies"),
                                                                 ("recruiters", "recruiter", None),
                                                                 ("off_topic", "off-topic job", None)) if out.get(k)]
        line = f"{label}: {int(out.get('found') or 0)} found, {int(out.get('new') or 0)} new"
        line += f" ({', '.join(extra)})" if extra else ""
        if out.get("errors"):
            line += f", {plural(out['errors'], 'search', 'searches')} failed"
        return line

    def _alerts_line(self, out: dict[str, Any], cfg: dict[str, Any]) -> str:
        from reachout.config import plural
        line = (f"Job alerts: {plural(out.get('messages'), 'email')} read, {plural(out.get('jobs'), 'job')}, "
                f"{int(out.get('new') or 0)} new")
        extra = [plural(out[k], one, many) for k, one, many in (("agencies", "agency", "agencies"),
                                                                 ("recruiters", "recruiter", None)) if out.get(k)]
        if extra:
            line += f" ({', '.join(extra)})"
        errors = out.get("errors") or []
        if errors:
            line += " - " + self._scrub(str(errors[0])[:160], cfg)
        return line

    def _failed(self, label: str, exc: Exception, cfg: dict[str, Any]) -> str:
        message = self._scrub(str(exc) or type(exc).__name__, cfg)
        if message.lower().startswith(label.lower()):
            message = message[len(label):].strip()
        if not isinstance(exc, (ValueError,) + jobs_refusals()):
            traceback.print_exc()
            message = f"failed ({message[:120]})"
        return f"{label}: {message[:160]}"

    def _run_ecom(self, mode: str, ids: list[int] | None, arg: str | None) -> None:
        """E-commerce (Amazon sellers) runs: score one H10 file, or find websites / emails / phones. Same one-at-a-time
        slot as the hiring-brands runs, so Maps lookups never overlap."""
        try:
            import inspect

            from reachout import ecomleads, jobleads

            cfg = self.settings.load()
            jobs = cfg["jobs"]
            with store.db() as conn:
                jobleads.ensure_schema(conn)
                ecomleads.ensure_schema(conn)
                skip = list((cfg.get("ecom") or {}).get("skip_brands") or [])
                if mode == "ecom_score":
                    self._set(text="Scoring the file...")
                    self._on_event(mode, {"done": 0, "total": 1, "step": "Scoring the file"})
                    out = ecomleads.score_file(conn, Path(str(arg)), skip)
                    note = str(out.get("text") or "done")
                    self._on_event(mode, {"done": 1, "total": 1, "recent": []})
                else:
                    self._set(text="Checking the sellers...")
                    wanted = {"ids": ids or None, "progress": lambda text: self._set(text=str(text)[:200]),
                              "should_stop": self.stopping, "maps_on": bool(jobs.get("maps_fallback")),
                              "maps_cap": int(jobs.get("maps_daily_cap") or 0), "maps": self._maps(cfg), "cfg": cfg,
                              "maps_gap": float(jobs.get("maps_gap_seconds", 25) or 0),  # same spacing as Hiring brands
                              "events": lambda ev: self._on_event(mode, ev)}
                    accepted = inspect.signature(ecomleads.process).parameters
                    out = ecomleads.process(conn, **{k: v for k, v in wanted.items() if k in accepted})
                    note = str(out.get("text") or "done") if isinstance(out, dict) else str(out or "done")
            self._set(last_ecom=("Stopped. " if self.stopping() else "") + self._scrub(note, cfg), text="")
        except Exception as exc:  # shown on the page; never crashes the server
            if not isinstance(exc, ValueError):
                traceback.print_exc()
            self._set(error=self._scrub(str(exc), self.settings.load()) or type(exc).__name__, text="")
        finally:
            with self.lock:
                if self.state.get("progress"):  # a finished (or failed) run shows no brand / step any more
                    self.state["progress"] = {**self.state["progress"], "brand": "", "step": "", "stopping": False}
            self._set(running=False, stopping=False)

    def _run(self, mode: str, ids: list[int] | None = None, arg: str | None = None) -> None:
        if mode in ("ecom_score", "ecom_contacts"):
            return self._run_ecom(mode, ids, arg)
        lines: list[str] = []
        try:
            from reachout import jobleads

            cfg = self.settings.load()
            jobs = cfg["jobs"]
            with store.db() as conn:
                jobleads.ensure_schema(conn)

                def step(label: str, fn: Callable[..., Any]) -> None:
                    if self.stopping():
                        return
                    progress = lambda text: self._set(text=f"{label}: {str(text)[:180]}")  # noqa: E731
                    self._set(text=f"{label}: starting...")
                    try:
                        out = fn(conn, cfg, should_stop=self.stopping, progress=progress)
                        lines.append(self._alerts_line(out, cfg) if label == "Job alerts" else self._line(label, out))
                    except Exception as exc:  # one source failing never stops the others
                        lines.append(self._failed(label, exc, cfg))

                if mode == "search":
                    if jobs.get("adzuna_app_id") and jobs.get("adzuna_app_key"):
                        step("Adzuna", jobleads.search)
                    if str(jobs.get("jooble_key") or "").strip() or str(jobs.get("careerjet_key") or jobs.get("careerjet_affid") or "").strip():
                        from reachout import jobsources

                        if str(jobs.get("jooble_key") or "").strip():
                            step("Jooble", jobsources.search_jooble)
                        if str(jobs.get("careerjet_key") or jobs.get("careerjet_affid") or "").strip():
                            step("Careerjet", jobsources.search_careerjet)
                elif mode == "alerts":
                    from reachout import jobalerts

                    step("Job alerts", jobalerts.read_alerts)
                if not self.stopping():
                    self._set(text="Checking the new companies...")
                    only = {"ids": ids or []} if mode == "find_email" else {}
                    out = jobleads.process(conn, cfg, maps=self._maps(cfg), should_stop=self.stopping,
                                           progress=lambda text: self._set(text=str(text)[:200]), **only)
                    if out.get("text"):
                        lines.append(str(out["text"]))
            note = " · ".join(t for t in lines if t) or "done"
            self._set(last=("Stopped. " if self.stopping() else "") + self._scrub(note, cfg), text="")
        except Exception as exc:  # shown on the page; never crashes the server
            if not isinstance(exc, ValueError):
                traceback.print_exc()
            self._set(error=self._scrub(str(exc), self.settings.load()) or type(exc).__name__, text="")
        finally:
            self._set(running=False, stopping=False)


def jobs_refusals() -> tuple[type[BaseException], ...]:
    """Refusal exception types of the job sources that are installed (quiet, expected failures)."""
    found: list[type[BaseException]] = []
    for mod, name in (("jobleads", "AdzunaRefused"), ("jobsources", "SourceRefused")):
        try:
            found.append(getattr(__import__(f"reachout.{mod}", fromlist=[name]), name))
        except (ImportError, AttributeError):
            pass
    return tuple(t for t in found if isinstance(t, type) and issubclass(t, BaseException))


# ====================================================================================================================
# the API
# ====================================================================================================================
def _alert_accounts(jobs: dict[str, Any]) -> list[dict[str, str]]:
    """The Gmails job alerts can read (Gmail #1 plus the extra slots that are on), each with address and password."""
    return config.alert_accounts(jobs)


class App:
    def __init__(self, settings: Settings, sender: Sender, drafter: Drafter, token: str, port: int,
                 mailworker: MailWorker | None = None, learner: Any = None, unsub: Any = None,
                 email_reader: Any = None) -> None:
        self.settings = settings
        self.learner = learner
        self.unsub = unsub  # unsubscribe.Watcher (None in tests that do not need it)
        self.email_reader = email_reader or emailreplies.Reader(settings)  # email replies (30-minute timer in main)
        self.jobs_runner = JobsRunner(settings)
        self.sender = sender
        self.drafter = drafter
        self.mailworker = mailworker
        self.token = token
        self.port = port
        self.routes: list[tuple[str, re.Pattern[str], Callable[..., Any]]] = [
            ("GET", re.compile(r"/api/leads"), self.leads),
            ("GET", re.compile(r"/api/status"), self.status),
            ("GET", re.compile(r"/api/scraper_exports"), self.scraper_exports_list),
            ("GET", re.compile(r"/api/settings"), lambda body: self.settings.masked()),
            ("POST", re.compile(r"/api/settings"), self.save_settings),
            ("GET", re.compile(r"/api/followups"), self.followups),
            ("POST", re.compile(r"/api/followups/draft_all"), self.followups_draft_all),
            ("GET", re.compile(r"/api/learning"), self.learning_get),
            ("POST", re.compile(r"/api/learning/review"), self.learning_review),
            ("POST", re.compile(r"/api/lessons"), self.lesson_add),
            ("POST", re.compile(r"/api/lessons/(\d+)/(on|off|delete)"), self.lesson_action),
            ("GET", re.compile(r"/api/jobs"), self.jobs_get),
            ("GET", re.compile(r"/api/jobs/scorecard"), self.jobs_scorecard),
            ("POST", re.compile(r"/api/jobs/bulk"), self.jobs_bulk),
            ("POST", re.compile(r"/api/jobs/(\d+)/(not_brand|not_brand_undo)"), self.jobs_not_brand),
            ("POST", re.compile(r"/api/jobs/(search|process|stop|import|alerts|set_aside)"), self.jobs_action),
            ("POST", re.compile(r"/api/jobs/(\d+)/(website|restore|skip)"), self.jobs_candidate),
            ("GET", re.compile(r"/api/ecom"), self.ecom_get),
            ("GET", re.compile(r"/api/ecom/overview"), self.ecom_overview),
            ("GET", re.compile(r"/api/ecom/(\d+)"), self.ecom_detail),
            ("POST", re.compile(r"/api/ecom/(\d+)/contact"), self.ecom_contact),
            ("POST", re.compile(r"/api/ecom/add"), self.ecom_add),
            ("POST", re.compile(r"/api/ecom/upload"), self.ecom_upload),
            ("POST", re.compile(r"/api/ecom/export"), self.ecom_export),
            ("POST", re.compile(r"/api/ecom/template"), self.ecom_template),
            ("POST", re.compile(r"/api/ecom/run"), self.ecom_run),
            ("POST", re.compile(r"/api/ecom/bulk"), self.ecom_bulk),
            ("POST", re.compile(r"/api/ecom/skip_list"), self.ecom_skip_list),
            ("POST", re.compile(r"/api/ecom/(\d+)/(not_fit|not_fit_undo)"), self.ecom_not_fit),
            ("POST", re.compile(r"/api/import"), self.import_path),
            ("POST", re.compile(r"/api/export_needs_scan"), self.export_needs_scan),
            ("POST", re.compile(r"/api/draft"), self.draft),
            ("POST", re.compile(r"/api/messages/approve_many"), self.approve_many),
            ("POST", re.compile(r"/api/messages/(\d+)/(save|approve|unapprove|reject|retry|confirm)"), self.message),
            ("POST", re.compile(r"/api/leads/(\d+)/(outcome|followup|language|skip|unskip|report|email_bounced)"), self.lead_action),
            ("GET", re.compile(r"/api/mailboxes"), self.mailboxes_list),
            ("POST", re.compile(r"/api/mailboxes"), self.mailbox_save),
            ("POST", re.compile(r"/api/mailboxes/(\d+)/(test|pause|resume|enable|disable|delete)"), self.mailbox_action),
            ("GET", re.compile(r"/api/warmup_list"), self.warmup_list_get),
            ("POST", re.compile(r"/api/wa_accounts"), self.wa_account_add),
            ("POST", re.compile(r"/api/wa_accounts/(\d+)/(open|test|pause|resume|enable|disable|save|delete)"), self.wa_account_action),
            ("POST", re.compile(r"/api/warmup_list"), self.warmup_list_add),
            ("POST", re.compile(r"/api/warmup_list/(\d+)/(enable|disable|delete)"), self.warmup_list_action),
            ("GET", re.compile(r"/api/warmup_today"), self.warmup_today_get),
            ("POST", re.compile(r"/api/warmup_now"), self.warmup_now),
            ("POST", re.compile(r"/api/replies/check"), self.replies_check),
            ("GET", re.compile(r"/api/unsubscribe/script"), self.unsubscribe_script),
            ("POST", re.compile(r"/api/unsubscribe/test"), self.unsubscribe_test),
            ("POST", re.compile(r"/api/unsubscribe/check"), self.unsubscribe_check),
            ("GET", re.compile(r"/api/security"), self.security_status),
            ("POST", re.compile(r"/api/security/recovery_key"), self.security_recovery_key),
            ("POST", re.compile(r"/api/security/clear_exports"), self.security_clear_exports),
            ("POST", re.compile(r"/api/email_replies/test"), self.email_replies_test),
            ("POST", re.compile(r"/api/email_replies/check"), self.email_replies_check),
            ("POST", re.compile(r"/api/sender"), self.sender_action),
            ("POST", re.compile(r"/api/test_lead"), self.test_lead),
            ("POST", re.compile(r"/api/help"), self.help),
            ("POST", re.compile(r"/api/ai_test"), self.ai_test),
        ]
        self._help_lock = threading.Lock()
        self._help_last = 0.0

    # ---------------------------------------------------------------------------------------------- reads
    @staticmethod
    def _segment(body: Any) -> str:
        """``?segment=local|ecom|all`` (default all); anything else is a 400."""
        value = (body or {}).get("segment", "all") if isinstance(body, dict) else "all"
        if value not in ("local", "ecom", "all"):
            raise ApiError(400, "segment must be local, ecom or all")
        return str(value)

    def leads(self, body: Any) -> dict[str, Any]:
        seg = self._segment(body)
        clause, params = segment.segment_clause(seg)
        with store.db() as conn:
            leads = [store.lead_dict(r) for r in conn.execute(
                f"SELECT l.* FROM leads l WHERE {clause} ORDER BY l.priority = 0, l.priority, l.id", params)]
            by_lead: dict[int, list[dict[str, Any]]] = {}
            for row in conn.execute("SELECT * FROM messages WHERE status != 'rejected' ORDER BY id DESC"):
                by_lead.setdefault(row["lead_id"], []).append(dict(row))
            labels = {a["id"]: a["label"] for a in wa_accounts.list_all(conn)}
            unsubscribed = {int(r["lead_id"]): str(r["applied_at"] or "") for r in conn.execute(
                "SELECT lead_id, MAX(applied_at) AS applied_at FROM unsub_events "
                "WHERE lead_id IS NOT NULL AND applied_at IS NOT NULL GROUP BY lead_id")}
        for msgs in by_lead.values():
            for msg in msgs:
                msg.pop("ai_body", None)
                msg.pop("ai_subject", None)
                if msg.get("wa_account_id"):
                    msg["wa_account_label"] = labels.get(msg["wa_account_id"], "")
        cfg = self.settings.load()
        counts: dict[str, int] = {}
        for lead in leads:
            lead["market"] = market.market(lead)
            lead["segment"] = segment.segment_of(lead.get("source"))
            lead["email_blocked"] = bool(lead.get("email")) and not writer.email_usable(lead, cfg)
            lead["messages"] = by_lead.get(lead["id"], [])
            lead["display_name"] = writer.display_name(lead)
            lead["has_report"] = bool(lead.get("report_path"))
            lead.pop("report_path", None)
            lead.pop("unsub_token", None)  # the page has no use for it
            lead["unsubscribed_at"] = unsubscribed.get(lead["id"], "")  # when the lead's own email link was applied
            lead["pitch"] = importers.pitch_for(lead)
            lead["can_report"] = ((lead["pitch"] == "website" and bool(lead.get("findings"))
                                   and bool(lead.get("scan_dir") or lead["has_report"]))
                                  or (lead["pitch"] == segment.AMAZON_CODE and bool(reports.audit_rows(lead))))
            raw_extra = lead.get("extra") or {}
            lead["job_source"] = str(raw_extra.get("source_key") or "") if lead.get("source") == "jobs" else ""
            lead["extra"] = {k: v for k, v in raw_extra.items()
                             if k in ("facebook", "instagram", "youtube", "opening_hours")}
            counts[lead["stage"]] = counts.get(lead["stage"], 0) + 1
        return {"leads": leads, "counts": counts}

    def status(self, body: Any) -> dict[str, Any]:
        cfg = self.settings.load()
        now = now_ist()
        with store.db() as conn:
            today = {ch: sent_today(conn, ch, now) for ch in CHANNELS}
            waiting = {ch: len(queue_rows(conn, ch, cfg)) for ch in CHANNELS}
            log = [dict(r) for r in conn.execute("SELECT at, level, msg FROM log ORDER BY id DESC LIMIT 40")]
            boxes = self._mailbox_rows(conn, now)
            wa_rows = self._wa_rows(conn, cfg, now)
            wa_cap = wa_accounts.total_cap(conn)
            new_replies = conn.execute(
                "SELECT COUNT(*) FROM leads WHERE stage = 'replied' AND outcome_at IS NULL").fetchone()[0]
        return {
            "new_replies": int(new_replies),
            "wa_accounts": wa_rows,
            "max_wa_accounts": wa_accounts.MAX_ACCOUNTS,
            "mailboxes": [{"id": mb["id"], "label": mb["label"], "from_email": mb["from_email"], "role": mb["role"],
                           "state_text": mailbox_state_text(mb, mb.get("stats"), now)} for mb in boxes],
            "mail_worker": self._worker_snapshot(),
            "sender": self.sender.snapshot(),
            "replies": self.sender.snapshot().get("replies", {}),
            "sending_enabled": cfg["sending_enabled"],
            "test_mode": cfg["test_mode"],
            "in_window": in_window(cfg, now),
            "window": cfg["window"],
            "caps": {**cfg["caps"], "whatsapp": wa_cap},
            "channels": cfg["channels"],
            "followup_days": cfg["followup_days"],
            "today": today,
            "waiting": waiting,
            "drafting": {"queued": self.drafter.jobs.qsize(), "current": self.drafter.current},
            "sender_ready": bool(cfg["sender"].get("name") and cfg["sender"].get("business")),
            "gemini_key": bool(cfg["gemini"].get("api_key")),
            "ai_key": bool(writer.configured(cfg)),
            "unsubscribe": self._unsubscribe_status(cfg),
            "email_replies": {"last_at": self.email_reader.last_at, "last_summary": self.email_reader.last_summary},
            "log": log,
            "now": iso(now),
        }

    def _unsubscribe_status(self, cfg: dict[str, Any]) -> dict[str, Any]:
        if self.unsub is not None:
            return self.unsub.status()
        g = unsubscribe.group(cfg)  # no watcher (tests): same shape, nothing checked yet
        info: dict[str, Any] = {"configured": bool(str(g.get("url") or "").strip()),
                                "verified": bool(unsubscribe.active_url(cfg)), "last_at": "", "found": 0,
                                "applied_total": 0, "unknown": 0, "error": "", "test_click_at": "", "running": False}
        with store.db() as conn:
            info.update(unsubscribe.counts(conn, str(g.get("test_token") or "")))
        return info

    def _wa_rows(self, conn: Any, cfg: dict[str, Any], now: datetime) -> list[dict[str, Any]]:
        accounts = wa_accounts.list_all(conn)
        snap = self.sender.snapshot()
        due = snap.get("wa_next_due") or {}
        windows = snap.get("wa_accounts") or {}
        rows = queue_rows(conn, "whatsapp", cfg)
        waiting = [r for r in rows if r["kind"] == "follow_up"]
        first = wa_accounts.first_accounts(conn, {r["lead_id"] for r in waiting}) if waiting else {}
        out = []
        for acc in accounts:
            win = windows.get(str(acc["id"])) or {}
            out.append({
                "id": acc["id"], "label": acc["label"], "enabled": acc["enabled"], "daily_max": acc["daily_max"],
                "paused_reason": acc["paused_reason"], "sent_today": wa_accounts.sent_today(conn, acc["id"], now),
                "followups_waiting": sum(1 for r in waiting if first.get(r["lead_id"]) == acc["id"]),
                "next_due": due.get(str(acc["id"]), "") or "", "wa": win.get("wa", "") or "",
                "wa_detail": win.get("detail", "") or "",
                "is_original": acc["profile"] == wa_accounts.ORIGINAL_PROFILE,
            })
        return out

    def _worker_snapshot(self) -> dict[str, Any]:
        return self.mailworker.snapshot() if self.mailworker else {"busy": "", "last_test": ""}

    def _mailbox_rows(self, conn: Any, now: datetime) -> list[dict[str, Any]]:
        try:
            stats = mailbox_stats(conn, now, self.mailworker)
        except Exception:
            traceback.print_exc()
            stats = {}
        return [{**mailboxes.public(mb), "stats": stats.get(mb["id"])} for mb in mailboxes.list_all(conn)]

    def mailboxes_list(self, body: Any) -> dict[str, Any]:
        now = now_ist()
        with store.db() as conn:
            rows = self._mailbox_rows(conn, now)
        return {"mailboxes": rows, "presets": mailboxes.PRESETS, "max_outreach": mailboxes.MAX_OUTREACH,
                "max_partners": mailboxes.MAX_PARTNERS, "worker": self._worker_snapshot(),
                "next_due": self.sender.snapshot().get("mb_next_due", {})}

    def mailbox_save(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ApiError(400, "the mailbox must be an object")
        with store.db() as conn:
            try:
                mb_id = mailboxes.save(conn, body)
            except mailboxes.MailboxError as exc:
                raise ApiError(400, str(exc)) from exc
            store.log(conn, "info", f"mailbox {mb_id} saved")
            conn.commit()
        return {"ok": True, "id": mb_id}

    def mailbox_action(self, body: Any, mb_id: str, action: str) -> dict[str, Any]:
        number = int(mb_id)
        with store.db() as conn:
            if mailboxes.get(conn, number) is None:
                raise ApiError(404, "mailbox not found")
            try:
                if action == "test":
                    if self.mailworker is None:
                        raise ApiError(409, "the mail helper is not running")
                    self.mailworker.commands.put(("test", number))
                elif action == "pause":
                    mailboxes.set_state(conn, number, paused_reason="paused by you")
                elif action == "resume":
                    mailboxes.set_state(conn, number, paused_reason="")
                elif action in ("enable", "disable"):
                    mailboxes.set_state(conn, number, enabled=action == "enable")
                else:
                    mailboxes.delete(conn, number)
            except mailboxes.MailboxError as exc:
                raise ApiError(400, str(exc)) from exc
            store.log(conn, "info", f"mailbox {number}: {action}")
            conn.commit()
        return {"ok": True}

    def wa_account_add(self, body: Any) -> dict[str, Any]:
        body = body if isinstance(body, dict) else {}
        with store.db() as conn:
            try:
                kwargs: dict[str, Any] = {"label": str(body.get("label") or "")}
                if body.get("daily_max") not in (None, ""):
                    kwargs["daily_max"] = body["daily_max"]
                acc_id = wa_accounts.add(conn, **kwargs)
            except wa_accounts.WaAccountError as exc:
                raise ApiError(400, str(exc)) from exc
            store.log(conn, "info", f"WhatsApp number {acc_id} added")
            conn.commit()
        return {"ok": True, "id": acc_id}

    def wa_account_action(self, body: Any, acc_id: str, action: str) -> dict[str, Any]:
        number = int(acc_id)
        body = body if isinstance(body, dict) else {}
        with store.db() as conn:
            if wa_accounts.get(conn, number) is None:
                raise ApiError(404, "WhatsApp number not found")
            try:
                if action in ("open", "test") and not wa_accounts.get(conn, number)["enabled"]:
                    raise ApiError(400, "Turn this number on first.")
                if action == "open":
                    self.sender.commands.put(("open_wa", number))
                elif action == "test":
                    self.sender.commands.put(("test_wa", (number, f"Reachout self-test {now_ist():%H:%M:%S}: WhatsApp sending works.")))
                elif action == "pause":
                    wa_accounts.set_state(conn, number, paused_reason="paused by you")
                elif action == "resume":
                    wa_accounts.set_state(conn, number, paused_reason="")
                elif action in ("enable", "disable"):
                    wa_accounts.set_state(conn, number, enabled=action == "enable")
                elif action == "save":
                    wa_accounts.update(conn, number, label=body.get("label"), daily_max=body.get("daily_max"))
                else:
                    wa_accounts.delete(conn, number)
            except wa_accounts.WaAccountError as exc:
                raise ApiError(400, str(exc)) from exc
            store.log(conn, "info", f"WhatsApp number {number}: {action}")
            conn.commit()
        return {"ok": True}

    # ---------------------------------------------------------------------------------------------- warm-up list
    def warmup_list_get(self, body: Any) -> dict[str, Any]:
        q = body if isinstance(body, dict) else {}
        try:
            offset = max(0, int(q.get("offset") or 0))
        except (TypeError, ValueError):
            offset = 0
        with store.db() as conn:
            out = warmup_list.list_all(conn, search=str(q.get("search") or "")[:200], limit=100, offset=offset)
        return {**out, "offset": offset, "page": 100, "manual": bool(self.settings.load().get("warmup", {}).get("manual", True))}

    def warmup_list_add(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict) or not str(body.get("text") or "").strip():
            raise ApiError(400, "Paste at least one email address")
        text = str(body["text"])
        if len(text) > 500_000:
            raise ApiError(400, "Too many at once: paste up to about 20,000 addresses at a time, then paste the rest again")
        with store.db() as conn:
            out = warmup_list.add_many(conn, text)
            store.log(conn, "info", f"warm-up list: {out['added']} added, {len(out['refused'])} refused")
            conn.commit()
        return out

    def warmup_list_action(self, body: Any, contact_id: str, action: str) -> dict[str, Any]:
        number = int(contact_id)
        with store.db() as conn:
            if not conn.execute("SELECT 1 FROM warmup_contacts WHERE id = ?", (number,)).fetchone():
                raise ApiError(404, "that address is not on the list")
            if action == "delete":
                warmup_list.delete(conn, number)
            else:
                warmup_list.set_enabled(conn, number, action == "enable")
        return {"ok": True}

    def warmup_now(self, body: Any) -> dict[str, Any]:
        if self.mailworker is None:
            raise ApiError(409, "the mail helper is not running")
        self.mailworker.commands.put(("warmup_now", None))
        return {"ok": True}

    def warmup_today_get(self, body: Any) -> dict[str, Any]:
        with store.db() as conn:
            return {"rows": warmup_today(conn, now_ist(), limit=50)}

    def _due_followups(self, conn: Any, cfg: dict[str, Any], now: datetime, seg: str = "all") -> list[dict[str, Any]]:
        """Leads whose one follow-up is due, each with the channel it would use and a short reason when not email."""
        due: list[dict[str, Any]] = []
        rows = conn.execute(
            "SELECT l.id, l.name, l.category, l.phone_raw, l.email, l.source, m.channel, m.sent_at FROM leads l "
            "JOIN messages m ON m.lead_id = l.id AND m.kind = 'first' AND m.status = 'sent' "
            "WHERE l.stage = 'contacted' AND NOT EXISTS (SELECT 1 FROM messages f WHERE f.lead_id = l.id "
            "AND f.kind = 'follow_up' AND f.status != 'rejected') ORDER BY m.sent_at"
        ).fetchall()
        for r in rows:
            if seg != "all" and segment.segment_of(r["source"]) != seg:
                continue
            try:
                sent = datetime.fromisoformat(r["sent_at"])
            except (TypeError, ValueError):
                continue
            days = int(cfg["followup_days"].get(r["channel"], 3))
            if sent + timedelta(days=days) <= now:
                lead = store.get_lead(conn, r["id"])
                channel, note = writer.followup_channel(conn, lead, {"channel": r["channel"]}, cfg) if lead else (r["channel"], "")
                due.append({**dict(r), "segment": segment.segment_of(r["source"]), "days_since": (now - sent).days, "followup_channel": channel, "note": note})
        return due

    def followups(self, body: Any) -> dict[str, Any]:
        seg = self._segment(body)
        clause, seg_params = segment.segment_clause(seg)
        only = f"AND l.id IN (SELECT l.id FROM leads l WHERE {clause}) "
        cfg = self.settings.load()
        now = now_ist()
        with store.db() as conn:
            due = self._due_followups(conn, cfg, now, seg)
            stats = [dict(r) for r in conn.execute(
                "SELECT m.channel, m.angle, COUNT(*) AS sent, "
                "SUM(l.stage IN ('replied', 'interested', 'not_interested', 'opted_out')) AS replied, "
                "SUM(l.stage = 'interested') AS interested FROM messages m JOIN leads l ON l.id = m.lead_id "
                "WHERE m.kind = 'first' AND m.status = 'sent' AND m.source != 'legacy' AND l.is_test = 0 "
                f"{only}GROUP BY m.channel, m.angle ORDER BY m.channel, sent DESC", seg_params
            )]
        return {"due": due, "stats": stats}

    # ---------------------------------------------------------------------------------------------- hiring brands
    @staticmethod
    def _jobleads() -> Any:
        try:
            from reachout import jobleads
        except ImportError as exc:
            raise ApiError(503, "the hiring-brands finder is not installed in this copy of Reachout") from exc
        return jobleads

    def jobs_get(self, body: Any) -> dict[str, Any]:
        jl = self._jobleads()
        cfg = self.settings.load()
        status = str((body or {}).get("status") or "") or None
        with store.db() as conn:
            jl.ensure_schema(conn)
            candidates = jl.list_candidates(conn, status)
            sightings = jl.sightings_for(conn, [int(c["id"]) for c in candidates])
            for cand in candidates:
                key = jl.source_key(cand.get("found_via") or "", cand.get("found_platform") or "")
                seen = sightings.get(int(cand["id"])) or [key]
                cand.update(source_key=key, source_group=jl.source_group(key), seen_by=max(1, len(seen)), seen_list=seen)
            counts = jl.counts(conn)
            stats = self._job_stats(conn, jl)
            used = jl.maps_used_today(conn)
            flagged = jl.flagged_leads(conn)
        jobs = cfg["jobs"]
        return {"running": self.jobs_runner.snapshot(), "counts": counts, "candidates": candidates,
                "maps_used_today": used, "maps_cap": int(jobs.get("maps_daily_cap") or 0),
                "maps_on": bool(jobs.get("maps_fallback")),
                "key_set": bool(jobs.get("adzuna_app_id") and jobs.get("adzuna_app_key")),
                "sources": self._job_sources(cfg), "found_via": self._found_via(), **stats,
                "set_aside": {"count": len(flagged), "items": flagged}}

    @staticmethod
    def _job_sources(cfg: dict[str, Any]) -> dict[str, Any]:
        jobs = cfg["jobs"]
        alerts = jobs.get("alerts") or {}
        used = {"jooble": 0, "careerjet": 0}
        try:
            from reachout import jobsources

            with store.db() as conn:
                for name in used:
                    used[name] = int(jobsources.calls_today(conn, name))
        except ImportError:
            pass
        except Exception:
            traceback.print_exc()
        return {
            "adzuna": {"configured": bool(jobs.get("adzuna_app_id") and jobs.get("adzuna_app_key"))},
            "jooble": {"configured": bool(str(jobs.get("jooble_key") or "").strip()), "calls_today": used["jooble"],
                       "cap": int(jobs.get("jooble_daily_cap") or 0)},
            "careerjet": {"configured": bool(str(jobs.get("careerjet_key") or jobs.get("careerjet_affid") or "").strip()),
                          "calls_today": used["careerjet"], "cap": int(jobs.get("careerjet_daily_cap") or 0)},
            "alerts": {"configured": bool(alerts.get("on") and _alert_accounts(jobs))},
        }

    @staticmethod
    def _job_stats(conn: Any, jl: Any) -> dict[str, Any]:
        """counts_by_source / counts_by_country / gmails over ALL candidates (no status filter)."""
        by_source = dict.fromkeys(jl.SOURCE_KEYS, 0)
        by_country = {"IN": 0, "US": 0}
        gmails: dict[str, int] = {}
        for r in conn.execute("SELECT found_via, found_platform, found_gmail, country FROM job_candidates"):
            key = jl.source_key(r["found_via"] or "", r["found_platform"] or "")
            by_source[key] = by_source.get(key, 0) + 1
            country = str(r["country"] or "").upper()
            by_country[country] = by_country.get(country, 0) + 1
            if (r["found_via"] or "") == "alerts":
                gmail = str(r["found_gmail"] or "")
                gmails[gmail] = gmails.get(gmail, 0) + 1
        return {"counts_by_source": by_source, "counts_by_country": by_country, "gmails": gmails}

    def jobs_scorecard(self, body: Any) -> dict[str, Any]:
        self._jobleads()
        from reachout import jobstats

        with store.db() as conn:
            self._jobleads().ensure_schema(conn)
            return {"rows": jobstats.scorecard(conn)}

    def jobs_bulk(self, body: Any) -> dict[str, Any]:
        jl = self._jobleads()
        body = body if isinstance(body, dict) else {}
        ids, action = body.get("ids"), body.get("action")
        if action not in ("set_aside", "find_email", "not_brand"):
            raise ApiError(400, "action must be set_aside, find_email or not_brand")
        if (not isinstance(ids, list) or not ids or len(ids) > 500
                or not all(isinstance(i, int) and not isinstance(i, bool) and 0 < i < 2**62 for i in ids)):
            raise ApiError(400, "ids must be a list of 1 to 500 numbers")
        ids = sorted(set(ids))
        if action == "find_email":
            if not self.jobs_runner.start("find_email", ids):
                raise ApiError(409, "a search is already running - wait for it or press Stop")
            return {"ok": True, "changed": 0, "message": "Looking for emails for the selected companies - watch the progress line."}
        if self.jobs_runner.snapshot()["running"]:
            raise ApiError(409, "a search is running - wait for it or press Stop first")
        with store.db() as conn:
            jl.ensure_schema(conn)
            if action == "set_aside":
                changed = int(jl.set_aside_many(conn, ids))
            else:
                changed = sum(1 for i in ids if jl.mark_not_brand(conn, i))
        what = "set aside" if action == "set_aside" else "marked as not a brand"
        return {"ok": True, "changed": changed, "message": f"{changed} of {len(ids)} {what}."}

    def jobs_not_brand(self, body: Any, cid: str, action: str) -> dict[str, Any]:
        jl = self._jobleads()
        if self.jobs_runner.snapshot()["running"]:
            raise ApiError(409, "a search is running - wait for it or press Stop first")
        with store.db() as conn:
            jl.ensure_schema(conn)
            changed = jl.mark_not_brand(conn, int(cid)) if action == "not_brand" else jl.undo_not_brand(conn, int(cid))
        if changed:
            return {"ok": True, "changed": 1, "message": "Marked as not a brand." if action == "not_brand" else "Restored."}
        why = ("already imported or already marked - nothing changed" if action == "not_brand"
               else "this company is not marked as not a brand - nothing changed")
        return {"ok": True, "changed": 0, "message": why}

    @staticmethod
    def _found_via() -> dict[str, int]:
        try:
            with store.db() as conn:
                return {str(r[0] or ""): int(r[1]) for r in
                        conn.execute("SELECT found_via, COUNT(*) FROM job_candidates GROUP BY found_via")}
        except Exception:  # no table yet (or an older copy without the column)
            return {}

    def jobs_action(self, body: Any, action: str) -> dict[str, Any]:
        jl = self._jobleads()
        body = body if isinstance(body, dict) else {}
        if action == "stop":
            return {"ok": True, "stopping": self.jobs_runner.stop()}
        if action == "set_aside":
            ids = body.get("lead_ids")
            if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
                raise ApiError(400, "lead_ids must be a list of numbers")
            with store.db() as conn:
                jl.ensure_schema(conn)
                return {"ok": True, **jl.set_aside(conn, ids)}
        if action == "import":
            ids = body.get("ids")
            if ids is not None and (not isinstance(ids, list)
                                    or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids)):
                raise ApiError(400, "ids must be a list of numbers")
            with store.db() as conn:
                jl.ensure_schema(conn)
                result = dict(jl.import_ready(conn, ids))
            result["batch"] = result.get("batch") or f"jobs-{now_ist().date().isoformat()}"
            return {"ok": True, **result}
        jobs = self.settings.load()["jobs"]
        if action == "search" and not any(v["configured"] for k, v in self._job_sources({"jobs": jobs}).items()
                                          if k != "alerts"):
            raise ApiError(400, "Add at least one job-site key (Adzuna, Jooble or Careerjet) or set up job alerts "
                                "in Search settings")
        if action == "alerts":
            al = jobs.get("alerts") or {}
            if not al.get("on"):
                raise ApiError(400, "Job alerts are switched off - tick it in Search settings first")
            if not _alert_accounts(jobs):
                raise ApiError(400, "Add the Gmail address and its app password in Search settings first")
        if not self.jobs_runner.start(action):
            raise ApiError(409, "a search is already running - wait for it or press Stop")
        return {"ok": True, "started": action}

    def jobs_candidate(self, body: Any, cid: str, action: str) -> dict[str, Any]:
        jl = self._jobleads()
        body = body if isinstance(body, dict) else {}
        if self.jobs_runner.snapshot()["running"]:
            raise ApiError(409, "a search is running - wait for it or press Stop first")
        with store.db() as conn:
            jl.ensure_schema(conn)
            if action == "website":
                url = str(body.get("url") or "").strip()
                if not url or len(url) > 300 or any(c.isspace() for c in url):
                    raise ApiError(400, "type the company's website address (for example acme.com)")
                try:
                    jl.set_website(conn, int(cid), url)
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
            elif action == "restore":
                jl.restore(conn, int(cid))
            else:
                jl.skip(conn, int(cid))
        return {"ok": True}


    # ---------------------------------------------------------------------------------------------- e-commerce (Amazon sellers)
    @staticmethod
    def _ecomleads() -> Any:
        try:
            from reachout import ecomleads
        except ImportError as exc:
            raise ApiError(503, "the Amazon sellers finder is not installed in this copy of Reachout") from exc
        return ecomleads

    @staticmethod
    def _downloads_dir() -> Path:
        return Path.home() / "Downloads"

    @staticmethod
    def _check_ids(ids: Any) -> list[int]:
        if (not isinstance(ids, list) or not ids or len(ids) > 500
                or not all(isinstance(i, int) and not isinstance(i, bool) and 0 < i < 2**62 for i in ids)):
            raise ApiError(400, "ids must be a list of 1 to 500 numbers")
        return sorted(set(ids))

    @staticmethod
    def _ecom_file(raw: Any) -> Path:
        """An existing .xlsx / .csv file on this computer: no folders, no network (UNC) paths."""
        if not isinstance(raw, str) or not raw.strip() or len(raw) > 500 or "\x00" in raw:
            raise ApiError(400, "choose the Helium 10 export file (.xlsx or .csv)")
        text = raw.strip().strip('"')
        if text.startswith(("\\\\", "//")):
            raise ApiError(400, "network paths are not allowed - copy the file to this computer first")
        path = Path(text)
        if not path.is_absolute():
            raise ApiError(400, "type the full path of the file, for example C:\\Users\\you\\Downloads\\export.xlsx")
        if path.suffix.lower() not in (".xlsx", ".csv"):
            raise ApiError(400, "the file must be .xlsx or .csv")
        try:
            real = path.resolve()
            if str(real).startswith("\\\\") or not real.is_file():
                raise ApiError(400, "that file was not found (or it is a folder / network path)")
        except OSError as exc:
            raise ApiError(400, "that file could not be opened") from exc
        return real

    def ecom_get(self, body: Any) -> dict[str, Any]:
        el = self._ecomleads()
        jl = self._jobleads()
        cfg = self.settings.load()
        status = str((body or {}).get("status") or "") or None
        with store.db() as conn:
            jl.ensure_schema(conn)
            el.ensure_schema(conn)
            candidates = [dict(c) for c in el.list_candidates(conn, status)]
            counts = el.counts(conn)
            used = jl.maps_used_today(conn)
        for cand in candidates:
            found = cand.get("findings")
            if isinstance(found, str):
                try:
                    found = json.loads(found or "[]")
                except ValueError:
                    found = []
            cand["findings"] = found if isinstance(found, list) else []
        try:
            latest = el.latest_h10_file(self._downloads_dir())
        except OSError:
            latest = None
        jobs = cfg["jobs"]
        running = self.jobs_runner.snapshot("ecom")
        progress = running.pop("progress", None)
        return {"running": running, "progress": progress, "counts": counts, "candidates": candidates,
                "latest_file": str(latest) if latest else None,
                "skip_list": list((cfg.get("ecom") or {}).get("skip_brands") or []),
                "maps_used_today": used, "maps_cap": int(jobs.get("maps_daily_cap") or 0),
                "maps_on": bool(jobs.get("maps_fallback"))}

    def ecom_overview(self, body: Any) -> dict[str, Any]:
        from reachout import jobstats

        jl = self._jobleads()
        el = self._ecomleads()
        with store.db() as conn:
            jl.ensure_schema(conn)
            el.ensure_schema(conn)
            return jobstats.overview(conn)

    def ecom_run(self, body: Any) -> dict[str, Any]:
        self._ecomleads()
        body = body if isinstance(body, dict) else {}
        path = self._ecom_file(body.get("path"))
        if not self.jobs_runner.start("ecom_score", arg=str(path)):
            raise ApiError(409, "a search is already running - wait for it or press Stop")
        return {"ok": True, "started": "ecom_score"}

    def ecom_bulk(self, body: Any) -> dict[str, Any]:
        el = self._ecomleads()
        body = body if isinstance(body, dict) else {}
        action = body.get("action")
        if action not in ("find_contacts", "not_fit", "import"):
            raise ApiError(400, "action must be find_contacts, not_fit or import")
        ids = self._check_ids(body.get("ids"))
        if action == "find_contacts":
            if not self.jobs_runner.start("ecom_contacts", ids):
                raise ApiError(409, "a search is already running - wait for it or press Stop")
            return {"ok": True, "changed": 0, "message": "Looking for websites and contacts for the selected sellers - watch the progress line."}
        if self.jobs_runner.snapshot()["running"]:
            raise ApiError(409, "a search is running - wait for it or press Stop first")
        with store.db() as conn:
            el.ensure_schema(conn)
            if action == "not_fit":
                changed = sum(1 for i in ids if el.mark_not_fit(conn, i))
                return {"ok": True, "changed": changed, "message": f"{changed} of {len(ids)} marked as not a fit."}
            result = dict(el.import_ready(conn, ids))
        imported = int(result.get("imported") or 0)
        return {"ok": True, "changed": imported, "message": f"{imported} of {len(ids)} imported as leads.", **result}

    # ------------------------------------------------------------------ detail, typed contacts, sheets, Excel
    @staticmethod
    def _uploads_dir() -> Path:
        return data_dir() / "uploads"

    @staticmethod
    def _open_file(path: Path) -> None:
        """Open a finished file in its program (Excel). Never fails the request."""
        opener = getattr(os, "startfile", None)
        if opener is not None:
            try:
                opener(str(path))
            except OSError:
                pass

    def _busy_409(self) -> None:
        if self.jobs_runner.snapshot()["running"]:
            raise ApiError(409, "a search is running - wait for it or press Stop first")

    def ecom_detail(self, body: Any, cid: str) -> dict[str, Any]:
        el = self._ecomleads()
        with store.db() as conn:
            el.ensure_schema(conn)
            detail = el.brand_detail(conn, int(cid))
        if detail is None:
            raise ApiError(404, "no such brand")
        return detail

    def ecom_contact(self, body: Any, cid: str) -> dict[str, Any]:
        el = self._ecomleads()
        if not isinstance(body, dict):
            raise ApiError(400, "send the contact details as a JSON object")
        self._busy_409()
        with store.db() as conn:
            try:
                return el.set_contact(conn, int(cid), body)
            except LookupError as exc:
                raise ApiError(404, "no such brand") from exc
            except ValueError as exc:
                raise ApiError(400, str(exc)) from exc

    def ecom_add(self, body: Any, *_: str) -> dict[str, Any]:
        el = self._ecomleads()
        if not isinstance(body, dict):
            raise ApiError(400, "send the brand as a JSON object")
        self._busy_409()
        with store.db() as conn:
            try:
                return el.add_manual_brand(conn, body)
            except ValueError as exc:
                raise ApiError(400, str(exc)) from exc

    def ecom_upload(self, body: Any, *_: str) -> dict[str, Any]:
        import base64
        import binascii
        import uuid

        el = self._ecomleads()
        if not isinstance(body, dict):
            raise ApiError(400, "send the file as a JSON object")
        name = str(body.get("name") or "")
        suffix = Path(name).suffix.lower()
        if suffix not in (".xlsx", ".csv"):
            raise ApiError(400, "the file must be .xlsx or .csv (in Excel: Save as - Excel Workbook)")
        data_b64 = body.get("data_b64")
        if not isinstance(data_b64, str) or not data_b64:
            raise ApiError(400, "no file was sent")
        try:
            raw = base64.b64decode(data_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ApiError(400, "the file could not be read") from exc
        if not raw:
            raise ApiError(400, "the file is empty")
        if len(raw) > 4_500_000:
            raise ApiError(413, "the file is too big (more than 4 MB) - split it into smaller files")
        self._busy_409()
        folder = self._uploads_dir()
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / f"upload-{uuid.uuid4().hex}{suffix}"
        try:
            tmp.write_bytes(raw)
            with store.db() as conn:
                try:
                    out = el.import_sheet(conn, tmp)
                except ValueError as exc:
                    raise ApiError(400, str(exc)) from exc
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        return {"ok": True, **out}

    def ecom_export(self, body: Any, *_: str) -> dict[str, Any]:
        from reachout import ecom_export

        el = self._ecomleads()
        ids = (body or {}).get("ids") if isinstance(body, dict) else None
        if (not isinstance(ids, list) or not ids or len(ids) > 2000
                or not all(isinstance(i, int) and not isinstance(i, bool) and 0 < i < 2**62 for i in ids)):
            raise ApiError(400, "ids must be a list of 1 to 2000 numbers")
        with store.db() as conn:
            el.ensure_schema(conn)
            try:
                path, count = ecom_export.export_xlsx(conn, ids, self._downloads_dir())
            except ValueError as exc:
                raise ApiError(400, str(exc)) from exc
            except OSError as exc:
                raise ApiError(400, "the Excel file could not be saved in Downloads - close it if it is open") from exc
        self._open_file(path)
        return {"ok": True, "path": str(path), "count": count}

    def ecom_template(self, body: Any, *_: str) -> dict[str, Any]:
        from reachout import ecom_export

        self._ecomleads()
        try:
            path = ecom_export.write_template(self._downloads_dir())
        except OSError as exc:
            raise ApiError(400, "the template could not be saved in Downloads") from exc
        self._open_file(path)
        return {"ok": True, "path": str(path)}

    def ecom_not_fit(self, body: Any, cid: str, action: str) -> dict[str, Any]:
        el = self._ecomleads()
        if self.jobs_runner.snapshot()["running"]:
            raise ApiError(409, "a search is running - wait for it or press Stop first")
        with store.db() as conn:
            el.ensure_schema(conn)
            changed = el.mark_not_fit(conn, int(cid)) if action == "not_fit" else el.undo_not_fit(conn, int(cid))
        if changed:
            return {"ok": True, "changed": 1, "message": "Marked as not a fit." if action == "not_fit" else "Restored."}
        why = ("already imported or already marked - nothing changed" if action == "not_fit"
               else "this seller is not marked as not a fit - nothing changed")
        return {"ok": True, "changed": 0, "message": why}

    def ecom_skip_list(self, body: Any) -> dict[str, Any]:
        brands = (body or {}).get("brands") if isinstance(body, dict) else None
        if (not isinstance(brands, list) or len(brands) > 200
                or not all(isinstance(b, str) and 0 < len(b.strip()) <= 80 for b in brands)):
            raise ApiError(400, "brands must be a list of up to 200 short names")
        clean: list[str] = []
        seen: set[str] = set()
        for b in brands:
            name = " ".join(b.split())
            if name.casefold() not in seen:
                seen.add(name.casefold())
                clean.append(name)
        self.settings.update({"ecom": {"skip_brands": clean}})
        return {"ok": True, "skip_list": clean}

    # ---------------------------------------------------------------------------------------------- learning
    def _learning_segment(self, body: Any) -> str:
        """Lessons are kept per segment: ecom stays apart, local and all both mean the local-business lessons."""
        return "ecom" if self._segment(body) == "ecom" else "local"

    def learning_get(self, body: Any) -> dict[str, Any]:
        lseg = self._learning_segment(body)
        cfg = self.settings.load()
        running = bool(self.learner and self.learner.status().get("running"))
        with store.db() as conn:
            out = learning.summary(conn, cfg, running=running, segment=lseg)
        out["segment"] = lseg
        if self.learner is not None:
            out["learner"] = self.learner.status()
        return out

    def learning_review(self, body: Any) -> dict[str, Any]:
        body = body if isinstance(body, dict) else {}
        which = body.get("market")
        if which in (None, ""):
            which = None
        elif which not in learning.MARKETS:
            raise ApiError(400, "market must be india or intl")
        cfg = self.settings.load()
        if not (cfg.get("learning") or {}).get("on", True):
            raise ApiError(409, "Learning is switched off in the Learning tab.")
        if not writer.configured(cfg):
            raise ApiError(409, "Add an AI key in Settings first.")
        if self.learner is None:
            raise ApiError(503, "The learning helper is not running.")
        self.learner.add_request(which, force=True, segment=self._learning_segment(body))
        return {"ok": True}

    def lesson_add(self, body: Any) -> dict[str, Any]:
        body = body if isinstance(body, dict) else {}
        with store.db() as conn:
            try:
                lesson_id = learning.add_lesson(conn, str(body.get("market") or ""), str(body.get("text") or ""),
                                                segment=self._learning_segment(body))
            except ValueError as exc:
                raise ApiError(400, str(exc)) from exc
        return {"id": lesson_id}

    def lesson_action(self, body: Any, lesson_id: str, action: str) -> dict[str, Any]:
        status = "deleted" if action == "delete" else action
        with store.db() as conn:
            if not learning.set_lesson_status(conn, int(lesson_id), status):
                raise ApiError(404, "lesson not found")
        return {"ok": True}

    def followups_draft_all(self, body: Any) -> dict[str, Any]:
        """Draft the one follow-up for every lead that is due. A lead that cannot be drafted is skipped, not fatal."""
        cfg = self.settings.load()
        now = now_ist()
        by = {"whatsapp": 0, "email": 0}
        skipped: list[dict[str, str]] = []
        drafted = 0
        with store.db() as conn:
            for row in self._due_followups(conn, cfg, now):
                try:
                    message_id = writer.draft_followup(conn, row["id"], cfg)  # commits its own insert
                except writer.DraftError as exc:
                    skipped.append({"name": row["name"], "reason": str(exc)})
                    continue
                drafted += 1
                message = store.get_message(conn, message_id)
                channel = message["channel"] if message else row["followup_channel"]
                by[channel] = by.get(channel, 0) + 1
            with conn:
                store.log(conn, "info", f"follow-ups: {drafted} drafted ({by['whatsapp']} WhatsApp, {by['email']} email), "
                                        f"{len(skipped)} skipped")
        return {"ok": True, "drafted": drafted, "by": by, "skipped": skipped}

    # ---------------------------------------------------------------------------------------------- writes
    def save_settings(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise ApiError(400, "settings must be an object")
        allowed = {"sender", "gemini", "openai", "groq", "openrouter", "mistral", "bedrock", "custom", "ai", "smtp", "channels", "caps", "min_gap_s", "window", "followup_days",
                   "test_mode", "test_phone", "test_email", "wa_browser", "warmup", "replies", "learning", "scraper", "jobs",
                   "unsubscribe", "email_replies", "ecom"}
        if "learning" in body:
            lg = body["learning"]
            if not isinstance(lg, dict):
                raise ApiError(400, "learning settings must be an object")
            if "on" in lg and not isinstance(lg["on"], bool):
                raise ApiError(400, "learning on must be true or false")
            if "every_days" in lg:
                days = lg["every_days"]
                if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 60:
                    raise ApiError(400, "learning every_days must be a whole number from 1 to 60")
        if "email_replies" in body:
            er = body["email_replies"]
            if not isinstance(er, dict) or ("on" in er and not isinstance(er["on"], bool)):
                raise ApiError(400, "email_replies on must be true or false")
            body = {**body, "email_replies": {"on": er["on"]} if "on" in er else {}}
        if "scraper" in body:
            sc = body["scraper"]
            if not isinstance(sc, dict) or not all(isinstance(v, str) for v in sc.values()):
                raise ApiError(400, "scraper settings must be text values")
        if "jobs" in body:
            self._check_jobs_settings(body["jobs"])
        if "ecom" in body:
            body = {**body, "ecom": self._check_ecom_settings(body["ecom"])}
        patch = {k: v for k, v in body.items() if k in allowed}
        if "unsubscribe" in patch:
            patch["unsubscribe"] = self._check_unsubscribe_settings(patch["unsubscribe"])
        self.settings.update(patch)
        return self.settings.masked()

    def _check_unsubscribe_settings(self, un: Any) -> dict[str, Any]:
        """Only ``url`` and ``every_min`` come from the page; the key, the test code and ``verified_url`` are ours.
        A changed URL clears ``verified_url`` (the link is used only after a new successful test)."""
        if not isinstance(un, dict):
            raise ApiError(400, "unsubscribe settings must be an object")
        out: dict[str, Any] = {}
        if "url" in un:
            url = un["url"]
            if not isinstance(url, str):
                raise ApiError(400, unsubscribe.URL_ERROR)
            url = url.strip()
            if url and not unsubscribe.valid_url(url):
                raise ApiError(400, unsubscribe.URL_ERROR)
            out["url"] = url
            if url != str(unsubscribe.group(self.settings.load()).get("url") or "").strip():
                out["verified_url"] = ""
        if "every_min" in un:
            mins = un["every_min"]
            if isinstance(mins, bool) or not isinstance(mins, int) or not 5 <= mins <= 1440:
                raise ApiError(400, "unsubscribe every_min must be a whole number from 5 to 1440")
            out["every_min"] = mins
        return out

    # ---------------------------------------------------------------------------------------------- unsubscribe link
    def unsubscribe_script(self, body: Any) -> dict[str, Any]:
        return {"script": unsubscribe.script_text(self.settings.load())}

    def unsubscribe_test(self, body: Any) -> dict[str, Any]:
        """Read the Google page once now (no DB connection is open during the request); success verifies the URL."""
        g = unsubscribe.group(self.settings.load())
        url = str(g.get("url") or "").strip()
        saved = False
        if isinstance(body, dict) and "url" in body:  # the text in the page's box: checked like a Settings save
            fresh = body["url"]
            if not isinstance(fresh, str):
                raise ApiError(400, unsubscribe.URL_ERROR)
            fresh = fresh.strip()
            if fresh and not unsubscribe.valid_url(fresh):
                raise ApiError(400, unsubscribe.URL_ERROR)
            if fresh != url:
                self.settings.update({"unsubscribe": {"url": fresh, "verified_url": ""}})  # a new URL is never verified
                url, saved = fresh, True
        if not url:
            raise ApiError(409, "paste the Web app URL first")
        try:
            rows = unsubscribe.fetch(url, str(g.get("key") or ""))
        except unsubscribe.UnsubError as exc:
            raise ApiError(409, str(exc)) from exc
        if str(unsubscribe.group(self.settings.load()).get("url") or "").strip() == url:  # not changed meanwhile
            self.settings.update({"unsubscribe": {"verified_url": url}})
        if self.unsub is not None:  # read the list soon, so the status line is up to date
            self.unsub.add_request()
        return {"ok": True, "rows": len(rows), "saved": saved}

    def security_status(self, body: Any) -> dict[str, Any]:
        """What is protected on this laptop (read-only; no secrets in the answer)."""
        info: dict[str, Any] = {"db_encrypted": False, "backups_total": 0, "backups_encrypted": 0, "key_file": False}
        try:
            got = store.security_status()
            info.update({k: got[k] for k in info if k in got})
        except Exception:  # the database part is written by store.py; never fail the box over it
            pass
        try:
            plain = self.settings.raw_secrets_plain()
        except Exception:
            plain = True
        try:  # exports/ and scans/ are plain files (the scan tool needs them); show them, do not hide them
            plain_files = sum(1 for sub in ("exports", "scans") if (data_dir() / sub).is_dir()
                              for p in (data_dir() / sub).rglob("*") if p.is_file())
        except OSError:
            plain_files = 0
        return {"db_encrypted": bool(info["db_encrypted"]), "secrets_encrypted": bool(vault.available() and not plain),
                "backups_total": int(info["backups_total"] or 0), "backups_encrypted": int(info["backups_encrypted"] or 0),
                "key_file": bool(info["key_file"]), "plain_files": plain_files}

    def security_clear_exports(self, body: Any) -> dict[str, Any]:
        """Delete the plain lead exports (exports/*.csv). The scans/ folders stay: the one-page reports read them."""
        removed = 0
        folder = data_dir() / "exports"
        for p in (folder.glob("*.csv") if folder.is_dir() else []):
            try:
                p.unlink()
                removed += 1
            except OSError:
                pass
        return {"removed": removed}

    def security_recovery_key(self, body: Any) -> dict[str, Any]:
        """The database recovery key as grouped text, only when the page sent {"confirm": "SHOW"}. Never logged."""
        if not isinstance(body, dict) or body.get("confirm") != "SHOW":
            raise ApiError(400, "type SHOW to confirm")
        try:
            return {"key": str(store.recovery_key())}
        except Exception as exc:
            raise ApiError(400, "the recovery key is not available (the database is not encrypted yet)") from exc

    def email_replies_test(self, body: Any) -> dict[str, Any]:
        """Log in to the reply Gmail and open the Inbox read-only; nothing is read or changed."""
        return emailreplies.test_login(self.settings.load())

    def email_replies_check(self, body: Any) -> dict[str, Any]:
        """Read the reply Gmail now (read-only). One run at a time; the timer uses the same lock."""
        cfg = self.settings.load()
        if not emailreplies.reply_address(cfg):
            return {"ok": False, "error": "Email replies are off: turn them on and fill in the Gmail login in Settings."}
        res = self.email_reader.run_once()
        if not res.get("ok"):
            return {"ok": False, "error": str(res.get("error") or res.get("text") or "could not read the replies")}
        return {"ok": True, "summary": res}

    def unsubscribe_check(self, body: Any) -> dict[str, Any]:
        if not str(unsubscribe.group(self.settings.load()).get("url") or "").strip():
            raise ApiError(409, "paste the Web app URL first")
        if self.unsub is None:
            raise ApiError(503, "The unsubscribe checker is not running.")
        self.unsub.add_request()
        return {"ok": True}

    @staticmethod
    def _check_ecom_settings(ec: Any) -> dict[str, Any]:
        if not isinstance(ec, dict):
            raise ApiError(400, "e-commerce settings must be an object")
        out: dict[str, Any] = {}
        if "skip_brands" in ec:
            brands = ec["skip_brands"]
            if (not isinstance(brands, list) or len(brands) > 200
                    or not all(isinstance(b, str) and 0 < len(b.strip()) <= 80 for b in brands)):
                raise ApiError(400, "skip_brands must be a list of up to 200 short names")
            out["skip_brands"] = [" ".join(b.split()) for b in brands]
        return out

    @staticmethod
    def _check_jobs_settings(jb: Any) -> None:
        if not isinstance(jb, dict):
            raise ApiError(400, "hiring-brands settings must be an object")
        for key in ("adzuna_app_id", "adzuna_app_key", "mapsscraper_dir", "jooble_key", "careerjet_key"):
            if key in jb and not isinstance(jb[key], str):
                raise ApiError(400, f"{key} must be text")
        for key, high in (("jooble_daily_cap", 1000), ("careerjet_daily_cap", 2000)):
            if key in jb and (isinstance(jb[key], bool) or not isinstance(jb[key], int) or not 0 <= jb[key] <= high):
                raise ApiError(400, f"{key} must be a whole number from 0 to {high}")
        if "alerts" in jb:
            App._check_alert_settings(jb["alerts"])
        for n in range(2, 11):
            if f"alerts_{n}" in jb:
                App._check_alert_slot(jb[f"alerts_{n}"], n)
        if "countries" in jb and (not isinstance(jb["countries"], list)
                                  or not all(c in ("IN", "US") for c in jb["countries"])):
            raise ApiError(400, "countries can only be IN and US")
        if "keywords" in jb and (not isinstance(jb["keywords"], list)
                                 or not all(isinstance(k, str) and 0 < len(k.strip()) <= 60 for k in jb["keywords"])
                                 or len(jb["keywords"]) > 20):
            raise ApiError(400, "keywords must be a list of up to 20 short words")
        for key, low, high in (("days", 1, 60), ("pages", 1, 5), ("maps_daily_cap", 0, 500)):
            if key in jb and (isinstance(jb[key], bool) or not isinstance(jb[key], int) or not low <= jb[key] <= high):
                raise ApiError(400, f"{key} must be a whole number from {low} to {high}")
        if "maps_fallback" in jb and not isinstance(jb["maps_fallback"], bool):
            raise ApiError(400, "maps_fallback must be true or false")

    @staticmethod
    def _check_alert_settings(al: Any) -> None:
        if not isinstance(al, dict):
            raise ApiError(400, "job-alert settings must be an object")
        if "on" in al and not isinstance(al["on"], bool):
            raise ApiError(400, "alerts on must be true or false")
        for key in ("imap_host", "imap_user", "app_password", "folder"):
            if key in al and (not isinstance(al[key], str) or len(al[key]) > 200):
                raise ApiError(400, f"alerts {key} must be short text")
        if str(al.get("imap_user") or "").strip() and "@" not in str(al.get("imap_user")):
            raise ApiError(400, "the Gmail address must contain @")
        for key, low, high in (("imap_port", 1, 65535), ("days", 1, 60), ("ai_cap", 0, 200)):
            if key in al and (isinstance(al[key], bool) or not isinstance(al[key], int) or not low <= al[key] <= high):
                raise ApiError(400, f"alerts {key} must be a whole number from {low} to {high}")
        if "senders" in al and (not isinstance(al["senders"], list) or len(al["senders"]) > 30
                                or not all(isinstance(x, str) and 0 < len(x.strip()) <= 120 for x in al["senders"])):
            raise ApiError(400, "alerts senders must be a list of up to 30 email addresses")

    @staticmethod
    def _check_alert_slot(slot: Any, n: int) -> None:
        if not isinstance(slot, dict):
            raise ApiError(400, f"extra Gmail {n} settings must be an object")
        if "on" in slot and not isinstance(slot["on"], bool):
            raise ApiError(400, f"extra Gmail {n}: on must be true or false")
        for key in ("imap_user", "app_password"):
            if key in slot and (not isinstance(slot[key], str) or len(slot[key]) > 200):
                raise ApiError(400, f"extra Gmail {n}: {key} must be short text")
        user = str(slot.get("imap_user") or "").strip()
        if user and "@" not in user:
            raise ApiError(400, f"extra Gmail {n}: the Gmail address must contain @")

    def help(self, body: Any) -> dict[str, Any]:
        """Fix tips for an error text (local, instant), and with ask_ai an AI answer (one every 5 seconds)."""
        body = body if isinstance(body, dict) else {}
        raw = str(body.get("text") or "").strip()[:4000]
        if not raw:
            raise ApiError(400, "there is no error text to look up")
        cfg = self.settings.load()
        with store.db() as conn:
            boxes = mailboxes.list_all(conn)
            text = helpdesk.scrub(raw, cfg, boxes)
            tips = helpdesk.tips_for(text)
            if not body.get("ask_ai"):
                return {"tips": tips}
            with self._help_lock:
                if time.monotonic() - self._help_last < 5:
                    raise ApiError(429, "Please wait a few seconds before asking the AI again")
                self._help_last = time.monotonic()
            try:
                ai = helpdesk.ask_ai(cfg, text, helpdesk.state_summary(conn, cfg))
            except writer.AiError as exc:
                message = helpdesk.scrub(str(exc), cfg, boxes).rstrip(". ")
                hint = helpdesk.tips_for(message)
                extra = f" {hint[0]['title']}: {hint[0]['steps'][0]}" if hint and hint[0].get("steps") else ""
                raise ApiError(400, f"The AI could not answer: {message}.{extra} "
                                    "The fix tips above still apply.") from exc
        return {"tips": tips, "ai": ai}

    def ai_test(self, body: Any) -> dict[str, Any]:
        """One tiny call per AI service that has a key, so the user can see which keys work."""
        cfg = self.settings.load()
        results = []
        for provider in writer.configured(cfg):
            result = dict(writer.test_provider(cfg, provider))
            result["message"] = helpdesk.scrub(str(result.get("message") or ""), cfg)
            result["tips"] = [] if result.get("ok") else helpdesk.tips_for(result["message"])
            results.append(result)
        return {"results": results}

    def import_path(self, body: Any) -> dict[str, Any]:
        path = str((body or {}).get("path", "")).strip()
        if not path:
            raise ApiError(400, "type the path of a MapsScraper export, a sitecheck run folder or the old .xlsm workbook")
        with store.db() as conn:
            try:
                return importers.import_path(conn, path, (body or {}).get("batch"))
            except ValueError as exc:
                raise ApiError(400, str(exc)) from exc

    def scraper_exports_list(self, body: Any) -> dict[str, Any]:
        cfg = self.settings.load().get("scraper") or {}
        folder = str(cfg.get("folder") or "")
        jobs = scraper_exports.fetch_jobs(str(cfg.get("url") or ""))
        with store.db() as conn:
            batches = {r[0] for r in conn.execute("SELECT DISTINCT import_batch FROM leads") if r[0]}
            names = store.imported_file_names(conn)
            since_iso = store.imported_files_since(conn)
        try:
            since = datetime.fromisoformat(since_iso).timestamp() if since_iso else None
        except ValueError:
            since = None
        return {"folder": folder, "scraper_running": jobs is not None,
                "exports": scraper_exports.list_exports(Path(folder), jobs, batches, imported_names=names,
                                                        since=since) if folder else []}

    def export_needs_scan(self, body: Any) -> dict[str, Any]:
        out = data_dir() / "exports" / "needs_scan.csv"
        with store.db() as conn:
            count = importers.export_needs_scan(conn, out)
        scan_dir = data_dir() / "scans" / now_ist().strftime("%Y%m%d-%H%M")
        # scan only: the one-page report is written later, per lead, once it replies or is interested
        command = f'run_sitecheck.bat scan --input "{out}" --out "{scan_dir}"'
        return {"path": str(out), "count": count, "command": command, "then_import": str(scan_dir),
                "sitecheck_dir": str(Path(__file__).resolve().parents[2] / "sitecheck")}

    def draft(self, body: Any) -> dict[str, Any]:
        body = body or {}
        with store.db() as conn:
            if body.get("all_ready"):
                ids = [r["id"] for r in conn.execute("SELECT id FROM leads WHERE stage = 'ready' ORDER BY id")]
            else:
                ids = [int(i) for i in body.get("lead_ids", [])]
            only_ready = bool(body.get("only_ready"))
            allowed = []
            for lead_id in ids:
                lead = store.get_lead(conn, lead_id)
                if only_ready:
                    if lead and lead["stage"] == "ready":
                        allowed.append(lead_id)
                elif lead and lead["stage"] in ("ready", "drafted", "approved"):
                    allowed.append(lead_id)
        queued = sum(1 for lead_id in allowed if self.drafter.add(lead_id))
        return {"queued": queued}

    @staticmethod
    def _approve(conn: Any, msg: Any, now: str) -> str | None:
        """Approve one draft. Returns the reason it was refused, or None when approved."""
        if msg["status"] != "draft":
            return "only drafts can be approved"
        lead = store.get_lead(conn, msg["lead_id"])
        if lead and store.is_dnc(conn, lead):
            return "this lead is on the Do-Not-Contact list"
        conn.execute("UPDATE messages SET status = 'approved', approved_at = ? WHERE id = ?", (now, msg["id"]))
        if msg["kind"] == "first":
            store.set_stage(conn, msg["lead_id"], "approved")
        return None

    def approve_many(self, body: Any) -> dict[str, Any]:
        ids = body.get("message_ids") if isinstance(body, dict) else None
        if (not isinstance(ids, list) or len(ids) > 500
                or any(isinstance(i, bool) or not isinstance(i, int) for i in ids)):
            raise ApiError(400, "message_ids must be a list of at most 500 numbers")
        approved, skipped, now = 0, [], iso()
        if ids:
            with store.db() as conn, conn:
                for message_id in dict.fromkeys(ids):
                    msg = store.get_message(conn, message_id)
                    reason = "message not found" if msg is None else self._approve(conn, msg, now)
                    if reason:
                        skipped.append({"id": message_id, "reason": reason})
                    else:
                        approved += 1
                store.log(conn, "info", f"bulk approve: {approved} approved, {len(skipped)} skipped")
        return {"ok": True, "approved": approved, "skipped": skipped}

    def message(self, body: Any, message_id: str, action: str) -> dict[str, Any]:
        body = body or {}
        with store.db() as conn, conn:
            msg = store.get_message(conn, int(message_id))
            if msg is None:
                raise ApiError(404, "message not found")
            status, lead_id, now = msg["status"], msg["lead_id"], iso()
            first = msg["kind"] == "first"
            if action == "save":
                if status not in ("draft", "approved"):
                    raise ApiError(409, "only drafts can be edited")
                new_body = str(body.get("body", msg["body"])).replace("\r\n", "\n").strip()
                new_subject = str(body.get("subject", msg["subject"])).strip()
                if not new_body:
                    raise ApiError(400, "the message is empty")
                edited = new_body != msg["body"] or new_subject != msg["subject"]
                conn.execute("UPDATE messages SET body = ?, subject = ?, status = 'draft', approved_at = NULL, "
                             "source = CASE WHEN ? THEN 'edited' ELSE source END WHERE id = ?",
                             (new_body, new_subject, edited, msg["id"]))
                if first:
                    if msg["ai_body"]:
                        conn.execute("UPDATE messages SET core_final = ? WHERE id = ?",
                                     (steer.core_final(msg["ai_body"], msg["core"], new_body), msg["id"]))
                    store.set_stage(conn, lead_id, "drafted")
                    lead = store.get_lead(conn, lead_id)
                    used = writer.greeting_name(new_body, lead["name"]) if lead else ""
                    if used:  # the name the user typed in the greeting is used for the follow-up too
                        conn.execute("UPDATE leads SET short_name = ? WHERE id = ?", (used, lead_id))
            elif action == "approve":
                reason = self._approve(conn, msg, now)
                if reason:
                    raise ApiError(409, reason)
            elif action == "unapprove":
                if status != "approved":
                    raise ApiError(409, "this message is not waiting to be sent")
                conn.execute("UPDATE messages SET status = 'draft', approved_at = NULL WHERE id = ?", (msg["id"],))
                if first:
                    store.set_stage(conn, lead_id, "drafted")
            elif action == "reject":
                if status not in ("draft", "approved", "failed", "not_on_wa"):
                    raise ApiError(409, "this message cannot be rejected now")
                reason = " ".join(str(body.get("reason") or "").split())[:300] if isinstance(body, dict) else ""
                conn.execute("UPDATE messages SET status = 'rejected', reject_reason = ?, detail = 'rejected by you' "
                             "WHERE id = ?", (reason, msg["id"]))
                if first:
                    store.set_stage(conn, lead_id, "ready")
            elif action == "retry":
                if status != "failed":
                    raise ApiError(409, "only failed messages can be retried")
                lead = store.get_lead(conn, lead_id)
                if lead and store.is_dnc(conn, lead):
                    raise ApiError(409, "this lead is on the Do-Not-Contact list")
                conn.execute("UPDATE messages SET status = 'approved', approved_at = ?, attempts = 0 WHERE id = ?",
                             (now, msg["id"]))
                if first:
                    store.set_stage(conn, lead_id, "approved")
            elif action == "confirm":
                if status != "check_manually":
                    raise ApiError(409, "this message does not need checking")
                if body.get("sent"):
                    conn.execute("UPDATE messages SET status = 'sent', sent_at = COALESCE(sending_at, ?), "
                                 "detail = 'confirmed by you' WHERE id = ?", (now, msg["id"]))
                    store.set_stage(conn, lead_id, "contacted" if first else "followed_up")
                else:
                    conn.execute("UPDATE messages SET status = 'failed', sending_at = NULL, "
                                 "detail = 'you confirmed it was not sent' WHERE id = ?", (msg["id"],))
                    store.set_stage(conn, lead_id, "drafted" if first else "contacted")
            store.log(conn, "info", f"message {msg['id']}: {action}")
        return {"ok": True}

    def _email_bounced(self, conn: Any, lead: dict[str, Any], body: Any) -> dict[str, Any]:
        """The user saw 'Mail delivery failed' for this lead's email (or undoes that). Never adds Do-Not-Contact: a dead
        email address says nothing about WhatsApp. Messages get status 'bounced' (outside the one_send_per_kind index)."""
        flag = body.get("bounced") if isinstance(body, dict) else None
        if not isinstance(flag, bool):
            raise ApiError(400, "bounced must be true or false")
        lead_id = lead["id"]
        if not flag:
            note = ""
            with conn:
                if lead.get("email_status") == "bounced":
                    conn.execute("UPDATE leads SET email_status = '' WHERE id = ?", (lead_id,))
                    row = conn.execute("SELECT id, kind FROM messages WHERE lead_id = ? AND channel = 'email' "
                                       "AND status = 'bounced' ORDER BY sent_at DESC, id DESC LIMIT 1",
                                       (lead_id,)).fetchone()
                    if row:
                        taken = conn.execute("SELECT 1 FROM messages WHERE lead_id = ? AND kind = ? AND id != ? "
                                             "AND status IN ('sending', 'sent', 'check_manually')",
                                             (lead_id, row["kind"], row["id"])).fetchone()
                        if taken:
                            note = "the lead has since been contacted again, so that email stays marked as bounced"
                        else:
                            conn.execute("UPDATE messages SET status = 'sent', detail = 'bounce mark undone by you' "
                                         "WHERE id = ?", (row["id"],))
                    store.log(conn, "info", f"Email works again: {lead['name']} ({lead['email']}) - marked by you")
            fresh = store.get_lead(conn, lead_id) or lead
            out = {"ok": True, "stage": fresh["stage"], "email_status": fresh.get("email_status") or "",
                   "paused_mailbox": None}
            if note:
                out["note"] = note
            return out
        msg = conn.execute("SELECT * FROM messages WHERE lead_id = ? AND channel = 'email' AND status = 'sent' "
                           "ORDER BY sent_at DESC, id DESC LIMIT 1", (lead_id,)).fetchone()
        if msg is None:
            raise ApiError(400, "no sent email for this lead")
        cfg = self.settings.load()
        paused: str | None = None
        with conn:
            conn.execute("UPDATE messages SET status = 'bounced', detail = 'email bounced (marked by you)' WHERE id = ?",
                         (msg["id"],))
            conn.execute("UPDATE leads SET email_status = 'bounced' WHERE id = ?", (lead_id,))
            conn.execute("UPDATE messages SET status = 'rejected', detail = 'email bounced' "
                         "WHERE lead_id = ? AND channel = 'email' AND status IN ('draft', 'approved')", (lead_id,))
            if msg["kind"] == "first" and lead["stage"] in ("contacted", "followed_up"):
                if conn.execute("SELECT 1 FROM messages WHERE lead_id = ? AND kind = 'follow_up' "
                                "AND status IN ('sending', 'sent', 'check_manually')", (lead_id,)).fetchone() is None:
                    if lead.get("phone_e164") and lead.get("wa_status") != "not_on_wa" \
                            and cfg["channels"].get("whatsapp"):
                        store.set_stage(conn, lead_id, "ready")
                    else:
                        store.set_stage(conn, lead_id, "skipped", "email bounced")
            mb_id = msg["mailbox_id"]
            if mb_id:
                mb = mailboxes.get(conn, int(mb_id))
                since = iso(now_ist() - timedelta(hours=72))
                recent = conn.execute("SELECT COUNT(*) FROM messages WHERE mailbox_id = ? AND channel = 'email' "
                                      "AND status = 'bounced' AND sent_at >= ?", (mb_id, since)).fetchone()[0]
                if mb is not None and recent >= 2 and not mb.get("paused_reason"):
                    conn.execute("UPDATE mailboxes SET paused_reason = ? WHERE id = ?",
                                 ("too many bounces - check the list, then resume", mb["id"]))
                    paused = mb["label"] or mb["from_email"]
                    store.log(conn, "warn", f"Mailbox {paused} paused: {recent} bounces in 72 hours")
            store.log(conn, "info", f"Email bounced: {lead['name']} ({lead['email']}) - marked by you")
        fresh = store.get_lead(conn, lead_id) or lead
        return {"ok": True, "stage": fresh["stage"], "email_status": "bounced", "paused_mailbox": paused}

    def lead_action(self, body: Any, lead_id: str, action: str) -> dict[str, Any]:
        body = body or {}
        with store.db() as conn:
            lead = store.get_lead(conn, int(lead_id))
            if lead is None:
                raise ApiError(404, "lead not found")
            if action == "outcome":
                outcome = str(body.get("outcome", ""))
                if outcome not in OUTCOMES:
                    raise ApiError(400, "unknown outcome")
                with conn:
                    store.set_stage(conn, lead["id"], outcome)
                    conn.execute("UPDATE leads SET outcome_at = ? WHERE id = ?", (iso(), lead["id"]))
                    conn.execute("UPDATE messages SET status = 'rejected', detail = 'lead answered' "
                                 "WHERE lead_id = ? AND status IN ('draft', 'approved')", (lead["id"],))
                    if outcome == "opted_out":
                        store.add_dnc(conn, lead, "asked to stop")
                    store.log(conn, "info", f"{lead['name']}: {outcome}")
                return {"ok": True}
            if action == "email_bounced":
                return self._email_bounced(conn, lead, body)
            if action == "report":
                from reachout.reports import ReportError, make_report

                try:
                    path = make_report(lead, self.settings.load()["sender"])
                except ReportError as exc:
                    raise ApiError(409, str(exc)) from exc
                with conn:
                    conn.execute("UPDATE leads SET report_path = ? WHERE id = ?", (str(path.resolve()), lead["id"]))
                    store.log(conn, "info", f"{lead['name']}: one-page report written")
                pdf = path.with_suffix(".pdf")
                return {"ok": True, "pdf": str(pdf) if pdf.is_file() else "", "html": str(path)}
            if action == "followup":
                try:
                    writer.draft_followup(conn, lead["id"], self.settings.load())
                except writer.DraftError as exc:
                    raise ApiError(409, str(exc)) from exc
                return {"ok": True}
            if action == "skip":
                if lead["stage"] not in ("needs_scan", "ready", "drafted", "approved"):
                    raise ApiError(409, "only leads that have not been contacted yet can be skipped")
                with conn:
                    store.skip_lead(conn, lead, "skipped by you", "lead skipped by you")
                return {"ok": True}
            if action == "unskip":
                if lead["stage"] != "skipped":
                    raise ApiError(409, "this lead is not skipped")
                stage, reason = importers.stage_for(lead)
                with conn:
                    store.set_stage(conn, lead["id"], stage, reason)
                    store.log(conn, "info", f"{lead['name']}: un-skipped ({stage})")
                return {"ok": True, "stage": stage}
            language = str(body.get("language", ""))
            if language not in ("en", "mr", "hi"):
                raise ApiError(400, "language must be en, mr or hi")
            with conn:
                conn.execute("UPDATE leads SET language = ?, language_note = 'set by you' WHERE id = ?",
                             (language, lead["id"]))
            return {"ok": True}

    def sender_action(self, body: Any) -> dict[str, Any]:
        action = str((body or {}).get("action", ""))
        if action in ("start", "pause"):
            self.settings.update({"sending_enabled": action == "start"})
            self.sender.commands.put(("tick", None))
        elif action in ("resume_whatsapp", "resume_email"):
            self.sender.resume(action.split("_", 1)[1])
        elif action in ("pause_whatsapp", "pause_email"):  # one lane only; same in-memory state the automatic pauses use
            lane = action.split("_", 1)[1]
            if not self.sender.snapshot()["paused"].get(lane):  # never replace an automatic reason (e.g. a block)
                self.sender.pause(lane, "paused by you")
        elif action == "open_whatsapp":
            self.sender.commands.put(("open_wa", None))
        elif action == "test_whatsapp":
            self.sender.commands.put(("test_wa", (None, f"Reachout self-test {now_ist():%H:%M:%S}: WhatsApp sending works.")))
        elif action == "test_email":
            self.sender.commands.put(("test_email", "Reachout self-test: email sending works."))
        else:
            raise ApiError(400, "unknown action")
        return {"ok": True}

    def replies_check(self, body: Any) -> dict[str, Any]:
        with store.db() as conn:
            has_numbers = bool(wa_accounts.list_all(conn, enabled_only=True))
        if not has_numbers:
            raise ApiError(409, "No WhatsApp number is set up and turned on yet - add one on the Send tab first.")
        self.sender.commands.put(("check_replies", None))
        return {"ok": True}

    def test_lead(self, body: Any) -> dict[str, Any]:
        """A lead with the user's own contacts and a sample finding, to try the whole flow safely."""
        from sitecheck.messages import TITLES, owner_message
        from sitecheck.models import FindingCode

        cfg = self.settings.load()
        e164, ptype = phone_info(cfg.get("test_phone", ""))
        email = clean_email(cfg.get("test_email", ""))
        if not (e164 or email):
            raise ApiError(400, "put your own WhatsApp number or email address in Settings first")
        code = FindingCode.NO_HTTPS_REDIRECT
        finding = {"code": code.value, "severity": "medium", "title": TITLES[code], "evidence": "test finding",
                   "owner_message": owner_message(code), "fix_hint": "", "needs_manual_check": False}
        language = str((body or {}).get("language", "en"))
        with store.db() as conn, conn:
            conn.execute(
                "INSERT INTO leads (source, name, category, city, website, host, phone_raw, phone_e164, phone_type, "
                "email, findings, priority, language, language_note, stage, is_test, created_at, updated_at) "
                "VALUES ('test', ?, 'school', ?, 'http://example.com', 'example.com', ?, ?, ?, ?, ?, 2, ?, 'test lead', "
                "'ready', 1, ?, ?)",
                (f"Test School {now_ist().strftime('%H%M%S')}", cfg["sender"].get("city", ""), cfg.get("test_phone", ""),
                 e164, ptype, email, json.dumps([finding]), language if language in ("en", "mr", "hi") else "en",
                 iso(), iso()),
            )
        return {"ok": True}


# ====================================================================================================================
# HTTP plumbing
# ====================================================================================================================
class Handler(BaseHTTPRequestHandler):
    app: App
    server_version = "Reachout"
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - quiet console
        pass

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def _headers(self, status: int, content_type: str, length: int, csp: str = _CSP) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Content-Security-Policy", csp)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _json(self, status: int, data: Any) -> None:
        raw = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self._headers(status, "application/json; charset=utf-8", len(raw))
        self.wfile.write(raw)

    def _host_ok(self) -> bool:
        port = self.app.port
        return self.headers.get("Host", "") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _api_ok(self) -> bool:
        if not secrets.compare_digest(self.headers.get("X-Reachout-Token", ""), self.app.token):
            return False
        origin = self.headers.get("Origin")
        if origin and origin not in (f"http://127.0.0.1:{self.app.port}", f"http://localhost:{self.app.port}"):
            return False
        return self.headers.get("Sec-Fetch-Site", "same-origin") in ("same-origin", "none")

    def _dispatch(self, method: str) -> None:
        try:
            if not self._host_ok():
                return self._json(403, {"error": "wrong host"})
            path = urlsplit(self.path).path
            if method == "GET" and path in ("/", "/index.html"):
                html = (STATIC / "index.html").read_text(encoding="utf-8").replace("{{TOKEN}}", self.app.token)
                raw = html.encode("utf-8")
                self._headers(200, "text/html; charset=utf-8", len(raw))
                self.wfile.write(raw)
                return None
            if method == "GET" and path.startswith("/static/"):
                name = path.removeprefix("/static/")
                if name not in _STATIC_FILES:
                    return self._json(404, {"error": "not found"})
                raw = (STATIC / name).read_bytes()
                self._headers(200, _STATIC_FILES[name], len(raw))
                self.wfile.write(raw)
                return None
            if method == "GET" and (match := re.fullmatch(r"/report/(\d+)", path)):
                return self._report(int(match.group(1)))
            if not path.startswith("/api/"):
                return self._json(404, {"error": "not found"})
            if not self._api_ok():
                return self._json(403, {"error": "refused"})
            body: Any = None
            if method == "POST":
                if not self.headers.get("Content-Type", "").startswith("application/json"):
                    return self._json(415, {"error": "JSON only"})
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = -1
                if length < 0:
                    return self._json(400, {"error": "bad length"})
                if length > body_limit(path):
                    return self._json(413, {"error": "too large"})
                body = json.loads(self.rfile.read(length) or b"null")
            elif method == "GET":
                body = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
            for route_method, pattern, handler in self.app.routes:
                if route_method == method and (match := pattern.fullmatch(path)):
                    return self._json(200, handler(body, *match.groups()))
            return self._json(404, {"error": "unknown endpoint"})
        except ApiError as exc:
            return self._json(exc.status, {"error": str(exc)})
        except Exception as exc:
            traceback.print_exc()
            return self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def _report(self, lead_id: int) -> None:
        with store.db() as conn:
            row = conn.execute("SELECT report_path FROM leads WHERE id = ?", (lead_id,)).fetchone()
        path = Path(row["report_path"]) if row and row["report_path"] else None
        if path is None or not path.is_file() or path.suffix.lower() != ".html":
            return self._json(404, {"error": "no report for this lead"})
        raw = path.read_bytes()
        self._headers(200, "text/html; charset=utf-8", len(raw),
                      csp="sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:")
        self.wfile.write(raw)


# ====================================================================================================================
# start-up
# ====================================================================================================================
def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _startup_fixes(settings: dict[str, Any]) -> None:
    """One-off start-up clean-ups. Never raises: a failure is logged and the app starts anyway."""
    try:  # Replied marks the scanner made for our own messages / automatic replies (safe to run at every start)
        with store.db() as conn:
            replies.repair_false_replies(conn, now_ist())
            conn.commit()
    except Exception as exc:
        traceback.print_exc()
        try:
            with store.db() as conn:
                store.log(conn, "error", f"reply clean-up failed: {exc}")
                conn.commit()
        except Exception:
            traceback.print_exc()
    try:
        strip = getattr(writer, "strip_place_from_unsent", None)
        if strip is None:
            return
        with store.db() as conn:
            # the city now in Settings, and the app's old default: drafts made earlier may still carry "Pune"
            count = 0
            for city in dict.fromkeys((str((settings.get("sender") or {}).get("city") or "").strip(), "Pune")):
                count += strip(conn, city)
            if count:
                store.log(conn, "info", f"removed the place from {count} unsent messages to leads outside India - "
                                        "check and approve them again")
                conn.commit()
    except Exception as exc:
        traceback.print_exc()
        try:
            with store.db() as conn:
                store.log(conn, "error", f"start-up clean-up failed: {exc}")
                conn.commit()
        except Exception:
            traceback.print_exc()


_LOCK_HANDLE: Any = None  # kept for the whole life of the process; the system frees it on exit or crash


def acquire_single_instance(folder: Path) -> bool:
    """Take the one-copy lock in ``folder``; False if another Reachout holds it."""
    global _LOCK_HANDLE
    folder.mkdir(parents=True, exist_ok=True)
    handle = open(folder / "reachout.lock", "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return False
    _LOCK_HANDLE = handle
    return True


def release_single_instance() -> None:
    global _LOCK_HANDLE
    handle, _LOCK_HANDLE = _LOCK_HANDLE, None
    if handle is not None:
        try:
            if sys.platform == "win32":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            handle.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="reachout")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--background", action="store_true", help="do not open the browser (autostart)")
    args = parser.parse_args(argv)
    url = f"http://127.0.0.1:{args.port}/"
    folder = data_dir()
    if not acquire_single_instance(folder):  # another Reachout is starting or running: wait for its page, show it
        for _ in range(20):
            if _port_in_use(args.port):
                break
            time.sleep(0.5)
        if not args.background:
            webbrowser.open(url)
        return 0
    if _port_in_use(args.port):  # already running: just show it
        release_single_instance()
        if not args.background:
            webbrowser.open(url)
        return 0
    store.init(folder / "reachout.db")
    settings = Settings(folder / "settings.json")
    try:
        settings.load()  # first start after the update: plain secrets in settings.json become protected
        config.encrypt_settings_backups(folder / "backups")
    except Exception as exc:  # never stop start-up over this
        traceback.print_exc()
    try:
        mailboxes.migrate_from_settings(settings)
    except Exception as exc:  # never stop start-up over this
        traceback.print_exc()
        try:
            with store.db() as conn:
                store.log(conn, "error", f"mailbox migration failed: {exc}")
                conn.commit()
        except Exception:
            traceback.print_exc()
    try:
        wa_accounts.migrate(settings)
    except Exception as exc:  # never stop start-up over this
        traceback.print_exc()
        try:
            with store.db() as conn:
                store.log(conn, "error", f"WhatsApp numbers migration failed: {exc}")
                conn.commit()
        except Exception:
            traceback.print_exc()
    try:
        from reachout import jobleads

        with store.db() as conn:
            jobleads.ensure_schema(conn)
            conn.commit()
    except ImportError:
        pass
    except Exception as exc:  # never stop start-up over this
        traceback.print_exc()
    for module in ("ecomleads", "jobsources", "jobalerts", "emailreplies"):
        try:
            mod = __import__(f"reachout.{module}", fromlist=["ensure_schema"])
            with store.db() as conn:
                mod.ensure_schema(conn)
                conn.commit()
        except ImportError:
            pass
        except Exception:  # never stop start-up over this
            traceback.print_exc()
    _startup_fixes(settings.load())
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)  # bind first: no worker starts if this fails
    except OSError as exc:
        print(f"Reachout could not start: port {args.port} is busy ({exc}).", flush=True)
        release_single_instance()
        return 1
    server.daemon_threads = True
    sender = Sender(settings)
    drafter = Drafter(settings)
    mailworker = MailWorker(settings)
    learner = learning.Learner(settings)
    unsub = unsubscribe.Watcher(settings)
    email_reader = emailreplies.Reader(settings)
    sender.start()
    drafter.start()
    mailworker.start()
    learner.start()
    unsub.start()
    email_reader.start()
    Handler.app = App(settings, sender, drafter, secrets.token_urlsafe(32), args.port, mailworker, learner, unsub,
                      email_reader)
    print(f"Reachout is running at {url} (data: {folder}). Close this window to stop it.", flush=True)
    if not args.background:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        sender.stop()
        mailworker.stop()
        learner.stop()
        unsub.stop()
        email_reader.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
