"""Clickable email unsubscribe link (Google Apps Script page, free, the user's own Google account).

Every lead that gets an email gets a random code (``leads.unsub_token``). The email ends with one fixed line holding
``<web app url>?u=<code>``; the page records the code in a Google Sheet; ``Watcher`` reads that list with our own key
and applies each code ONCE (table ``unsub_events``). No email address or name ever goes to Google, only codes.
Nothing here sends anything: an unsubscribe only ever stops sending.
"""

import html
import http.client
import json
import queue
import re
import secrets
import sqlite3
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Final

from reachout import dbdriver, store
from reachout.config import iso

URL_PREFIX: Final = "https://script.google.com/macros/s/"
URL_ERROR: Final = "paste the Web app URL that ends in /exec"
CODE_RE: Final = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
URL_RE: Final = re.compile(r"https://script\.google\.com/(?:macros|a/macros/[A-Za-z0-9.-]+)/s/[A-Za-z0-9_-]{10,}/exec")
LINE_LEAD: Final = "Or unsubscribe with one click: "
TIMEOUT: Final = 20
MAX_BYTES: Final = 5_000_000
FIRST_DELAY: Final = 60  # seconds after start before the first check
TEMPLATE: Final = Path(__file__).with_name("unsubscribe_gs.txt")
_HOSTS: Final = ("script.google.com", "script.googleusercontent.com")

SIGN_IN_MSG: Final = ("Google showed a sign-in page: in Deploy > Manage deployments set Who has access to Anyone")
WRONG_KEY_MSG: Final = "the script has a different key: copy the script again and redeploy"
NOT_LIST_MSG: Final = ("the page did not answer with the unsubscribe list: copy the script again and redeploy it, "
                       "pasting it whole")
NO_SHEET_MSG: Final = ("the script cannot find its Google Sheet: open the script from the Sheet "
                       "(Extensions > Apps Script), not from script.google.com")


class UnsubError(Exception):
    """A plain-language reason the unsubscribe page could not be read."""


# ----------------------------------------------------------------------------------------------------------------
# settings helpers
# ----------------------------------------------------------------------------------------------------------------
def valid_url(url: str) -> bool:
    """Strict: only a plain Web app address, so nothing odd (spaces, #, ?, ..) can ever reach a request or a link."""
    return URL_RE.fullmatch(url) is not None


def group(cfg: dict[str, Any]) -> dict[str, Any]:
    value = cfg.get("unsubscribe")
    return value if isinstance(value, dict) else {}


def active_url(cfg: dict[str, Any]) -> str:
    """The Web app URL to put in emails: only when it passed a test (verified_url equals url)."""
    g = group(cfg)
    url = str(g.get("url") or "").strip()
    return url if url and valid_url(url) and str(g.get("verified_url") or "").strip() == url else ""


def new_code() -> str:
    """Starts with a letter and holds only letters and digits, so a Google Sheet can never read it as a formula, a
    number or a date."""
    return "u" + secrets.token_hex(12)


def token_for(conn: sqlite3.Connection, lead_id: int) -> str:
    """The lead's unsubscribe code, made the first time it is needed and reused after (follow-ups). The caller owns
    the transaction (the code is only useful once committed, before the email leaves)."""
    row = conn.execute("SELECT unsub_token FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if row is None:
        raise KeyError(lead_id)
    if row["unsub_token"]:
        return str(row["unsub_token"])
    for _ in range(5):
        code = new_code()
        try:
            conn.execute("UPDATE leads SET unsub_token = ? WHERE id = ? AND unsub_token = ''", (code, lead_id))
        except dbdriver.IntegrityError:  # a clash with another lead's code: try another
            continue
        break
    return str(conn.execute("SELECT unsub_token FROM leads WHERE id = ?", (lead_id,)).fetchone()["unsub_token"])


def link_for(url: str, code: str) -> str:
    return f"{url}?u={code}"


def add_line(body: str, link: str) -> str:
    """The text handed to SMTP: the approved body plus one fixed line at the very end (the stored text is untouched)."""
    return f"{body.rstrip()}\n\n{LINE_LEAD}{link}"


LINK_TEXT: Final = "unsubscribe with one click"


def _keep_spaces(line: str, prev: str = "\n") -> str:
    """Every space at the start of a line or right after another space becomes &nbsp; (a tab counts as 4 spaces), so
    an indent or a run of spaces shows as typed; single spaces between words stay plain. ``prev`` is the character
    just before ``line`` (the start of a line counts like a space)."""
    out: list[str] = []
    for ch in line.replace("\t", "    "):
        out.append("&nbsp;" if ch == " " and prev in (" ", "\n") else ch)
        prev = ch
    return "".join(out)


# a web address in one raw line: http(s):// or www., not glued to a word, path or email, ends at a space, a bracket
# or quote character, or any non-ASCII character
WEB_RE: Final = re.compile(r"(?<![A-Za-z0-9@./_-])(?:https?://|www\.)[\x21-\x7e]+", re.IGNORECASE)
_NOT_URL: Final = frozenset("<>\"'`")
_TRAIL: Final = ".,;:!?)]}"
_WWW_OK: Final = re.compile(r"www\.[^./]+\.[^./]", re.IGNORECASE)


_NEXT_URL: Final = re.compile(r"(?:https?://|www\.)", re.IGNORECASE)


def _web_end(raw: str, start: int, end: int) -> int:
    """Where the web address found at raw[start:end] really ends (start itself means: not a link)."""
    for i in range(start, end):
        # a quote/bracket character ends it; so does a "," or ";" that is glued to the next address
        if raw[i] in _NOT_URL or (i > start and raw[i] in ",;" and _NEXT_URL.match(raw, i + 1)):
            end = i
            break
    while end > start and raw[end - 1] in _TRAIL:
        if raw[end - 1] == ")" and raw[start:end].count("(") >= raw[start:end].count(")"):
            break  # a ")" that closes a "(" inside the address belongs to it
        end -= 1
    text = raw[start:end]
    host = text.split("://", 1)[1] if "://" in text else text
    if "@" in re.split(r"[/?#]", host, maxsplit=1)[0]:
        return start  # looks like an email address (or user@host), not a website
    if text[:4].lower() == "www.":
        return end if _WWW_OK.match(text) else start
    return end if len(text) > (8 if text[:5].lower() == "https" else 7) else start


def _html_line(raw: str) -> str:
    """One body line as HTML: web addresses become real links with an absolute https href; the rest is escaped
    text. Links are found on the raw line first and each piece is escaped on its own."""
    out: list[str] = []
    pos, scan, prev = 0, 0, "\n"
    while True:
        m = WEB_RE.search(raw, scan)
        if m is None:
            break
        end = _web_end(raw, m.start(), m.end())
        if end <= m.start():
            scan = m.start() + 1  # not a link: leave it as text and look on from the next character
            continue
        out.append(_keep_spaces(html.escape(raw[pos:m.start()], quote=True), prev))
        addr = raw[m.start():end]
        href = addr if addr[:4].lower() == "http" else f"https://{addr}"
        out.append(f'<a href="{html.escape(href, quote=True)}">{html.escape(addr, quote=True)}</a>')
        pos = scan = end  # a link counts as a non-space character
        prev = "x"
    out.append(_keep_spaces(html.escape(raw[pos:], quote=True), prev))
    return "".join(out)


def to_html(body: str, link: str) -> str:
    """The HTML twin of ``add_line(body, link)``: the same text, escaped, line breaks kept. Web addresses in the body
    (https://..., http://..., www....) become links with an absolute https href; the last line shows the words
    "unsubscribe with one click" as the unsubscribe link. No fonts, colours, images or tracking. Pure function."""
    # break lines exactly where the text part does (CRLF, a lone CR and LF; never FF, U+2028 and the like)
    lines = body.rstrip().replace("\r\n", "\n").replace("\r", "\n").split("\n")
    text = "<br>\n".join(_html_line(line) for line in lines)
    anchor = f'<a href="{html.escape(link, quote=True)}">{LINK_TEXT}</a>'
    return ('<html><head><meta charset="utf-8"></head><body>'
            f"{text}<br>\n<br>\nOr {anchor}.</body></html>")


def _js(value: str) -> str:
    """A JavaScript string literal (ASCII only; "</" is split so the text can never close a script tag)."""
    return json.dumps(value).replace("</", "<\\/")


def script_text(cfg: dict[str, Any]) -> str:
    """The Apps Script with this installation's key and business name filled in as JS string literals."""
    key = str(group(cfg).get("key") or "")
    sender = cfg.get("sender") if isinstance(cfg.get("sender"), dict) else {}
    business = str(sender.get("business") or "").strip()  # blank is fine: the page then says "Stop emails from us?"
    text = TEMPLATE.read_text(encoding="utf-8")
    return text.replace("__KEY__", _js(key)).replace("__BUSINESS__", _js(business))


# ----------------------------------------------------------------------------------------------------------------
# fetching the list (no DB connection may be open while this runs)
# ----------------------------------------------------------------------------------------------------------------
class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects only to Google's own script hosts over https; a sign-in redirect gets its own message."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        parts = urllib.parse.urlsplit(newurl)
        if parts.scheme == "https" and parts.hostname in _HOSTS:
            return super().redirect_request(req, fp, code, msg, headers, newurl)
        if parts.hostname and parts.hostname.endswith("google.com"):
            raise UnsubError(SIGN_IN_MSG)
        raise UnsubError("the address redirected somewhere unexpected: check the Web app URL")


def _get(url: str) -> str:
    """One GET with a 20 second timeout; returns the text. Tests replace this function."""
    opener = urllib.request.build_opener(_Redirects)
    req = urllib.request.Request(url, headers={"User-Agent": "Reachout", "Accept": "application/json,*/*;q=0.5"})
    try:
        with opener.open(req, timeout=TIMEOUT) as resp:  # noqa: S310 (https + script.google.com prefix only)
            raw = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise UnsubError(SIGN_IN_MSG) from exc
        if exc.code == 404:
            raise UnsubError("Google did not find that address: check the Web app URL and that you deployed it") from exc
        raise UnsubError(f"Google answered HTTP {exc.code}: try again later") from exc
    except UnsubError:
        raise
    except http.client.HTTPException as exc:  # never copy its text: it can hold the request path (with the key)
        raise UnsubError("could not read the answer from Google: try again later") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise UnsubError(f"could not reach Google: {getattr(exc, 'reason', exc)}") from exc
    except ValueError as exc:
        raise UnsubError("could not read the answer from Google: check the Web app URL") from exc
    if len(raw) > MAX_BYTES:
        raise UnsubError("the answer from Google was too large")
    return raw.decode("utf-8", "replace")


def fetch(url: str, key: str) -> list[list[str]]:
    """Read the unsubscribe list from the Google page. Returns only well-formed rows ``[code, time, how]``."""
    if not valid_url(url):
        raise UnsubError(URL_ERROR)
    quoted = urllib.parse.quote(key, safe="")
    try:
        text = _get(f"{url}?key={quoted}")
    except UnsubError as exc:  # whatever a lower layer said, the key must never reach a message, the page or the log
        raise UnsubError(str(exc).replace(quoted, "...").replace(key, "...") if key else str(exc)) from None
    try:
        data = json.loads(text)
    except ValueError:
        if "accounts.google.com" in text or "ServiceLogin" in text:  # only a real sign-in page gets the sign-in advice
            raise UnsubError(SIGN_IN_MSG) from None
        raise UnsubError(NOT_LIST_MSG) from None
    if not isinstance(data, dict):
        raise UnsubError(NOT_LIST_MSG)
    if data.get("ok") is not True:
        if data.get("error") == "wrong key":
            raise UnsubError(WRONG_KEY_MSG)
        if data.get("error") == "no sheet":
            raise UnsubError(NO_SHEET_MSG)
        raise UnsubError("the script answered with an error: copy the script again and redeploy")
    raw_rows = data.get("rows")
    if not isinstance(raw_rows, list):
        raise UnsubError("the script answered in an unexpected way: copy the script again and redeploy")
    rows: list[list[str]] = []
    for row in raw_rows:
        if (not isinstance(row, list) or not row or not all(isinstance(c, str) for c in row)
                or not CODE_RE.match(row[0])):
            continue  # a bad row is ignored, never fatal
        rows.append([row[0], (row[1] if len(row) > 1 else "")[:40], (row[2] if len(row) > 2 else "")[:20]])
    return rows


# ----------------------------------------------------------------------------------------------------------------
# applying
# ----------------------------------------------------------------------------------------------------------------
def apply_rows(conn: sqlite3.Connection, rows: list[list[str]], test_token: str = "") -> dict[str, int]:
    """Apply each code once. The caller owns the transaction. Returns counts: applied / test / unknown / seen."""
    out = {"applied": 0, "test": 0, "unknown": 0, "seen": 0}
    now = iso()
    for code, clicked, how in rows:
        if not CODE_RE.match(code) or conn.execute("SELECT 1 FROM unsub_events WHERE code = ?", (code,)).fetchone():
            out["seen"] += 1
            continue
        if test_token and code == test_token:  # the user's own click on the test email's link
            conn.execute("INSERT INTO unsub_events (code, clicked_at, how, lead_id, applied_at) VALUES (?, ?, ?, NULL, ?)",
                         (code, clicked or now, how, now))
            out["test"] += 1
            continue
        row = conn.execute("SELECT id FROM leads WHERE unsub_token = ?", (code,)).fetchone()
        if row is None:  # not a code of ours: counted, never applied
            conn.execute("INSERT INTO unsub_events (code, clicked_at, how, lead_id, applied_at) VALUES (?, ?, ?, NULL, NULL)",
                         (code, clicked or now, how))
            out["unknown"] += 1
            continue
        lead = store.get_lead(conn, int(row["id"]))
        if lead is None:
            out["seen"] += 1
            continue
        conn.execute("INSERT INTO unsub_events (code, clicked_at, how, lead_id, applied_at) VALUES (?, ?, ?, ?, ?)",
                     (code, clicked or now, how, lead["id"], now))
        stage = str(lead.get("stage") or "")
        note = ""
        if stage != "opted_out":  # an earlier stop keeps its own stage, time and words
            store.set_stage(conn, lead["id"], "opted_out")
            conn.execute("UPDATE leads SET outcome_at = ? WHERE id = ?", (now, lead["id"]))
            if not str(lead.get("reply_snippet") or "").strip():  # an earlier real reply is never overwritten
                conn.execute("UPDATE leads SET reply_channel = 'email', reply_at = ?, "
                             "reply_snippet = 'Unsubscribed with the email link' WHERE id = ?", (now, lead["id"]))
            if stage in ("interested", "not_interested", "replied"):
                note = f" (was {stage.replace('_', ' ')})"
        else:
            note = " (already opted out)"
        conn.execute("UPDATE messages SET status = 'rejected', detail = 'unsubscribed' "
                     "WHERE lead_id = ? AND status IN ('draft', 'approved')", (lead["id"],))
        store.add_dnc(conn, lead, "unsubscribed (email link)")
        store.log(conn, "info", f"{lead['name']}: unsubscribed with the email link{note}")
        out["applied"] += 1
    return out


def counts(conn: sqlite3.Connection, test_token: str = "") -> dict[str, Any]:
    applied = conn.execute("SELECT COUNT(*) FROM unsub_events WHERE lead_id IS NOT NULL").fetchone()[0]
    unknown = conn.execute("SELECT COUNT(*) FROM unsub_events WHERE lead_id IS NULL AND applied_at IS NULL").fetchone()[0]
    click = ""
    if test_token:
        row = conn.execute("SELECT clicked_at FROM unsub_events WHERE code = ?", (test_token,)).fetchone()
        click = str(row["clicked_at"]) if row else ""
    return {"applied_total": int(applied), "unknown": int(unknown), "test_click_at": click}


# ----------------------------------------------------------------------------------------------------------------
# the background checker
# ----------------------------------------------------------------------------------------------------------------
class Watcher(threading.Thread):
    """Checks the Google page about every ``every_min`` minutes (first time ~60 s after start) and on request."""

    def __init__(self, settings: Any, conn_factory: Callable[[], AbstractContextManager[sqlite3.Connection]] = store.db,
                 first_delay: float = FIRST_DELAY) -> None:
        super().__init__(name="reachout-unsubscribe", daemon=True)
        self.settings = settings
        self.conn_factory = conn_factory
        self.first_delay = first_delay
        self.poll = 5.0  # seconds between looks at the settings (tests make it short)
        self._clock: Callable[[], float] = time.monotonic
        self.requests: queue.Queue[bool] = queue.Queue()
        self.running = False
        self.last_at = ""
        self.found = 0
        self.error = ""
        self._logged_error = ""
        self._stop_event = threading.Event()

    def add_request(self) -> None:
        self.requests.put(True)

    def stop(self) -> None:
        self._stop_event.set()
        self.requests.put(False)  # wake the loop

    def _log(self, level: str, msg: str) -> None:
        try:
            with self.conn_factory() as conn, conn:
                store.log(conn, level, msg)
        except Exception:
            traceback.print_exc()

    def check(self) -> dict[str, Any]:
        """One check now (also used by the loop). Never raises; the outcome is in ``error`` / the returned dict."""
        cfg = self.settings.load()
        g = group(cfg)
        url = str(g.get("url") or "").strip()
        if not url:
            return {"ok": False, "error": "no unsubscribe page is set up"}
        self.running = True
        try:
            try:
                rows = fetch(url, str(g.get("key") or ""))  # no DB connection is open here
            except UnsubError as exc:
                self.error = str(exc)
                if self.error != self._logged_error:  # the same problem is logged once, not every 30 minutes
                    self._logged_error = self.error
                    self._log("warn", f"unsubscribe page: {self.error}")
                return {"ok": False, "error": self.error}
            with self.conn_factory() as conn, conn:
                result = apply_rows(conn, rows, str(g.get("test_token") or ""))
            self.error = ""
            self._logged_error = ""
            self.last_at = iso()
            self.found = len(rows)
            if self.settings.load()["unsubscribe"].get("url") == url and g.get("verified_url") != url:
                self.settings.update({"unsubscribe": {"verified_url": url}})
            if result["applied"] or result["unknown"]:
                self._log("info", f"unsubscribe page checked: {result['applied']} new unsubscribe(s), "
                                  f"{result['unknown']} unknown code(s)")
            return {"ok": True, "rows": len(rows), **result}
        except Exception as exc:
            traceback.print_exc()
            key = str(group(self.settings.load()).get("key") or "")
            text = f"{type(exc).__name__}: {exc}"
            self.error = text.replace(key, "...") if key else text  # the key must never reach the page
            return {"ok": False, "error": self.error}
        finally:
            self.running = False

    def status(self) -> dict[str, Any]:
        cfg = self.settings.load()
        g = group(cfg)
        url = str(g.get("url") or "").strip()
        info: dict[str, Any] = {"configured": bool(url), "verified": bool(active_url(cfg)), "last_at": self.last_at,
                                "found": self.found, "applied_total": 0, "unknown": 0, "error": self.error,
                                "test_click_at": "", "running": self.running or not self.requests.empty()}
        try:
            with self.conn_factory() as conn:
                info.update(counts(conn, str(g.get("test_token") or "")))
        except Exception:
            traceback.print_exc()
        return info

    def run(self) -> None:
        start = self._clock()
        last_run: float | None = None  # when the last check ran; the next one is due `every` minutes after it
        seen_url: str | None = None  # the address as of the previous pass (None before the first pass)
        while not self._stop_event.is_set():
            forced = False
            try:
                forced = self.requests.get(timeout=max(0.02, min(self.poll, self.first_delay if last_run is None else self.poll)))
            except queue.Empty:
                pass
            if self._stop_event.is_set():
                break
            while True:  # one check answers every queued request
                try:
                    forced = self.requests.get_nowait() or forced
                except queue.Empty:
                    break
            cfg = self.settings.load()  # read every pass: a changed interval or a freshly pasted address counts at once
            url = str(group(cfg).get("url") or "").strip()
            try:
                every = max(5.0, float(group(cfg).get("every_min", 30)))
            except (TypeError, ValueError):
                every = 30.0
            now = self._clock()
            newly_set = seen_url is not None and bool(url) and url != seen_url
            seen_url = url
            due = start + self.first_delay if last_run is None else last_run + every * 60
            if not (forced or newly_set or now >= due):
                continue
            last_run = now
            if url:
                self.check()
