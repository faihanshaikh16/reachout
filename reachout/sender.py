"""Background sender thread: sends approved messages during the send window, up to the daily caps, spread evenly
over the rest of the window. It owns the WhatsApp Web browser (all WhatsApp work goes through its command queue).

Safety: test mode only sends to the user's own number / address; every send is claimed in the database first
(store.claim_for_send); unclear results become "check_manually" and are never resent; WhatsApp pauses itself on a
login screen, a block/limit screen or 3 failures in a row.
"""

import ctypes
import queue
import random
import sqlite3
import threading
import time
import traceback
from datetime import datetime, timedelta
from typing import Any

from reachout import mailboxes, mailer, replies, store, unsubscribe, wa_accounts, whatsapp, writer
from reachout.config import Settings, iso, now_ist, window_bounds
from reachout.segment import segment_of
from reachout.contacts import is_free_mail, wa_digits
from reachout.mailer import MailAuthError, MailNotSent, MailUncertain, send_mail
from reachout.whatsapp import WaResult, WhatsApp

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001
_ES_DISPLAY_REQUIRED = 0x00000002
CHANNELS = ("whatsapp", "email")
MAX_OPEN_WINDOWS = 3  # WhatsApp windows kept open at once (each uses about 0.5 GB of memory)
SCAN_PAUSE = wa_accounts.SCAN_PAUSE
BLOCK_PAUSE = "WhatsApp shows a block / limit screen on this number - all WhatsApp sending stopped"
IN_USE_MARK = "Opening in existing browser session"
FAILS_PAUSE = "3 problems in a row - check the log, then resume it"


def _keep_awake(on: bool) -> None:
    try:
        flags = _ES_CONTINUOUS | (_ES_SYSTEM_REQUIRED | _ES_DISPLAY_REQUIRED if on else 0)
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
    except (AttributeError, OSError):
        pass


def sent_today(conn: sqlite3.Connection, channel: str, now: datetime) -> int:
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return int(conn.execute(
        "SELECT COUNT(*) FROM messages WHERE channel = ? AND status IN ('sending', 'sent', 'check_manually', 'bounced') "
        "AND sending_at >= ?", (channel, iso(start)),
    ).fetchone()[0])


def queue_rows(conn: sqlite3.Connection, channel: str, settings: dict[str, Any]) -> list[sqlite3.Row]:
    """Approved messages waiting to go out on ``channel`` (test mode: only test leads)."""
    test_only = " AND l.is_test = 1" if settings.get("test_mode") else ""
    return conn.execute(
        "SELECT m.*, l.phone_e164, l.email AS lead_email, l.stage AS lead_stage, l.is_test FROM messages m "
        "JOIN leads l ON l.id = m.lead_id WHERE m.status = 'approved' AND m.channel = ?" + test_only +
        " AND l.stage NOT IN ('opted_out', 'not_interested', 'interested', 'replied') ORDER BY m.approved_at, m.id",
        (channel,),
    ).fetchall()


class Sender(threading.Thread):
    def __init__(self, settings: Settings) -> None:
        super().__init__(name="reachout-sender", daemon=True)
        self.settings = settings
        self.commands: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.lock = threading.Lock()
        self.state: dict[str, Any] = {
            "wa": "not started", "wa_detail": "", "paused": {"whatsapp": "", "email": ""},
            "next_due": {"whatsapp": "", "email": ""}, "mb_next_due": {}, "awake": False, "last_test": "", "busy": "",
            "wa_next_due": {}, "wa_accounts": {},
            "replies": {"last_at": "", "summary": [], "running": False, "error": ""},
        }
        self._replies_at: float | None = None  # monotonic time of the last automatic reply check
        self._fails = {"whatsapp": 0, "email": 0}
        self._mb_due: dict[int, datetime] = {}  # when each mailbox may send again
        self._mb_fails: dict[int, int] = {}  # problems in a row per mailbox
        self._said_no_mailbox = False
        self._said_warming: set[int] = set()
        self._was_off: set[int] = set()  # mailboxes that were paused / off last tick (a fresh start when they come back)
        self._was: dict[int, WhatsApp] = {}  # one WhatsApp window per number
        self._wa_used: dict[int, float] = {}  # when each window was last used (for closing the least recently used)
        self._wa_due: dict[int, datetime] = {}  # when each number may send again
        self._wa_fails: dict[int, int] = {}  # problems in a row per number
        self._wa_was_off: set[int] = set()  # numbers that were paused / off last tick
        self._stop = threading.Event()

    # ------------------------------------------------------------------------------------------------ plumbing
    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {**self.state, "paused": dict(self.state["paused"]), "next_due": dict(self.state["next_due"]),
                    "mb_next_due": dict(self.state["mb_next_due"]),
                    "wa_next_due": dict(self.state["wa_next_due"]),
                    "wa_accounts": {k: dict(v) for k, v in self.state["wa_accounts"].items()},
                    "replies": {**self.state["replies"], "summary": list(self.state["replies"]["summary"])}}

    def _set(self, **values: Any) -> None:
        with self.lock:
            self.state.update(values)

    def pause(self, channel: str, reason: str) -> None:
        with self.lock:
            self.state["paused"][channel] = reason
        with store.db() as conn, conn:
            store.log(conn, "warn", f"{channel} paused: {reason}")

    def resume(self, channel: str) -> None:
        with self.lock:
            self.state["paused"][channel] = ""
        self._fails[channel] = 0
        if channel == "email":
            self._mb_fails.clear()

    def stop(self) -> None:
        self._stop.set()
        self.commands.put(("quit", None))

    def wa(self, acc: dict[str, Any]) -> WhatsApp:
        """This number's WhatsApp window driver. Before one more window than MAX_OPEN_WINDOWS opens, the least
        recently used open window is closed."""
        acc_id = int(acc["id"])
        mine = self._was.get(acc_id)
        if mine is None:
            cfg = self.settings.load()
            mine = WhatsApp(wa_accounts.profile_dir(acc), browser_channel=cfg.get("wa_browser", "chrome"))
            self._was[acc_id] = mine
        if not mine.is_open:
            others = [i for i, w in self._was.items() if i != acc_id and w.is_open]
            while len(others) >= MAX_OPEN_WINDOWS:
                oldest = min(others, key=lambda i: self._wa_used.get(i, 0.0))
                self._was[oldest].close()
                others.remove(oldest)
        self._wa_used[acc_id] = time.monotonic()
        return mine

    def _close_stale_windows(self, every: list[dict[str, Any]]) -> None:
        """Close the windows of numbers that no longer exist or are turned off."""
        live = {a["id"] for a in every if a["enabled"]}
        for acc_id in [i for i in self._was if i not in live]:
            self._was.pop(acc_id).close()
            self._wa_used.pop(acc_id, None)

    def _close_all_windows(self) -> None:
        for window in list(self._was.values()):
            try:
                window.close()
            except Exception:
                pass
        self._was.clear()

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                command, arg = self.commands.get(timeout=10)
            except queue.Empty:
                command, arg = "tick", None
            if command == "quit":
                break
            try:
                if command == "tick":
                    self._tick()
                elif command == "check_replies":
                    self._check_replies_now()
                elif command == "open_wa":
                    self._open_wa(arg)
                elif command == "test_wa":
                    self._test_wa(arg)
                elif command == "test_email":
                    self._test_email(arg)
            except Exception as exc:  # keep the thread alive, report the problem
                self._set(busy="")
                with store.db() as conn, conn:
                    store.log(conn, "error", f"sender: {type(exc).__name__}: {exc}")
                traceback.print_exc()
        _keep_awake(False)
        self._close_all_windows()
        whatsapp.shutdown()

    # ------------------------------------------------------------------------------------------------ WhatsApp tools
    def _pick_account(self, acc_id: int | None) -> dict[str, Any] | None:
        """The number a tool command is for (None = the first turned-on number)."""
        with store.db() as conn:
            if acc_id is not None:
                return wa_accounts.get(conn, int(acc_id))
            found = wa_accounts.list_all(conn, enabled_only=True)
        return found[0] if found else None

    def _set_wa(self, acc_id: int, wa: str, detail: str = "") -> None:
        """Remember one number's window state; ``state['wa']`` summarises all numbers for the top chip."""
        with self.lock:
            self.state["wa_accounts"][str(acc_id)] = {"wa": wa, "detail": detail}
            ready = any(v["wa"] == "ready" for v in self.state["wa_accounts"].values())
            self.state["wa"] = "ready" if ready else wa
            self.state["wa_detail"] = detail

    def _open_wa(self, acc_id: int | None = None) -> None:
        acc = self._pick_account(acc_id)
        if acc is None:
            self._set(last_test="WhatsApp: no WhatsApp number is set up yet")
            return
        if not acc["enabled"]:
            self._set(last_test=f"WhatsApp: {acc['label']} is turned off. Turn this number on first.")
            return
        self._set(busy=f"opening WhatsApp Web ({acc['label']})")
        self._set_wa(acc["id"], "opening")
        result = self.wa(acc).status(timeout_s=90)
        self._set_wa(acc["id"], result.result, result.detail)
        self._set(busy="")
        if result.result == "ready":
            if str(acc["paused_reason"]).startswith("scan"):
                with store.db() as conn:
                    wa_accounts.set_state(conn, acc["id"], paused_reason="")
            if self.state["paused"]["whatsapp"].startswith("scan"):
                self.resume("whatsapp")

    def _test_wa(self, arg: Any) -> None:
        acc_id, text = arg if isinstance(arg, tuple) else (None, arg)
        cfg = self.settings.load()
        digits = wa_digits(_own_e164(cfg))
        if not digits:
            self._set(last_test="WhatsApp test: put your own number in Settings first")
            return
        acc = self._pick_account(acc_id)
        if acc is None:
            self._set(last_test="WhatsApp test: no WhatsApp number is set up yet")
            return
        if not acc["enabled"]:
            self._set(last_test=f"WhatsApp test: {acc['label']} is turned off. Turn this number on first.")
            return
        self._set(busy=f"WhatsApp self-test ({acc['label']})")
        window = self.wa(acc)
        result = window.send(digits, text, preflight=False)
        diag = window.diagnose()
        self._set(busy="", last_test=f"WhatsApp test to your number (from {acc['label']}): {result.result} "
                                     f"{result.detail} | page: {diag}")
        with store.db() as conn, conn:
            store.log(conn, "info", f"WhatsApp self-test from {acc['label']}: {result.result} {result.detail}")
            if result.result == "sent":
                row = wa_accounts.get(conn, acc["id"])
                if row and str(row["paused_reason"]).startswith("scan"):
                    wa_accounts.set_state(conn, acc["id"], paused_reason="")
                    store.log(conn, "info", f"WhatsApp number {acc['label']} is linked and ready to send")

    def _test_email(self, text: str) -> None:
        cfg = self.settings.load()
        to = cfg.get("test_email", "")
        if not to:
            self._set(last_test="Email test: put your own email address in Settings first")
            return
        with store.db() as conn:
            outreach = mailboxes.list_all(conn, role="outreach", enabled_only=True)
        smtp = mailboxes.smtp_settings(outreach[0]) if outreach else cfg["smtp"]
        extra: dict[str, Any] = {}
        url = unsubscribe.active_url(cfg)
        if url:  # the test email carries a clickable link too, with its own code (never a lead's)
            token = str(unsubscribe.group(cfg).get("test_token") or "")
            if not unsubscribe.CODE_RE.match(token):
                token = unsubscribe.new_code()
                try:
                    self.settings.update({"unsubscribe": {"test_token": token}})
                except Exception:  # the file could not be saved: use this code for this one email and carry on
                    pass
            link = unsubscribe.link_for(url, token)
            extra["html"] = unsubscribe.to_html(text, link)
            text = unsubscribe.add_line(text, link)
            extra["unsubscribe_url"] = link
        try:
            ref = send_mail(smtp, cfg["sender"], to, "Reachout test email", text,
                           reply_to=mailer.reply_address(cfg), **extra)
            outcome = f"Email test sent to {to} ({ref})"
        except (MailNotSent, MailUncertain) as exc:
            outcome = f"Email test failed: {exc}"
        self._set(last_test=outcome)
        with store.db() as conn, conn:
            store.log(conn, "info", outcome)

    # ------------------------------------------------------------------------------------------------ the schedule
    def _tick(self) -> None:
        cfg = self.settings.load()
        now = now_ist()
        bounds = window_bounds(cfg, now)
        if self._was:
            with store.db() as conn:
                self._close_stale_windows(wa_accounts.list_all(conn))
        active = bool(cfg.get("sending_enabled")) and bounds is not None and bounds[0] <= now < bounds[1]
        if active != self.state["awake"]:
            _keep_awake(active)
            self._set(awake=active)
        if not active or bounds is None:
            return
        self._auto_replies(cfg)
        for channel in CHANNELS:
            if not cfg["channels"].get(channel) or self.state["paused"][channel]:
                continue
            if channel == "email":
                self._tick_email(cfg, now, bounds)
            else:
                self._tick_whatsapp(cfg, now, bounds)

    def _tick_whatsapp(self, cfg: dict[str, Any], now: datetime, bounds: tuple[datetime, datetime]) -> None:
        """WhatsApp goes out per number: each has its own daily limit, pause state and spacing, and they take turns
        (the one that sent least today goes first)."""
        with store.db() as conn:
            waiting = [dict(r) for r in queue_rows(conn, "whatsapp", cfg)]
            every = wa_accounts.list_all(conn)
            self._close_stale_windows(every)
            self._forget_resumed_wa(every)
            first_acc = wa_accounts.first_accounts(conn, [m["lead_id"] for m in waiting if m["kind"] == "follow_up"])
            ready = [a for a in every if a["enabled"] and not a["paused_reason"]
                     and wa_accounts.room_today(conn, a, now) > 0
                     and not (self._wa_due.get(a["id"]) and now < self._wa_due[a["id"]])]
            ready.sort(key=lambda a: (wa_accounts.sent_today(conn, a["id"], now), a["id"]))
        self._publish_wa_due({a["id"] for a in every})
        for acc in ready:
            if not waiting or self.state["paused"]["whatsapp"] or not self.settings.load()["channels"].get("whatsapp"):
                return
            msg = next((m for m in waiting if wa_accounts.may_send(acc["id"], m, first_acc)), None)
            if msg is None:
                continue
            waiting = [m for m in waiting if m["id"] != msg["id"]]
            self._send_one(msg, "whatsapp", cfg, wa_acc=acc)
            now = now_ist()
            with store.db() as conn:
                room = wa_accounts.room_today(conn, wa_accounts.get(conn, acc["id"]) or acc, now)
            mine = sum(1 for m in waiting if wa_accounts.may_send(acc["id"], m, first_acc))
            self._schedule_wa(acc["id"], cfg, bounds, now, max(0, min(room, mine)))

    def _forget_resumed_wa(self, every: list[dict[str, Any]]) -> None:
        """A number the user resumed or turned back on starts with a clean slate (fresh failure count, no wait)."""
        for acc in every:
            if acc["paused_reason"] or not acc["enabled"]:
                self._wa_was_off.add(acc["id"])
            elif acc["id"] in self._wa_was_off:
                self._wa_was_off.discard(acc["id"])
                self._wa_fails.pop(acc["id"], None)
                self._wa_due.pop(acc["id"], None)

    def _schedule_wa(self, acc_id: int, cfg: dict[str, Any], bounds: tuple[datetime, datetime],
                     now: datetime, left: int) -> None:
        """Spread what is left evenly over the rest of today's window, per number, with +-20% jitter and never under
        the minimum gap."""
        minimum = float(cfg["min_gap_s"].get("whatsapp", 120))
        seconds_left = (bounds[1] - now).total_seconds()
        gap = max(minimum, seconds_left / (left + 1) if left else 0.0) * random.uniform(0.8, 1.2)
        self._wa_due[acc_id] = now + timedelta(seconds=max(minimum, gap))
        self._publish_wa_due(None)

    def _publish_wa_due(self, existing: set[int] | None) -> None:
        """Show each number's next send time; ``next_due['whatsapp']`` is the earliest of them."""
        if existing is not None:
            for acc_id in [i for i in self._wa_due if i not in existing]:
                del self._wa_due[acc_id]
        with self.lock:
            self.state["wa_next_due"] = {str(i): iso(d) for i, d in self._wa_due.items()}
            earliest = min(self._wa_due.values()) if self._wa_due else None
            self.state["next_due"]["whatsapp"] = iso(earliest) if earliest else ""

    def _tick_email(self, cfg: dict[str, Any], now: datetime, bounds: tuple[datetime, datetime]) -> None:
        """Email goes out per mailbox: each has its own warm-up cap, pause state and spacing; ``caps.email`` limits all
        of them together."""
        with store.db() as conn:
            overall = int(cfg["caps"].get("email", 0)) - sent_today(conn, "email", now)
            waiting = [dict(r) for r in queue_rows(conn, "email", cfg)]
            every = mailboxes.list_all(conn, role="outreach")
            boxes = [m for m in every if m["enabled"]]
            self._forget_resumed(every)
            if not boxes and waiting and not self._said_no_mailbox:
                self._said_no_mailbox = True
                with conn:
                    store.log(conn, "info", "email: no sending mailbox is set up yet (Settings > Mailboxes)")
            first_mb = _first_mailboxes(conn, [m["lead_id"] for m in waiting if m["kind"] == "follow_up"])
            test = bool(cfg.get("test_mode"))
            ready = [mb for mb in boxes if not mb["paused_reason"] and _room(conn, mb, now, test) > 0
                     and not (self._mb_due.get(mb["id"]) and now < self._mb_due[mb["id"]])]
            ready.sort(key=lambda mb: (mailboxes.sent_today(conn, mb["id"], now), mb["id"]))
            if waiting and not ready:
                self._say_warming(conn, boxes, now)
        for mb in ready:
            if overall <= 0 or not waiting:
                return
            msg = next((m for m in waiting if _mailbox_may_send(mb["id"], m, first_mb)), None)
            if msg is None:
                continue
            waiting = [m for m in waiting if m["id"] != msg["id"]]
            self._send_one(msg, "email", cfg, mb)
            overall -= 1
            now = now_ist()
            with store.db() as conn:
                room = _room(conn, mailboxes.get(conn, mb["id"]) or mb, now, bool(cfg.get("test_mode")))
            mine = sum(1 for m in waiting if _mailbox_may_send(mb["id"], m, first_mb))
            left = max(0, min(room, mine, overall))
            self._schedule_mailbox(mb["id"], cfg, bounds, now, left)

    def _forget_resumed(self, every: list[dict[str, Any]]) -> None:
        """A mailbox the user resumed or turned back on starts with a clean slate (fresh failure count, no wait)."""
        for mb in every:
            if mb["paused_reason"] or not mb["enabled"]:
                self._was_off.add(mb["id"])
            elif mb["id"] in self._was_off:
                self._was_off.discard(mb["id"])
                self._mb_fails.pop(mb["id"], None)
                self._mb_due.pop(mb["id"], None)

    def _say_warming(self, conn: sqlite3.Connection, boxes: list[dict[str, Any]], now: datetime) -> None:
        """Tell the log (once per mailbox) why approved email is not going out: the mailbox is still warming up."""
        for mb in boxes:
            if mb["paused_reason"] or mb["id"] in self._said_warming:
                continue
            if mailboxes.outreach_cap(mb, now.date()) <= 0:
                self._said_warming.add(mb["id"])
                with conn:
                    store.log(conn, "info", f"mailbox {mb['from_email']} is still warming up (no outreach emails until "
                                            f"{mailboxes.outreach_start(mb).isoformat()}); test mode sends anyway")

    def _schedule_mailbox(self, mb_id: int, cfg: dict[str, Any], bounds: tuple[datetime, datetime],
                          now: datetime, left: int) -> None:
        """Same spreading rule as before, per mailbox, with +-20% jitter and never under the minimum gap."""
        minimum = float(cfg["min_gap_s"].get("email", 180))
        seconds_left = (bounds[1] - now).total_seconds()
        gap = max(minimum, seconds_left / (left + 1) if left else 0.0) * random.uniform(0.8, 1.2)
        self._mb_due[mb_id] = now + timedelta(seconds=max(minimum, gap))
        with self.lock:
            self.state["mb_next_due"][str(mb_id)] = iso(self._mb_due[mb_id])

    def _email_mailbox(self, conn: sqlite3.Connection, msg: dict[str, Any],
                       mb: dict[str, Any] | None) -> dict[str, Any] | None:
        """The mailbox this email goes out from (None: nothing can send it right now)."""
        if mb is not None:
            return mb
        now = now_ist()
        wanted = int(msg["mailbox_id"]) if msg.get("mailbox_id") else None
        if wanted is None and msg["kind"] == "follow_up":
            wanted = _first_mailboxes(conn, [msg["lead_id"]]).get(msg["lead_id"])
        if wanted is None:
            return mailboxes.pick_for_send(conn, now)
        found = mailboxes.get(conn, wanted)
        ok = found is not None and mailboxes.room_today(conn, found, now) > 0
        return found if ok else None

    def _wa_account(self, conn: sqlite3.Connection, msg: dict[str, Any]) -> dict[str, Any] | None:
        """The number this WhatsApp message goes out from, chosen like the tick does (None: no number can send it now)."""
        now = now_ist()
        accounts = wa_accounts.list_all(conn, enabled_only=True)
        first = wa_accounts.first_accounts(conn, [msg["lead_id"]]) if msg["kind"] == "follow_up" else {}
        able = [a for a in accounts if not a["paused_reason"] and wa_accounts.room_today(conn, a, now) > 0
                and wa_accounts.may_send(a["id"], msg, first)]
        able.sort(key=lambda a: (wa_accounts.sent_today(conn, a["id"], now), a["id"]))
        return able[0] if able else None

    def _send_one(self, msg: dict[str, Any], channel: str, cfg: dict[str, Any],
                  mb: dict[str, Any] | None = None, wa_acc: dict[str, Any] | None = None) -> None:
        with store.db() as conn:
            lead = store.get_lead(conn, msg["lead_id"])
            if lead is None:
                return
            if store.is_dnc(conn, lead):
                with conn:
                    conn.execute("UPDATE messages SET status = 'rejected', detail = 'on the Do-Not-Contact list' "
                                 "WHERE id = ?", (msg["id"],))
                return
            if segment_of(lead.get("source")) == "ecom":  # e-commerce leads: US email needs the postal address
                why = ""
                if (channel == "email" and str(lead.get("country") or "").upper() == "US" and not lead["is_test"]
                      and not str(cfg["sender"].get("address") or "").strip()):
                    why = "not sent: US emails need your postal address - fill in Address in Settings > Sender"
                if why:
                    with conn:
                        conn.execute("UPDATE messages SET status = 'failed', detail = ? WHERE id = ?", (why, msg["id"]))
                    return
            if (channel == "email" and cfg["channels"].get("email_personal_only") and not lead["is_test"]
                    and segment_of(lead.get("source")) == "local" and not is_free_mail(lead["email"])):
                with conn:  # approved before the option was switched on: never emailed, nothing touched
                    conn.execute("UPDATE messages SET status = 'failed', detail = ? WHERE id = ?",
                                 ("not sent: business-domain address and 'Email only Gmail / Yahoo-type addresses' "
                                  "is on in Settings", msg["id"]))
                return
            if cfg.get("test_mode") and not _is_own_contact(cfg, lead, channel):
                with conn:  # a test lead whose contact no longer matches Settings > Testing: out of the queue
                    conn.execute("UPDATE messages SET status = 'failed', detail = ? WHERE id = ?",
                                 ("test mode: this is not your own number / email from Settings > Testing",
                                  msg["id"]))
                return
            if channel == "email":
                mb = self._email_mailbox(conn, msg, mb)
                if mb is None:
                    return  # no mailbox can send this one right now: it stays approved
            if channel == "whatsapp" and wa_acc is None:
                wa_acc = self._wa_account(conn, msg)
            if channel == "whatsapp" and wa_acc is None:
                return  # no number can send this one right now: it stays approved
            if not store.claim_for_send(conn, msg["id"]):
                return
            if channel == "whatsapp" and wa_acc is not None:
                with conn:  # remember which number sent it (its follow-up goes from the same one)
                    conn.execute("UPDATE messages SET wa_account_id = ? WHERE id = ?", (wa_acc["id"], msg["id"]))
                msg = {**msg, "wa_account_id": wa_acc["id"]}
            if channel == "email" and mb is not None:
                with conn:  # remember which mailbox sent it (its follow-up goes from the same one)
                    conn.execute("UPDATE messages SET mailbox_id = ? WHERE id = ?", (mb["id"], msg["id"]))
                msg = {**msg, "mailbox_id": mb["id"]}
        self._set(busy=f"sending {channel} to {lead['name']}")
        try:
            if channel == "whatsapp":
                result = self.wa(wa_acc).send(wa_digits(lead["phone_e164"]), msg["body"],
                                              preflight=msg["kind"] == "first" and not lead["is_test"])
                self._finish_wa(msg, lead, result, wa_acc)
            else:
                self._send_email(msg, lead, cfg, mb)
        except Exception as exc:
            # the claim was taken and something unexpected happened: never guess, ask the user to check
            self._finish(msg, lead, "check_manually", f"unexpected error while sending: {exc}")
            raise
        finally:
            self._set(busy="")

    def _send_email(self, msg: dict[str, Any], lead: dict[str, Any], cfg: dict[str, Any],
                    mb: dict[str, Any] | None) -> None:
        if mb is None:
            self._finish(msg, lead, "approved", "no sending mailbox is set up")
            return
        in_reply_to = ""
        if msg["kind"] == "follow_up":
            with store.db() as conn:
                row = conn.execute("SELECT provider_ref FROM messages WHERE lead_id = ? AND kind = 'first' AND "
                                   "status = 'sent' AND channel = 'email'", (lead["id"],)).fetchone()
            in_reply_to = row["provider_ref"] if row and row["provider_ref"].startswith("<") else ""
        body = msg["body"]
        extra: dict[str, Any] = {}
        url = unsubscribe.active_url(cfg)
        if url:  # verified page: one fixed line under the signature + the https List-Unsubscribe header
            try:
                with store.db() as conn, conn:
                    code = unsubscribe.token_for(conn, lead["id"])
                link = unsubscribe.link_for(url, code)
                body = unsubscribe.add_line(msg["body"], link)
                extra["html"] = unsubscribe.to_html(msg["body"], link)
                extra["unsubscribe_url"] = link
            except Exception as exc:  # never block a send over this: it goes out exactly as before
                body = msg["body"]
                extra = {}
                try:
                    with store.db() as conn, conn:
                        store.log(conn, "warn", f"unsubscribe link left out of an email to {lead['name']}: {exc}")
                except Exception:  # even a failing log write must not stop the email
                    pass
        try:
            ref = send_mail(mailboxes.smtp_settings(mb), cfg["sender"], lead["email"], msg["subject"], body,
                            in_reply_to=in_reply_to, reply_to=mailer.reply_address(cfg), **extra)
        except MailAuthError as exc:
            self._finish(msg, lead, "approved", str(exc))
            self._pause_mailbox(mb, "login refused - fix this mailbox's password in Settings, then resume it")
            return
        except MailNotSent as exc:
            self._retry_or_fail(msg, lead, "email", str(exc), mb)
            return
        except MailUncertain as exc:
            self._finish(msg, lead, "check_manually", f"{exc} - look in your Sent folder")
            self._count_mb_failure(mb)
            return
        self._mb_fails[mb["id"]] = 0
        # the stored text stays the approved text (the AI-facing readers use it); the line is added again from the code
        self._finish(msg, lead, "sent", "sent by email (with unsubscribe link)" if extra else "sent by email",
                     provider_ref=ref)

    def _finish_wa(self, msg: dict[str, Any], lead: dict[str, Any], result: WaResult,
                   acc: dict[str, Any] | None = None) -> None:
        """Record a WhatsApp result. With ``acc`` the problems count against that number only (a block still stops all
        numbers); without it everything is channel-level, as before several numbers existed."""
        if result.result not in ("needs_login", "blocked"):
            if acc is not None:
                self._set_wa(acc["id"], "ready")
            else:
                self._set(wa="ready")  # the chat page opened, so the window is linked and working
        if result.result == "sent":
            if acc is not None:
                self._wa_fails.pop(acc["id"], None)
            else:
                self._fails["whatsapp"] = 0
            self._finish(msg, lead, "sent", f"WhatsApp shows: {result.detail}", provider_ref=result.detail)
        elif result.result == "not_on_wa":
            self._finish(msg, lead, "not_on_wa", result.detail)
            with store.db() as conn, conn:
                conn.execute("UPDATE leads SET wa_status = 'not_on_wa' WHERE id = ?", (lead["id"],))
                if writer.email_usable(lead, self.settings.load()):
                    store.set_stage(conn, lead["id"], "ready")
                elif not lead["email"]:
                    store.set_stage(conn, lead["id"], "skipped", "not on WhatsApp and no email")
                elif lead.get("email_status") == "bounced":
                    store.set_stage(conn, lead["id"], "skipped", "not on WhatsApp and its email bounced")
                else:
                    store.set_stage(conn, lead["id"], "skipped",
                                    "not on WhatsApp and its email is a business-domain address")
        elif result.result in ("needs_login", "blocked"):
            self._finish(msg, lead, "approved", "nothing was sent")  # back in the queue
            if acc is not None:
                self._set_wa(acc["id"], result.result, result.detail)
            if result.result == "blocked":
                reason = self._block_wa_settings(acc)
            else:
                reason = "scan the QR code in the WhatsApp window"
                if acc is not None:
                    self._pause_wa(acc, SCAN_PAUSE)
            if result.result == "blocked" or acc is None:
                self.pause("whatsapp", reason)
                self._set(wa=result.result)
        elif result.result == "not_sent" and IN_USE_MARK in result.detail:
            # the login folder is open in another Reachout / Chrome window: not this message's fault, not a "problem"
            self._finish(msg, lead, "approved", "nothing was sent (WhatsApp login open in another window)")
            with store.db() as conn, conn:
                store.log(conn, "warn", f"{acc['label'] if acc else 'WhatsApp'}: this WhatsApp login is already open "
                                        "in another Reachout or Chrome window - close the extra Reachout window")
        elif result.result == "not_sent":
            self._retry_or_fail(msg, lead, "whatsapp", result.detail, acc=acc)
        else:  # uncertain, already_in_chat
            self._finish(msg, lead, "check_manually", result.detail)
            self._count_wa_failure(acc)

    def _block_wa_settings(self, acc: dict[str, Any] | None) -> str:
        """A block / limit screen must survive a restart: switch WhatsApp off in Settings and pause the number.
        Returns the reason text for the channel pause (the caller pauses the channel)."""
        self.settings.update({"channels": {"whatsapp": False}})
        reason = "WhatsApp shows a block / limit screen - stopped, and 'Send by WhatsApp' was switched off in Settings"
        if acc is not None:
            self._pause_wa(acc, BLOCK_PAUSE)
            reason += f" [{acc['label']}]"
        return reason

    # ------------------------------------------------------------------------------------------------ replies
    def _auto_replies(self, cfg: dict[str, Any]) -> None:
        """Every ``every_min`` minutes inside the send window: read the chat list of each number whose window is
        already open and ready. Never opens a window. Runs on the sender thread, so it cannot overlap a send."""
        rcfg = cfg.get("replies") or {}
        if not rcfg.get("auto"):
            return
        try:
            gap = max(1.0, float(rcfg.get("every_min", 30))) * 60
        except (TypeError, ValueError):
            gap = 1800.0
        if self._replies_at is not None and time.monotonic() - self._replies_at < gap:
            return
        with store.db() as conn:
            accounts = [a for a in wa_accounts.list_all(conn) if a["enabled"] and not a["paused_reason"]]
        with self.lock:
            windows = {k: dict(v) for k, v in self.state["wa_accounts"].items()}
        todo = [a for a in accounts if (w := self._was.get(a["id"])) is not None and w.is_open
                and windows.get(str(a["id"]), {}).get("wa") == "ready"]
        self._replies_at = time.monotonic()
        if todo:
            self._run_reply_scans(todo, cfg, open_windows=False)

    def _check_replies_now(self) -> None:
        """The "Check replies now" button: any time, opens each number's window if needed."""
        cfg = self.settings.load()
        with store.db() as conn:
            accounts = [a for a in wa_accounts.list_all(conn) if a["enabled"]]
        todo: list[dict[str, Any]] = []
        skipped: list[str] = []
        for acc in accounts:
            reason = str(acc["paused_reason"] or "")
            if reason == BLOCK_PAUSE:
                skipped.append(f"{acc['label']}: paused - WhatsApp showed a block / limit screen")
            elif reason.startswith("scan"):
                skipped.append(f"{acc['label']}: paused - scan the QR code first")
            else:
                todo.append(acc)
        self._replies_at = time.monotonic()
        self._run_reply_scans(todo, cfg, open_windows=True, extra=skipped)

    def _run_reply_scans(self, accounts: list[dict[str, Any]], cfg: dict[str, Any], *, open_windows: bool,
                         extra: list[str] | None = None) -> None:
        lines: list[str] = list(extra or [])
        error = ""
        with self.lock:
            self.state["replies"]["running"] = True
        try:
            for acc in accounts:
                self._set(busy=f"checking WhatsApp replies ({acc['label']})")
                try:
                    window = self.wa(acc) if open_windows else self._was[acc["id"]]
                    result = replies.scan_number(window, acc, cfg, restore=open_windows)
                    self._reply_result(acc, result)
                    lines.append(str(result.get("text") or f"{acc['label']}: checked"))
                    if result.get("screen") == "blocked":  # a block stops every number, as for sends
                        lines.append(f"{acc['label']}: WhatsApp showed a block / limit screen - all WhatsApp stopped")
                        break
                except Exception as exc:  # one number's problem must not stop the others
                    error = f"{acc['label']}: {type(exc).__name__}: {exc}"
                    lines.append(f"{acc['label']}: could not check replies ({type(exc).__name__})")
                    with store.db() as conn, conn:
                        store.log(conn, "error", f"reply check for {acc['label']}: {type(exc).__name__}: {exc}")
        finally:
            with self.lock:
                self.state["replies"] = {"last_at": iso(), "summary": lines, "running": False, "error": error}
            self._set(busy="")
        with store.db() as conn, conn:
            for line in lines:
                store.log(conn, "info", f"replies: {line}")

    def _reply_result(self, acc: dict[str, Any], result: dict[str, Any]) -> None:
        """Window state / pauses from what a chat-list scan saw (same effects as a send that met the screen)."""
        screen = result.get("screen")
        if screen == "needs_login":
            self._set_wa(acc["id"], "needs_login")
            self._pause_wa(acc, SCAN_PAUSE)
        elif screen == "blocked":
            self._set_wa(acc["id"], "blocked")
            reason = self._block_wa_settings(acc)
            self.pause("whatsapp", reason)
            self._set(wa="blocked")
        elif screen == "ready":
            self._set_wa(acc["id"], "ready")

    def _retry_or_fail(self, msg: dict[str, Any], lead: dict[str, Any], channel: str, detail: str,
                       mb: dict[str, Any] | None = None, acc: dict[str, Any] | None = None) -> None:
        status = "approved" if msg["attempts"] + 1 < 2 else "failed"
        self._finish(msg, lead, status, f"not sent: {detail}")
        if channel == "email" and mb is not None:
            self._count_mb_failure(mb)
        elif channel == "whatsapp":
            self._count_wa_failure(acc)
        else:
            self._count_failure(channel)

    def _count_wa_failure(self, acc: dict[str, Any] | None) -> None:
        """Count a problem against one number (three in a row pause it); no number = channel-level as before."""
        if acc is None:
            self._count_failure("whatsapp")
            return
        self._wa_fails[acc["id"]] = self._wa_fails.get(acc["id"], 0) + 1
        if self._wa_fails[acc["id"]] >= 3:
            self._pause_wa(acc, FAILS_PAUSE)

    def _pause_wa(self, acc: dict[str, Any], reason: str) -> None:
        """Pause one WhatsApp number only (saved in the database, so it survives a restart)."""
        self._wa_was_off.add(acc["id"])
        with store.db() as conn:
            wa_accounts.set_state(conn, acc["id"], paused_reason=reason)
            with conn:
                store.log(conn, "warn", f"WhatsApp number {acc['label']} paused: {reason}")

    def _count_mb_failure(self, mb: dict[str, Any]) -> None:
        self._mb_fails[mb["id"]] = self._mb_fails.get(mb["id"], 0) + 1
        if self._mb_fails[mb["id"]] >= 3:
            self._pause_mailbox(mb, "3 problems in a row - check the log, then resume it")

    def _pause_mailbox(self, mb: dict[str, Any], reason: str) -> None:
        """Pause one mailbox only (the other mailboxes keep sending)."""
        self._was_off.add(mb["id"])
        with store.db() as conn:
            mailboxes.set_state(conn, mb["id"], paused_reason=reason)
            with conn:
                store.log(conn, "warn", f"mailbox {mb['from_email']} paused: {reason}")

    def _count_failure(self, channel: str) -> None:
        self._fails[channel] += 1
        if self._fails[channel] >= 3:
            self.pause(channel, "3 problems in a row - check the log, then resume")

    def _finish(self, msg: dict[str, Any], lead: dict[str, Any], status: str, detail: str, *,
                provider_ref: str = "") -> None:
        with store.db() as conn, conn:
            conn.execute(
                "UPDATE messages SET status = ?, detail = ?, provider_ref = CASE WHEN ? != '' THEN ? ELSE provider_ref "
                "END, sent_at = CASE WHEN ? = 'sent' THEN ? ELSE sent_at END, "
                "sending_at = CASE WHEN ? IN ('approved', 'failed', 'not_on_wa') THEN NULL ELSE sending_at END, "
                "mailbox_id = CASE WHEN ? = 'approved' AND channel = 'email' THEN NULL ELSE mailbox_id END, "
                "wa_account_id = CASE WHEN ? IN ('approved', 'failed') AND channel = 'whatsapp' AND kind = 'first' THEN NULL "
                "ELSE wa_account_id END WHERE id = ?",
                (status, detail[:500], provider_ref, provider_ref, status, iso(), status, status, status, msg["id"]),
            )
            if status == "sent":
                # a stop / reply that arrived while the email was leaving is not undone by the send finishing
                conn.execute("UPDATE leads SET stage = ?, skip_reason = '', updated_at = ? WHERE id = ? AND stage NOT IN "
                             "('opted_out', 'not_interested', 'interested', 'replied')",
                             ("followed_up" if msg["kind"] == "follow_up" else "contacted", iso(), lead["id"]))
            elif status == "check_manually":
                store.set_stage(conn, lead["id"], "check_manually")
            store.log(conn, "info" if status == "sent" else "warn",
                      f"{msg['channel']} {msg['kind']} to {lead['name']}: {status} ({detail[:120]})")


def _room(conn: sqlite3.Connection, mb: dict[str, Any], now: datetime, test_mode: bool) -> int:
    """Emails this mailbox may still send today. Test mode skips the warm-up wait (test mail goes to the user only)."""
    if test_mode and mb["enabled"] and not mb["paused_reason"] and mb["role"] == "outreach":
        return max(0, int(mb["daily_max"]) - mailboxes.sent_today(conn, mb["id"], now))
    return mailboxes.room_today(conn, mb, now)


def _first_mailboxes(conn: sqlite3.Connection, lead_ids: list[int]) -> dict[int, int]:
    """lead id -> mailbox that sent that lead's first email (only leads where it is known)."""
    found: dict[int, int] = {}
    for lead_id in set(lead_ids):
        row = conn.execute("SELECT mailbox_id FROM messages WHERE lead_id = ? AND kind = 'first' AND channel = 'email' "
                           "AND status IN ('sent', 'check_manually') AND mailbox_id IS NOT NULL",
                           (lead_id,)).fetchone()
        if row:
            found[lead_id] = int(row["mailbox_id"])
    return found


def _mailbox_may_send(mb_id: int, msg: dict[str, Any], first_mb: dict[int, int]) -> bool:
    if msg.get("mailbox_id"):
        return int(msg["mailbox_id"]) == mb_id
    if msg["kind"] == "follow_up" and msg["lead_id"] in first_mb:
        return first_mb[msg["lead_id"]] == mb_id
    return True


def _own_e164(cfg: dict[str, Any]) -> str:
    from reachout.contacts import phone_info

    return phone_info(cfg.get("test_phone", ""))[0]


def _is_own_contact(cfg: dict[str, Any], lead: dict[str, Any], channel: str) -> bool:
    if channel == "whatsapp":
        own = _own_e164(cfg)
        return bool(own) and lead.get("phone_e164") == own
    return bool(cfg.get("test_email")) and lead.get("email", "").lower() == cfg["test_email"].strip().lower()
