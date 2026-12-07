"""Mailbox warm-up engine: warm-up mails between our own mailboxes, an IMAP pass that rescues them from spam, marks
them read and sometimes answers them, the "send a test email" button, and the per-mailbox numbers for the screen.

Warm-up mails only ever go to another mailbox row of this app or to an address on the user's own warm-up list. They are sent only inside the send window while
sending is switched on (test mode does not stop them). Reading mail (IMAP) works at any time of day."""

import imaplib
import json
import logging
import queue
import random
import re
import smtplib
import sqlite3
import threading
from datetime import datetime, timedelta
from email import message_from_bytes
from email.utils import make_msgid
from typing import Any

from reachout import config, mailboxes, mailer, store, warmup_list, warmup_text

log = logging.getLogger("reachout.mailwork")

TICK_S = 30
IMAP_EVERY_S = 15 * 60
MIN_GAP_S = 600
FIRST_LOOK_DAYS = 3
REPLY_CHANCE = 0.30
FLAG_CHANCE = 0.10
MAX_REPLIES_PER_THREAD = 2
FETCH_BATCH = 50
JUNK_NAMES = ("Spam", "Junk", "[Gmail]/Spam", "Junk E-mail", "Bulk Mail")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_HEADERS = "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID IN-REPLY-TO FROM SUBJECT)])"


def _connect(host: str, port: int) -> Any:
    """The one place that opens an IMAP connection (tests replace it)."""
    return imaplib.IMAP4_SSL(host, port, timeout=30)


def norm_id(value: str) -> str:
    return re.sub(r"[\s<>]", "", str(value or "")).lower()


def _first_name(mb: dict[str, Any]) -> str:
    name = str(mb.get("from_name") or "").strip()
    return name.split()[0] if name else str(mb["from_email"]).split("@")[0]


def _usable(mb: dict[str, Any]) -> bool:
    return bool(mb["enabled"]) and not mb["paused_reason"]


def _reads_ok(mb: dict[str, Any]) -> bool:
    """True when this mailbox's inbox is read (switched on) and the last check passed: it can receive warm-up mail."""
    return bool(mb.get("imap_enabled")) and str(mb.get("imap_status") or "").startswith("ok")


def _sender_cfg(cfg: dict[str, Any]) -> dict[str, str]:
    return cfg.get("sender") or {}


# ------------------------------------------------------------------------------------------------ the stats
def _manual(cfg: dict[str, Any]) -> bool:
    return bool((cfg.get("warmup") or {}).get("manual", True))


def _receivers(boxes: list[dict[str, Any]], mb: dict[str, Any], manual: bool) -> list[dict[str, Any]]:
    """Other mailboxes that may get warm-up mail from ``mb``. Automatic mode: only inbox-reading ones that pass their
    check. Manual mode: also those with inbox reading off (the user handles that inbox by hand)."""
    return [m for m in boxes if m["id"] != mb["id"]
            and (_reads_ok(m) or (manual and not m.get("imap_enabled")))]


def mailbox_stats(conn: sqlite3.Connection, now: datetime,
                  worker: "MailWorker | None" = None) -> dict[int, dict[str, Any]]:
    manual = _manual(worker.settings.load()) if worker is not None else _manual(config.DEFAULTS)
    listed = manual and bool(warmup_list.enabled_contacts(conn))
    since = config.iso(now - timedelta(days=7))
    out: dict[int, dict[str, Any]] = {}
    usable = [m for m in mailboxes.list_all(conn, enabled_only=True) if _usable(m)]
    for mb in mailboxes.list_all(conn):
        inbox, spam = (int(conn.execute(
            "SELECT COUNT(*) FROM warmup_mails WHERE from_mb = ? AND folder = ? AND seen_at >= ?",
            (mb["id"], folder, since)).fetchone()[0]) for folder in ("inbox", "spam"))
        due = worker.next_due.get(mb["id"]) if worker is not None else None
        out[mb["id"]] = {
            "day": mailboxes.warmup_day(mb, now.date()),
            "outreach_from": mailboxes.outreach_start(mb).isoformat(),
            "outreach_today": mailboxes.sent_today(conn, mb["id"], now),
            "outreach_cap": mailboxes.outreach_cap(mb, now.date()),
            "warmup_today": mailboxes.warmup_sent_today(conn, mb["id"], now),
            "warmup_cap": mailboxes.warmup_cap(mb, now.date()),
            "spam_rate_7d": spam / (inbox + spam) if inbox + spam >= 5 else None,
            "imap_status": mb["imap_status"],
            "imap_enabled": bool(mb.get("imap_enabled")),
            "warmup_possible": bool(_receivers(usable, mb, manual)) or listed,
            "next_warmup": config.iso(due) if due else "",
        }
    return out


# ------------------------------------------------------------------------------------------------ sending one warm-up mail
def _may_send(cfg: dict[str, Any], now: datetime) -> bool:
    return bool(cfg.get("sending_enabled")) and config.in_window(cfg, now)


def _send_warmup(conn: sqlite3.Connection, cfg: dict[str, Any], sender_mb: dict[str, Any], to_mb: dict[str, Any],
                 subject: str, body: str, now: datetime, in_reply_to: str = "") -> bool:
    """Record then send one warm-up mail. ``to_mb`` is a mailbox row or a warm-up list contact
    ({"contact_id", "email", "name"}). True when it was handed over (or may have been)."""
    contact_id = to_mb.get("contact_id")
    if contact_id is None:
        assert to_mb["id"] != sender_mb["id"]
        assert to_mb["id"] in {m["id"] for m in mailboxes.list_all(conn)}, "warm-up mails only go to our own mailboxes"
        to_email, to_id = str(to_mb["from_email"]), int(to_mb["id"])
    else:
        to_email, to_id = str(to_mb["email"]), 0
    # the last-moment check: never a lead, never Do-Not-Contact, only our own mailboxes or the enabled warm-up list
    if not warmup_list.is_safe_recipient(conn, to_email):
        store.log(conn, "warn", f"Warm-up mail from {sender_mb['from_email']} to {to_email} was NOT sent: that address "
                                "is not on your warm-up list or mailboxes any more, or it belongs to a lead / "
                                "Do-Not-Contact")
        conn.commit()
        return False
    mid = make_msgid(domain=sender_mb["from_email"].split("@")[-1])
    cur = conn.execute("INSERT INTO warmup_mails (from_mb, to_mb, message_id, subject, in_reply_to, sent_at, "
                       "to_contact, to_email) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (sender_mb["id"], to_id, mid, subject, in_reply_to, config.iso(now), contact_id, to_email))
    row_id = cur.lastrowid
    conn.commit()
    try:
        mailer.send_mail(mailboxes.smtp_settings(sender_mb), _sender_cfg(cfg), to_email, subject, body,
                         in_reply_to=in_reply_to, message_id=mid)
    except mailer.MailNotSent as exc:
        conn.execute("DELETE FROM warmup_mails WHERE id = ?", (row_id,))
        if contact_id is not None and isinstance(exc.__cause__, smtplib.SMTPRecipientsRefused):
            conn.execute("UPDATE warmup_contacts SET enabled = 0, note = ? WHERE id = ?",
                         ("switched off: the mail server refused this address", int(contact_id)))
        if isinstance(exc, mailer.MailAuthError):
            mailboxes.set_state(conn, sender_mb["id"], paused_reason="login refused - fix the password, then resume")
        store.log(conn, "warn", f"Warm-up mail from {sender_mb['from_email']} not sent: {exc}")
        conn.commit()
        return False
    except mailer.MailUncertain as exc:
        store.log(conn, "warn", f"Warm-up mail from {sender_mb['from_email']} may or may not have left: {exc}")
        conn.commit()
        return True
    except Exception as exc:  # noqa: BLE001 - e.g. a bad character in a name: nothing left, so forget the row
        conn.execute("DELETE FROM warmup_mails WHERE id = ?", (row_id,))
        store.log(conn, "warn", f"Warm-up mail from {sender_mb['from_email']} not sent: {type(exc).__name__}: {exc}")
        conn.commit()
        return False
    return True


def warmup_today(conn: sqlite3.Connection, now: datetime, limit: int = 50) -> list[dict[str, str]]:
    """Today's warm-up mails, newest first: what the user should look for in the inboxes."""
    rows = conn.execute(
        "SELECT w.sent_at, w.subject, w.to_email, f.from_email AS frm, t.from_email AS to_box FROM warmup_mails w "
        "LEFT JOIN mailboxes f ON f.id = w.from_mb LEFT JOIN mailboxes t ON t.id = w.to_mb "
        "WHERE w.sent_at >= ? ORDER BY w.sent_at DESC, w.id DESC LIMIT ?",
        (mailboxes._midnight(now), max(1, int(limit)))).fetchall()
    return [{"time": str(r["sent_at"])[11:16], "from": r["frm"] or "", "to": r["to_email"] or r["to_box"] or "",
             "subject": r["subject"]} for r in rows]


def _room(conn: sqlite3.Connection, mb: dict[str, Any], now: datetime) -> int:
    return mailboxes.warmup_cap(mb, now.date()) - mailboxes.warmup_sent_today(conn, mb["id"], now)


# ------------------------------------------------------------------------------------------------ IMAP helpers
def _quote(name: str) -> str:
    if re.search(r'[\s"()]', name):
        return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return name


def _list_folders(imap: Any) -> list[tuple[str, str]]:
    """[(name, flags)] from LIST."""
    _, data = imap.list()
    out: list[tuple[str, str]] = []
    for line in data or []:
        if isinstance(line, tuple):
            line = line[0]
        text = line.decode("utf-8", "replace") if isinstance(line, bytes) else str(line)
        m = re.match(r'\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$', text.strip())
        if m:
            out.append((m["name"].strip().strip('"'), m["flags"]))
    return out


def _find_junk(folders: list[tuple[str, str]]) -> str:
    for name, flags in folders:
        if "\\junk" in flags.lower():
            return name
    names = {name for name, _ in folders}
    return next((n for n in JUNK_NAMES if n in names), "")


def _imap_date(dt: datetime) -> str:
    return f"{dt.day:02d}-{_MONTHS[dt.month - 1]}-{dt.year}"


def _select(imap: Any, folder: str) -> str | None:
    """UIDVALIDITY of the folder, or None when it cannot be opened."""
    try:
        typ, _ = imap.select(_quote(folder), False)
    except imaplib.IMAP4.error:
        return None
    if typ != "OK":
        return None
    _, val = imap.response("UIDVALIDITY")
    first = (val or [b""])[0]
    return first.decode() if isinstance(first, bytes) else str(first)


def _ids(data: Any) -> list[int]:
    raw = (data or [b""])[0] or b""
    text = raw.decode() if isinstance(raw, bytes) else str(raw)
    return sorted(int(x) for x in text.split())


def _search_uids(imap: Any, fstate: dict[str, Any], validity: str, now: datetime) -> list[int]:
    if fstate.get("uidvalidity") == validity and "last_uid" in fstate:
        last = int(fstate["last_uid"])
        _, data = imap.uid("SEARCH", None, "UID", f"{last + 1}:*")
        return [u for u in _ids(data) if u > last]  # IMAP returns the last message even when it is not newer
    _, data = imap.uid("SEARCH", None, "SINCE", _imap_date(now - timedelta(days=FIRST_LOOK_DAYS)))
    return _ids(data)


def _fetch_headers(imap: Any, uids: list[int]) -> dict[int, dict[str, str]]:
    out: dict[int, dict[str, str]] = {}
    for i in range(0, len(uids), FETCH_BATCH):
        batch = ",".join(str(u) for u in uids[i:i + FETCH_BATCH])
        _, data = imap.uid("FETCH", batch, _HEADERS)
        for item in data or []:
            if not isinstance(item, tuple):
                continue
            m = re.search(rb"UID (\d+)", item[0])
            if not m:
                continue
            msg = message_from_bytes(item[1])
            out[int(m.group(1))] = {k: str(msg.get(k) or "") for k in ("Message-ID", "In-Reply-To", "From", "Subject")}
    return out


def _ok(result: Any) -> bool:
    return bool(result) and result[0] == "OK"


def _move_to_inbox(imap: Any, uid: int) -> bool:
    """Put one mail back in the inbox. True only when the server confirmed it is there."""
    caps = {str(c).upper() for c in getattr(imap, "capabilities", ())}
    if "MOVE" in caps:
        return _ok(imap.uid("MOVE", str(uid), "INBOX"))
    if not _ok(imap.uid("COPY", str(uid), "INBOX")):
        return False  # keep the original in Spam: never delete before the copy is confirmed
    if "UIDPLUS" in caps and _ok(imap.uid("STORE", str(uid), "+FLAGS", r"(\Deleted)")):
        imap.uid("EXPUNGE", str(uid))  # only our own message, not other mail the user has marked deleted
    return True  # without UIDPLUS the copy stays and the Spam original is left alone (no blanket expunge)


def _refresh_capabilities(imap: Any) -> None:
    """imaplib only reads the server's abilities before login; many servers list MOVE / UIDPLUS only after it."""
    ask = getattr(imap, "capability", None)
    if ask is None:
        return
    try:
        ask()
    except Exception:  # noqa: BLE001 - keep what we already know
        pass


def _load_state(text: str) -> dict[str, Any]:
    try:
        data = json.loads(text or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _thread_depth(conn: sqlite3.Connection, row: dict[str, Any]) -> int:
    """How many replies already sit above (and including) this mail in its thread."""
    depth, cur = 0, row
    while cur is not None and cur["in_reply_to"] and depth < 10:
        depth += 1
        cur = conn.execute("SELECT * FROM warmup_mails WHERE message_id = ?", (cur["in_reply_to"],)).fetchone()
    return depth


# ------------------------------------------------------------------------------------------------ the worker

# ------------------------------------------------------------------------------------------------ plain-language hints
_PROVIDERS = (("zoho", "Zoho"), ("google", "Gmail / Google"), ("hostinger", "Hostinger"), ("outlook", "Microsoft"),
              ("secureserver", "GoDaddy"))


def login_hint(error: str) -> str:
    """What a login error most likely means, in plain words."""
    text = error.lower()
    if "enable imap" in text or "imap access" in text or "imap is disabled" in text:
        return "switch on IMAP for this mailbox in your mail provider's settings"
    if any(k in text for k in ("authenticationfailed", "invalid credentials", "535", "login refused", "login failed", "authentication")):
        return ("the mail server refused the user name or password: check both (with Zoho or Gmail two-step login, "
                "use an app password) and that this mailbox really exists at this provider")
    return "check the server names and ports"


def domain_hint(email: str, smtp_host: str = "") -> str:
    """'' when the domain's mail records look fine, else a plain-language warning (no network = no warning)."""
    domain = email.rsplit("@", 1)[-1].strip().lower()
    if not domain or "." not in domain:
        return ""
    try:
        import dns.resolver
        answers = dns.resolver.resolve(domain, "MX", lifetime=8)
        hosts = [str(a.exchange).rstrip(".").lower() for a in answers]
    except Exception as exc:  # noqa: BLE001
        if type(exc).__name__ in ("NoAnswer", "NXDOMAIN"):
            return (f"the domain {domain} has no email (MX) records yet, so it cannot receive mail: finish adding the "
                    "domain at your mail provider (MX, SPF and DKIM records at your domain registrar) first")
        return ""
    for key, name in _PROVIDERS:
        if any(key in h for h in hosts) and smtp_host and key not in smtp_host.lower():
            return f"the domain {domain} receives its mail at {name}, but this mailbox uses the server {smtp_host}"
    return ""


class MailWorker(threading.Thread):
    def __init__(self, settings: config.Settings) -> None:
        super().__init__(name="mailwork", daemon=True)
        self.settings = settings
        self.commands: "queue.Queue[tuple[str, Any]]" = queue.Queue()
        self.next_due: dict[int, datetime] = {}
        self._last_imap: dict[int, datetime] = {}
        self._imap_fails: dict[int, int] = {}
        self._busy = ""
        self._last_test = ""
        self._stop_event = threading.Event()
        self.rng = random.Random()

    def snapshot(self) -> dict[str, str]:
        return {"busy": self._busy, "last_test": self._last_test}

    def stop(self) -> None:
        self._stop_event.set()
        self.commands.put(("stop", None))

    def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                cmd, arg = self.commands.get(timeout=TICK_S)
            except queue.Empty:
                cmd, arg = "tick", None
            if self._stop_event.is_set():
                break
            self._handle(cmd, arg)

    def _handle(self, cmd: str, arg: Any) -> None:
        try:
            if cmd == "test":
                self._test(int(arg))
            elif cmd == "check_now":
                self._imap_pass(force=True)
            elif cmd == "warmup_now":
                self._warmup_now()
            self._tick()
        except Exception as exc:  # noqa: BLE001 - the thread must keep running
            self._log("error", f"Mailbox warm-up problem: {type(exc).__name__}: {exc}")
        finally:
            self._busy = ""

    def _log(self, level: str, msg: str) -> None:
        log.warning("%s", msg)
        try:
            with store.db() as conn, conn:
                store.log(conn, level, msg)
        except Exception:  # noqa: BLE001
            pass

    # -------------------------------------------------------------------------------------------- one tick
    def _tick(self, now: datetime | None = None) -> None:
        now = now or config.now_ist()
        self._imap_pass(now=now)
        cfg = self.settings.load()
        bounds = config.window_bounds(cfg, now)
        if not _may_send(cfg, now) or bounds is None:
            return
        manual = _manual(cfg)
        with store.db() as conn:
            boxes = [m for m in mailboxes.list_all(conn, enabled_only=True) if _usable(m)]
            contacts = warmup_list.enabled_contacts(conn) if manual else []
            for mb in boxes:
                # automatic mode: only to mailboxes whose inbox check passed (a receiver that cannot be read cannot
                # rescue the mail). Manual mode adds inbox-reading-off mailboxes and the user's warm-up list: the
                # user opens, rescues and answers those mails by hand.
                others = _receivers(boxes, mb, manual)
                room = _room(conn, mb, now)
                if (not others and not contacts) or room <= 0:
                    self.next_due.pop(mb["id"], None)
                    continue
                due = self.next_due.get(mb["id"])
                if due is None:
                    self.next_due[mb["id"]] = self._schedule(now, bounds, room)
                    continue
                if due > now:
                    continue
                self._busy = f"Warm-up mail from {mb['from_email']}"
                if contacts and (not others or self.rng.random() < 0.5):  # list addresses count more: about half
                    pick = self.rng.choice(contacts)
                    to_mb = {"contact_id": pick["id"], "email": pick["email"], "name": pick["name"]}
                    to_name = (pick["name"].split() or [pick["email"].split("@")[0]])[0]
                else:
                    to_mb = self.rng.choice(others)
                    to_name = _first_name(to_mb)
                subject, body = warmup_text.compose(self.rng, _first_name(mb), to_name)
                self.next_due[mb["id"]] = self._schedule(now, bounds, room - 1)  # first: a crash must not repeat it
                _send_warmup(conn, cfg, mb, to_mb, subject, body, now)

    def _warmup_now(self, now: datetime | None = None) -> list[str]:
        """The user's click: one warm-up mail from each usable mailbox right now, whatever the window or switches say.
        Receivers: the enabled warm-up list plus every other usable mailbox. Returns the result lines."""
        now = now or config.now_ist()
        cfg = self.settings.load()
        lines: list[str] = []
        sent = failed = 0
        with store.db() as conn:
            boxes = [m for m in mailboxes.list_all(conn, enabled_only=True) if _usable(m)]
            contacts = warmup_list.enabled_contacts(conn)
            if not boxes:
                lines.append("No mailbox is switched on.")
            for mb in boxes:
                who = str(mb["from_email"])
                try:
                    others = [m for m in boxes if m["id"] != mb["id"]]
                    if _room(conn, mb, now) <= 0:
                        lines.append(f"{who}: today's warm-up limit is used up")
                        continue
                    if not others and not contacts:
                        lines.append(f"{who}: no address to send to - add one to the warm-up list or add a second "
                                     "mailbox")
                        continue
                    self._busy = f"Warm-up mail from {who}"
                    if contacts and (not others or self.rng.random() < 0.5):
                        pick = self.rng.choice(contacts)
                        to_mb = {"contact_id": pick["id"], "email": pick["email"], "name": pick["name"]}
                        to_name = (pick["name"].split() or [pick["email"].split("@")[0]])[0]
                        to_addr = str(pick["email"])
                    else:
                        to_mb = self.rng.choice(others)
                        to_name = _first_name(to_mb)
                        to_addr = str(to_mb["from_email"])
                    subject, body = warmup_text.compose(self.rng, _first_name(mb), to_name)
                    if mb["id"] in self.next_due:  # keep the automatic schedule from firing right behind this mail
                        self.next_due[mb["id"]] = max(self.next_due[mb["id"]], now + timedelta(seconds=MIN_GAP_S))
                    if _send_warmup(conn, cfg, mb, to_mb, subject, body, now):
                        sent += 1
                        lines.append(f"{who} -> {to_addr}: sent")
                    else:
                        failed += 1
                        lines.append(f"{who} -> {to_addr}: NOT sent - see the log")
                except Exception as exc:  # noqa: BLE001 - one mailbox must not stop the others
                    failed += 1
                    lines.append(f"{who}: problem - {type(exc).__name__}")
        self._last_test = "Warm-up now: " + "; ".join(lines)
        self._log("info", f"warm-up now: {sent} sent, {failed} not sent")
        return lines

    def _schedule(self, now: datetime, bounds: tuple[datetime, datetime], left: int) -> datetime:
        seconds_left = max(0.0, (bounds[1] - now).total_seconds())
        gap = max(MIN_GAP_S, seconds_left / (max(left, 0) + 1))
        return now + timedelta(seconds=gap * self.rng.uniform(0.8, 1.2))

    # -------------------------------------------------------------------------------------------- the IMAP pass
    def _imap_pass(self, now: datetime | None = None, force: bool = False) -> None:
        now = now or config.now_ist()
        with store.db() as conn:
            for mb in mailboxes.list_all(conn, enabled_only=True):
                if not mb["imap_enabled"] or not mb["imap_host"] or (mb["paused_reason"] and not force):
                    continue  # a refused login is not retried every 15 minutes (it can lock the real account)
                last = self._last_imap.get(mb["id"])
                if not force and last is not None and (now - last).total_seconds() < IMAP_EVERY_S:
                    continue
                self._last_imap[mb["id"]] = now
                self._busy = f"Checking mail of {mb['from_email']}"
                try:
                    self._check_mailbox(conn, mb, now)
                    self._imap_fails.pop(mb["id"], None)
                    status = f"ok, checked {now.strftime('%H:%M')}"
                except Exception as exc:  # noqa: BLE001
                    reason = str(exc)
                    if mb["smtp_password"]:
                        reason = reason.replace(mb["smtp_password"], "***")
                    reason = reason[:120]
                    self._imap_fails[mb["id"]] = self._imap_fails.get(mb["id"], 0) + 1
                    if self._imap_fails[mb["id"]] >= 3:  # keep away for 6 hours after 3 failures in a row
                        self._last_imap[mb["id"]] = now + timedelta(hours=6)
                    status = f"IMAP problem: {reason} - {login_hint(reason)}"
                    store.log(conn, "warn", f"IMAP check of {mb['from_email']} failed: {reason}")
                conn.execute("UPDATE mailboxes SET imap_status = ? WHERE id = ?", (status, mb["id"]))
                conn.commit()

    def _check_mailbox(self, conn: sqlite3.Connection, mb: dict[str, Any], now: datetime) -> None:
        imap = _connect(mb["imap_host"], int(mb["imap_port"] or 993))
        try:
            imap.login(mb["smtp_user"] or mb["from_email"], mb["smtp_password"])
            _refresh_capabilities(imap)
            junk = _find_junk(_list_folders(imap))
            state = _load_state(mb["imap_state"])
            try:
                for folder, label in (("INBOX", "inbox"), (junk, "spam")):
                    if folder:
                        self._scan_folder(conn, imap, mb, folder, label, state, now)
            finally:
                conn.execute("UPDATE mailboxes SET imap_state = ? WHERE id = ?", (json.dumps(state), mb["id"]))
                conn.commit()
        finally:
            try:
                imap.logout()
            except Exception:  # noqa: BLE001
                pass

    def _scan_folder(self, conn: sqlite3.Connection, imap: Any, mb: dict[str, Any], folder: str, label: str,
                     state: dict[str, Any], now: datetime) -> None:
        validity = _select(imap, folder)
        if validity is None:
            return
        fstate = state.get(folder) or {}
        same = fstate.get("uidvalidity") == validity
        prior = int(fstate.get("last_uid", 0)) if same else 0
        uids = _search_uids(imap, fstate, validity, now)
        if not uids:
            if not (same and "last_uid" in fstate):  # first look found nothing: remember where the folder ends now
                _, data = imap.uid("SEARCH", None, "ALL")
                state[folder] = {"uidvalidity": validity, "last_uid": max(_ids(data) + [0])}
            return
        known = {norm_id(r["message_id"]): dict(r) for r in conn.execute(
            "SELECT * FROM warmup_mails WHERE to_mb = ? AND seen_at IS NULL", (mb["id"],))}
        headers_by_uid = _fetch_headers(imap, uids)
        progress = prior
        for uid in sorted(headers_by_uid):
            self._handle_uid(conn, imap, mb, label, uid, headers_by_uid[uid], known, now)
            # the resume point moves only after a mail is dealt with, so a crash never skips unhandled mail
            progress = max(progress, uid)
            state[folder] = {"uidvalidity": validity, "last_uid": progress}
        state[folder] = {"uidvalidity": validity, "last_uid": max(uids + [prior])}

    def _handle_uid(self, conn: sqlite3.Connection, imap: Any, mb: dict[str, Any], label: str, uid: int,
                    headers: dict[str, str], known: dict[str, dict[str, Any]], now: datetime) -> None:
        row = known.get(norm_id(headers["Message-ID"]))
        # Part 2 hook: mail that is NOT a warm-up mail (row is None) is where replies and bounces from real
        # leads will be read later. Until then it is never touched: no flags, no moves.
        if row is None:
            return
        imap.uid("STORE", str(uid), "+FLAGS", r"(\Seen)")
        if self.rng.random() < FLAG_CHANCE:
            imap.uid("STORE", str(uid), "+FLAGS", r"(\Flagged)")
        rescued = 1 if label == "spam" and _move_to_inbox(imap, uid) else 0
        conn.execute("UPDATE warmup_mails SET seen_at = ?, folder = ?, rescued = ? WHERE id = ?",
                     (config.iso(now), label, rescued, row["id"]))
        conn.commit()
        if self.rng.random() < REPLY_CHANCE:
            self._maybe_reply(conn, mb, row, now)

    def _maybe_reply(self, conn: sqlite3.Connection, mb: dict[str, Any], row: dict[str, Any], now: datetime) -> None:
        cfg = self.settings.load()
        if not _may_send(cfg, now) or not _usable(mb) or _room(conn, mb, now) <= 0:
            return
        if _thread_depth(conn, row) >= MAX_REPLIES_PER_THREAD:
            return
        target = mailboxes.get(conn, int(row["from_mb"]))
        if target is None or not _usable(target) or target["id"] == mb["id"]:
            return
        subject = row["subject"] if row["subject"].lower().startswith("re:") else f"Re: {row['subject']}"
        body = warmup_text.reply_text(self.rng, _first_name(mb), _first_name(target))
        if _send_warmup(conn, cfg, mb, target, subject, body, now, in_reply_to=row["message_id"]):
            conn.execute("UPDATE warmup_mails SET replied_at = ? WHERE id = ?", (config.iso(now), row["id"]))
            conn.commit()

    # -------------------------------------------------------------------------------------------- the test button
    def _test(self, mb_id: int) -> None:
        cfg = self.settings.load()
        with store.db() as conn:
            mb = mailboxes.get(conn, mb_id)
        if mb is None:
            self._last_test = "That mailbox no longer exists."
            return
        self._busy = f"Testing {mb['from_email']}"
        to = str(cfg.get("test_email") or "").strip()
        if not to:
            self._last_test = "Type your own email address under My own email address in Settings first."
            return
        try:
            mailer.send_mail(mailboxes.smtp_settings(mb), _sender_cfg(cfg), to, "Reachout test email",
                             "This is a test email from Reachout. If you can read it, sending works.")
            sent = f"test email sent to {to}"
        except (mailer.MailNotSent, mailer.MailUncertain) as exc:
            sent = f"test email NOT sent ({str(exc)[:100]}) - {login_hint(str(exc))}"
        warning = domain_hint(mb["from_email"], mb["smtp_host"])
        user = str(mb["smtp_user"] or "").strip()
        if user and user.lower() != str(mb["from_email"]).strip().lower():
            mismatch = (f"the user name is {user} but the From address is {mb['from_email']} - with Zoho and Gmail "
                        "they are normally the same: click Edit and fix the user name")
            warning = f"{mismatch}; {warning}" if warning else mismatch
        self._last_test = (f"{mb['from_email']}: {sent}; {self._imap_login_check(mb)}."
                           + (f" Warning: {warning}." if warning else ""))

    @staticmethod
    def _imap_login_check(mb: dict[str, Any]) -> str:
        if not mb.get("imap_enabled"):
            return "inbox reading is off for this mailbox (not needed for sending)"
        if not mb["imap_host"]:
            return "reading mail: no IMAP server set"
        try:
            imap = _connect(mb["imap_host"], int(mb["imap_port"] or 993))
            try:
                imap.login(mb["smtp_user"] or mb["from_email"], mb["smtp_password"])
                imap.list()
            finally:
                try:
                    imap.logout()
                except Exception:  # noqa: BLE001
                    pass
            return "reading mail (IMAP) works"
        except Exception as exc:  # noqa: BLE001
            reason = str(exc).replace(mb["smtp_password"], "***") if mb["smtp_password"] else str(exc)
            return f"reading mail (IMAP) failed ({reason[:100]}) - {login_hint(reason)}"
