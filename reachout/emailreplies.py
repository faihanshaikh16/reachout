"""Email replies: read the ONE Gmail that outreach mails name in ``Reply-To`` (free Zoho mailboxes have no IMAP) and
turn answers into the same Replied / Said stop states the WhatsApp reader makes (``replies.apply(channel="email")``).

Strictly read-only (invariant 16): folders are opened with SELECT readonly (EXAMINE), mails are fetched with
BODY.PEEK only, nothing is ever stored, copied, moved, flagged, deleted or appended. A lead's outcome that the user set
is never overridden (``replies.apply`` refuses it). The app password never reaches a message, log line or result.

Which mails are remembered (``email_reply_seen``): every mail that was matched to a lead, plus our own mails, automatic
mails and bounces (all decided, so they are never looked at again). Mails that match no lead are NOT recorded: they are
the bulk of an inbox, the 14-day / 300-mail window keeps their re-reading cheap, and a mail can then still be matched
if the lead's sent-email record only appears later.
"""

import email
import imaplib
import logging
import re
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from email import policy
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any

from reachout import config, jobalerts, mailer, replies, store

log = logging.getLogger("reachout.emailreplies")

FOLDERS = ("INBOX", "[Gmail]/Spam")
MAX_MESSAGES = 300
MAX_DAYS = 14
SNIPPET = 300
HEADER_FIELDS = "MESSAGE-ID IN-REPLY-TO REFERENCES FROM DATE AUTO-SUBMITTED PRECEDENCE CONTENT-TYPE SUBJECT AUTHENTICATION-RESULTS"
EVERY_SECONDS = 30 * 60

_SCHEMA = """
CREATE TABLE IF NOT EXISTS email_reply_seen (
    message_id TEXT PRIMARY KEY,
    seen_at TEXT,
    lead_id INTEGER,
    result TEXT
)
"""

Imap = Any
_ON_WROTE = re.compile(r"^\s*on\b.{0,200}$", re.I)
_WROTE_END = re.compile(r"\bwrote:?\s*$", re.I)
_ORIGINAL = re.compile(r"^\s*-{2,}\s*(original message|forwarded message)\b|^\s*_{8,}\s*$", re.I)
_HEADER_LINE = re.compile(r"^\s*(sent|date|to|subject|cc)\s*:", re.I)


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(_SCHEMA)
    conn.commit()


def reply_address(settings: dict[str, Any]) -> str:
    """The Gmail address replies come to ('' = reading is off). ``mailer.reply_address`` is the one definition; the
    fallback only keeps this module working if that function is missing."""
    fn = getattr(mailer, "reply_address", None)
    if callable(fn):
        return str(fn(settings) or "")
    if not ((settings or {}).get("email_replies") or {}).get("on"):
        return ""
    cfg = jobalerts.alert_settings(settings)
    return str(cfg["imap_user"]) if cfg["imap_user"] and cfg["app_password"] else ""


@contextmanager
def _open(source: Any) -> Iterator[sqlite3.Connection]:
    """A connection object is used as is; a factory (``store.db``) gives a short-lived one."""
    if hasattr(source, "execute"):
        yield source
    else:
        with source() as conn:
            yield conn


# ----------------------------------------------------------------- reading the text

def cut_reply(text: str) -> str:
    """Only what the person wrote: no quoted lines, no 'On ... wrote:' tail, no forwarded/original block, no signature."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    keep: list[str] = []
    for i, line in enumerate(lines):
        if _ORIGINAL.match(line) or line.rstrip() in ("--", "-- "):
            break
        if _ON_WROTE.match(line) and (_WROTE_END.search(line) or (i + 1 < len(lines) and _WROTE_END.search(lines[i + 1])
                                                                 and len(line) < 200)):
            break
        if re.match(r"^\s*from\s*:\s*\S", line, re.I) and any(_HEADER_LINE.match(x) for x in lines[i + 1:i + 5]):
            break
        if line.lstrip().startswith(">"):
            continue
        keep.append(line)
    return " ".join(" ".join(keep).split())[:SNIPPET]


def _reply_text(msg: Any) -> str:
    html, text = jobalerts._bodies(msg)
    body = text.strip() or jobalerts._plain(html, text)
    cut = cut_reply(body or "")
    return cut or " ".join(str(msg.get("Subject") or "").split())[:SNIPPET]


# ----------------------------------------------------------------- matching

def _ids(value: Any) -> list[str]:
    return [jobalerts._norm_id(x) for x in re.findall(r"<[^>]+>", str(value or "")) if x.strip()]


def _day(value: Any) -> date | None:
    try:
        return parsedate_to_datetime(str(value)).date()
    except (TypeError, ValueError, IndexError):
        return None


def _load_sent(conn: sqlite3.Connection) -> tuple[dict[str, int], dict[str, list[tuple[str, int, str]]]]:
    """({normalised provider_ref: lead_id}, {lead email: [(sent_at, lead_id, day)] newest first}) of sent outreach mails."""
    by_ref: dict[str, int] = {}
    by_addr: dict[str, list[tuple[str, int, str]]] = {}
    rows = conn.execute(
        "SELECT m.lead_id, m.provider_ref, COALESCE(m.sent_at, m.created_at) AS at, l.email FROM messages m "
        "JOIN leads l ON l.id = m.lead_id WHERE m.channel = 'email' AND m.status = 'sent' "
        "AND m.kind IN ('first', 'follow_up') ORDER BY m.id").fetchall()
    for r in rows:
        ref = jobalerts._norm_id(r["provider_ref"])
        if ref:
            by_ref[ref] = int(r["lead_id"])
        addr = parseaddr(str(r["email"] or ""))[1].lower()
        if addr:
            by_addr.setdefault(addr, []).append((str(r["at"] or ""), int(r["lead_id"]), str(r["at"] or "")[:10]))
    for items in by_addr.values():
        items.sort(reverse=True)
    return by_ref, by_addr


def _own_addresses(conn: sqlite3.Connection, gmail: str) -> set[str]:
    own = {str(r["from_email"] or "").strip().lower() for r in conn.execute("SELECT from_email FROM mailboxes")}
    own.add(gmail.strip().lower())
    return {a for a in own if a}


def _is_bounce(msg: Any, sender: str) -> bool:
    local = sender.split("@", 1)[0]
    if local in ("mailer-daemon", "postmaster") or "mailer-daemon" in sender:
        return True
    return str(msg.get_content_type() or "").lower() == "multipart/report"


def _auto_reason(msg: Any) -> str:
    auto = str(msg.get("Auto-Submitted") or "").strip().lower()
    if auto and auto != "no":
        return "automatic reply (mail header)"
    if str(msg.get("Precedence") or "").strip().lower() in ("bulk", "junk", "list"):
        return "automatic reply (bulk mail)"
    return ""


def _match(msg: Any, by_ref: dict[str, int], by_addr: dict[str, list[tuple[str, int, str]]], sender: str) -> int | None:
    for ref in _ids(msg.get("In-Reply-To")) + _ids(msg.get("References")):
        if ref in by_ref:
            return by_ref[ref]
    items = by_addr.get(sender) or []
    if not items:
        return None
    mail_day = _day(msg.get("Date"))
    for _, lead_id, sent_day in items:  # newest sent email first
        try:
            too_old = mail_day is not None and mail_day < date.fromisoformat(sent_day) - timedelta(days=1)
        except ValueError:
            too_old = False
        if not too_old:
            return lead_id
    return None


# a method result only at the start of a ";" part: "smtp.mailfrom=dmarc=pass@evil.example" (a sender-chosen address
# inside Google's own header) must not count as a result
_AUTH_METHOD = re.compile(r"(?:^|;)\s*(dmarc|spf|dkim)\s*=\s*([a-z]+)", re.I)
_TRUSTED_AUTHSERV = ("mx.google.com", "google.com")


def _header_matched(msg: Any, by_ref: dict[str, int]) -> bool:
    """True when In-Reply-To / References name one of our sent mails (a forger cannot know those ids)."""
    return any(ref in by_ref for ref in _ids(msg.get("In-Reply-To")) + _ids(msg.get("References")))


def _auth_failed(msg: Any) -> bool:
    """True when Gmail's own Authentication-Results says the sender is forged: dmarc=fail, or spf fail/softfail with
    no dkim=pass. Only headers whose authserv-id is mx.google.com / google.com are trusted (others can be faked)."""
    # Any trusted-looking fail counts (a header the sender added can only make its own mail stricter, never undo
    # Google's fail); within one header every result is read, not just the first (no masking by an earlier "pass").
    try:
        for value in msg.get_all("Authentication-Results") or []:
            text = " ".join(str(value).split())
            serv = text.split(";", 1)[0].strip().lower().split(" ", 1)[0]
            if serv not in _TRUSTED_AUTHSERV and not serv.endswith(".google.com"):
                continue
            found = [(m.group(1).lower(), m.group(2).lower()) for m in _AUTH_METHOD.finditer(text)]
            if ("dmarc", "fail") in found:
                return True
            if any(r == ("spf", "fail") or r == ("spf", "softfail") for r in found) and ("dkim", "pass") not in found:
                return True
        return False
    except Exception:  # noqa: BLE001 - an unreadable header: treat the sender as unproven (suggest only)
        return True


# ----------------------------------------------------------------- IMAP helpers

def _search_since(conn: sqlite3.Connection, now: datetime) -> date | None:
    row = conn.execute("SELECT MIN(COALESCE(sent_at, created_at)) AS at FROM messages WHERE channel = 'email' "
                       "AND status = 'sent' AND kind IN ('first', 'follow_up')").fetchone()
    if not row or not row["at"]:
        return None
    try:
        first = date.fromisoformat(str(row["at"])[:10])
    except ValueError:
        return None
    return max(first, now.date() - timedelta(days=MAX_DAYS))


def _fetch_headers(imap: Imap, uids: list[int]) -> dict[int, bytes]:
    out: dict[int, bytes] = {}
    for i in range(0, len(uids), jobalerts.HEADER_BATCH):
        batch = ",".join(str(u) for u in uids[i:i + jobalerts.HEADER_BATCH])
        _, data = imap.uid("FETCH", batch, f"(BODY.PEEK[HEADER.FIELDS ({HEADER_FIELDS})])")
        for item in data or []:
            if not isinstance(item, tuple):
                continue
            m = re.search(rb"UID (\d+)", item[0])
            if m:
                out[int(m.group(1))] = item[1]
    return out


def _open_folder(imap: Imap, folder: str) -> bool:
    try:
        typ, _ = imap.select(jobalerts._quote(folder), readonly=True)
    except imaplib.IMAP4.error:
        return False
    return typ == "OK"


# ----------------------------------------------------------------- the reader

def read_replies(source: Any, settings: dict[str, Any], *, now: datetime | None = None,
                 imap_factory: Callable[[str, int], Imap] | None = None) -> dict[str, Any]:
    """Read new mails (read-only), match them to leads and record replies. ``source`` is a connection or a factory
    like ``store.db``. Never raises for mail or network problems: ``ok`` False plus a friendly, scrubbed ``error``."""
    now = now or config.now_ist()
    cfg = jobalerts.alert_settings(settings)
    secret = str(cfg["app_password"] or "")
    res: dict[str, Any] = {"ok": True, "off": False, "mails": 0, "known": 0, "matched": 0, "new": 0, "stops": 0,
                           "automatic": 0, "unchanged": 0, "own": 0, "bounces": 0, "ignored": 0, "errors": [],
                           "text": ""}
    gmail = reply_address(settings)
    if not gmail:
        res.update(off=True, text="Email replies are off (turn them on and fill in the Gmail login in Settings).")
        return res
    try:
        return _read(source, settings, cfg, secret, gmail, now, imap_factory, res)
    except Exception as exc:  # noqa: BLE001 - never raise to the caller
        log.warning("email reply reading failed: %s", jobalerts._scrub(str(exc), secret))
        msg = jobalerts._scrub(f"{type(exc).__name__}: {exc}", secret)[:200]
        return {**res, "ok": False, "error": msg, "text": f"Could not read email replies: {msg}"}


def _read(source: Any, settings: dict[str, Any], cfg: dict[str, Any], secret: str, gmail: str, now: datetime,
          imap_factory: Callable[[str, int], Imap] | None, res: dict[str, Any]) -> dict[str, Any]:
    with _open(source) as conn:
        ensure_schema(conn)
        since = _search_since(conn, now)
        if since is None:
            res["text"] = "No outreach email has been sent yet, so there is nothing to match replies to."
            return res
        by_ref, by_addr = _load_sent(conn)
        own = _own_addresses(conn, gmail)
        seen = {r[0] for r in conn.execute("SELECT message_id FROM email_reply_seen")}
    if not by_ref and not by_addr:
        res["text"] = "No sent outreach email to match replies to."
        return res

    def fail(error: str) -> dict[str, Any]:
        res.update(ok=False, error=error, text=error)
        return res

    imap = None
    try:
        try:
            imap = (imap_factory or jobalerts._connect)(str(cfg["imap_host"]), int(cfg["imap_port"]))
            imap.login(cfg["imap_user"], secret)
        except imaplib.IMAP4.error as exc:
            return fail(jobalerts._login_message(jobalerts._scrub(str(exc), secret)))
        except (OSError, ValueError) as exc:
            return fail(f"Could not reach {cfg['imap_host']}: {jobalerts._scrub(str(exc), secret)}. "
                        "Check the internet connection and the server name.")
        for n, folder in enumerate(FOLDERS):
            if not _open_folder(imap, folder):
                if n == 0:
                    return fail(f"Could not open the folder {folder} (read-only).")
                continue  # no Spam folder: skip quietly
            try:
                _, data = imap.uid("SEARCH", None, "SINCE", jobalerts._imap_date(datetime(since.year, since.month, since.day)))
            except imaplib.IMAP4.error as exc:
                res["errors"].append(jobalerts._scrub(str(exc), secret)[:160])
                continue
            uids = sorted(jobalerts._uid_list(data), reverse=True)[:MAX_MESSAGES]
            heads = _fetch_headers(imap, uids)
            for uid in uids:
                if uid not in heads:
                    continue
                try:
                    _one(imap, source, settings, folder, uid, heads[uid], by_ref, by_addr, own, seen, now, res)
                except Exception as exc:  # noqa: BLE001 - one bad mail must not stop the rest
                    res["errors"].append(f"One mail could not be read: {jobalerts._scrub(str(exc), secret)[:160]}")
                    log.warning("email reply mail failed: %s", jobalerts._scrub(str(exc), secret))
    finally:
        if imap is not None:
            try:
                imap.logout()
            except Exception:  # noqa: BLE001
                pass
    plural = config.plural
    parts = [f"Read {plural(res['mails'], 'new mail')}", f"{plural(res['matched'], 'reply', 'replies')} from leads",
             f"{res['new']} new", f"{plural(res['stops'], 'stop request')}", f"{res['automatic']} automatic",
             f"{res['unchanged']} unchanged"]
    if res["errors"]:
        parts.append(f"{plural(len(res['errors']), 'problem')}")
    res["text"] = ", ".join(parts) + "."
    return res


def _record(source: Any, mid: str, lead_id: int | None, result: str, now: datetime) -> None:
    with _open(source) as conn:
        conn.execute("INSERT OR IGNORE INTO email_reply_seen(message_id, seen_at, lead_id, result) VALUES (?,?,?,?)",
                     (mid, config.iso(now), lead_id, result))
        conn.commit()


def _one(imap: Imap, source: Any, settings: dict[str, Any], folder: str, uid: int, head: bytes,
         by_ref: dict[str, int], by_addr: dict[str, list[tuple[str, int, str]]], own: set[str], seen: set[str],
         now: datetime, res: dict[str, Any]) -> None:
    hmsg = email.message_from_bytes(head, policy=policy.default)
    mid = jobalerts._norm_id(hmsg.get("Message-ID", "")) or f"nomid-{folder}-{uid}"
    if mid in seen:
        res["known"] += 1
        return
    res["mails"] += 1
    sender = parseaddr(str(hmsg.get("From") or ""))[1].lower()
    if sender in own:
        _record(source, mid, None, "own", now)
        seen.add(mid)
        res["own"] += 1
        return
    if _is_bounce(hmsg, sender):
        _record(source, mid, None, "bounce", now)
        seen.add(mid)
        res["bounces"] += 1
        return
    lead_id = _match(hmsg, by_ref, by_addr, sender)
    if lead_id is None:
        res["ignored"] += 1  # not recorded (see the module note)
        return
    _, data = imap.uid("FETCH", str(uid), "(BODY.PEEK[])")
    raw = next((it[1] for it in data or [] if isinstance(it, tuple)), b"")
    msg = email.message_from_bytes(raw, policy=policy.default)
    force = _auto_reason(msg) or _auto_reason(hmsg)
    text = _reply_text(msg)
    # matched only by the From address and from Spam / failing sender checks: could be forged, so a "stop" is only a
    # suggestion (replies.apply allow_stop=False), never an opt-out + Do-Not-Contact
    unproven = not _header_matched(hmsg, by_ref) and (folder == "[Gmail]/Spam" or _auth_failed(hmsg))
    with _open(source) as conn, conn:
        lead = store.get_lead(conn, lead_id)
        result = "kept" if lead is None else replies.apply(conn, lead, text, now, channel="email", force_auto=force,
                                                       allow_stop=not unproven)
        conn.execute("INSERT OR IGNORE INTO email_reply_seen(message_id, seen_at, lead_id, result) VALUES (?,?,?,?)",
                     (mid, config.iso(now), lead_id, result))
    seen.add(mid)
    res["matched"] += 1
    if result in ("new", "updated"):
        res["new"] += 1
    elif result == "stop":
        res["stops"] += 1
    elif result == "auto":
        res["automatic"] += 1
    else:
        res["unchanged"] += 1


def test_login(settings: dict[str, Any], *, imap_factory: Callable[[str, int], Imap] | None = None) -> dict[str, Any]:
    """Log in and EXAMINE INBOX only. ``{ok, message}`` with a friendly message; the password is never shown."""
    cfg = jobalerts.alert_settings(settings)
    secret = str(cfg["app_password"] or "")
    if not cfg["imap_user"] or not secret:
        return {"ok": False, "message": "Fill in the Gmail address and its app password first."}
    imap = None
    try:
        try:
            imap = (imap_factory or jobalerts._connect)(str(cfg["imap_host"]), int(cfg["imap_port"]))
            imap.login(cfg["imap_user"], secret)
            typ, _ = imap.select("INBOX", readonly=True)
        except imaplib.IMAP4.error as exc:
            return {"ok": False, "message": jobalerts._login_message(jobalerts._scrub(str(exc), secret))}
        except (OSError, ValueError) as exc:
            return {"ok": False, "message": f"Could not reach {cfg['imap_host']}: {jobalerts._scrub(str(exc), secret)}. "
                                            "Check the internet connection and the server name."}
        if typ != "OK":
            return {"ok": False, "message": "Logged in, but the Inbox could not be opened (read-only)."}
        return {"ok": True, "message": f"Connected to {cfg['imap_user']} (read-only). Replies will be read from there."}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "message": jobalerts._scrub(f"{type(exc).__name__}: {exc}", secret)[:200]}
    finally:
        if imap is not None:
            try:
                imap.logout()
            except Exception:  # noqa: BLE001
                pass


# ----------------------------------------------------------------- the background reader

class Reader:
    """Runs ``read_replies`` every 30 minutes (any time of day: it only reads) and on request; one run at a time.
    After each run the AI sorts new email replies (``replies.classify_pending``)."""

    def __init__(self, settings: Any, conn_factory: Callable[[], Any] = store.db, first_delay: float = 90.0,
                 every: float = EVERY_SECONDS) -> None:
        self.settings = settings
        self.conn_factory = conn_factory
        self.first_delay = first_delay
        self.every = every
        self.lock = threading.Lock()
        self.last_at = ""
        self.last_summary = ""
        self.last_ok = True
        self.thread: threading.Thread | None = None
        self._stop = threading.Event()

    def run_once(self, *, ai: bool = True) -> dict[str, Any]:
        """One run now; ``{ok: False, error}`` when another run is already going. Never raises."""
        if not self.lock.acquire(blocking=False):
            return {"ok": False, "error": "A reply check is already running - try again in a minute."}
        try:
            cfg = self.settings.load()
            res = read_replies(self.conn_factory, cfg)
            if ai and not res.get("off") and res.get("ok"):
                try:
                    replies.classify_pending(self.conn_factory, cfg)
                except Exception:  # noqa: BLE001 - the suggestion is a bonus
                    log.warning("email reply AI sorting failed", exc_info=True)
            self.last_at = config.iso()
            self.last_summary = str(res.get("text") or res.get("error") or "")
            self.last_ok = bool(res.get("ok"))
            return res
        except Exception as exc:  # noqa: BLE001
            self.last_summary = f"Could not read email replies: {type(exc).__name__}"
            return {"ok": False, "error": self.last_summary}
        finally:
            self.lock.release()

    def _loop(self) -> None:
        if self._stop.wait(self.first_delay):
            return
        while not self._stop.is_set():
            try:
                if reply_address(self.settings.load()):
                    self.run_once()
            except Exception:  # noqa: BLE001
                log.warning("email reply timer failed", exc_info=True)
            if self._stop.wait(self.every):
                return

    def start(self) -> None:
        self.thread = threading.Thread(target=self._loop, name="reachout-email-replies", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self._stop.set()

    def status(self) -> dict[str, Any]:
        return {"last_at": self.last_at, "last_summary": self.last_summary}


