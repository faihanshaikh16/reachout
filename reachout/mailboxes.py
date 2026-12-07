"""Sending mailboxes (1 to 15 outreach mailboxes plus up to 5 warm-up partners): saving, the warm-up ramp that
decides how many outreach emails each one may send per day, and picking which one sends next."""

import re
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

from reachout import store
from reachout.config import MASK, iso, now_ist

MAX_OUTREACH = 15
MAX_PARTNERS = 5
ROLES = ("outreach", "warmup_partner")
WARMUP_DAYS = 14  # no outreach during the first two weeks: only warm-up mails

PRESETS: dict[str, dict[str, Any]] = {
    "zoho_in": {"label": "Zoho Mail (India)", "smtp_host": "smtp.zoho.in", "smtp_port": 465, "smtp_security": "ssl",
                "imap_host": "imap.zoho.in", "imap_port": 993, "imap_enabled": 0},
    "gmail": {"label": "Gmail / Google Workspace", "smtp_host": "smtp.gmail.com", "smtp_port": 465,
              "smtp_security": "ssl", "imap_host": "imap.gmail.com", "imap_port": 993, "imap_enabled": 1},
    "hostinger": {"label": "Hostinger", "smtp_host": "smtp.hostinger.com", "smtp_port": 465, "smtp_security": "ssl",
                  "imap_host": "imap.hostinger.com", "imap_port": 993, "imap_enabled": 0},
    "custom": {"label": "Other (type the details)", "imap_enabled": 0},
}

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TEXT = ("label", "role", "from_name", "from_email", "smtp_host", "smtp_security", "smtp_user", "imap_host",
         "warmup_start")
_INTS = ("smtp_port", "imap_port", "daily_max", "warmup_daily_max")


class MailboxError(Exception):
    """A problem the user can fix; the message is shown as is."""


# ------------------------------------------------------------------------------------------------ reading
def list_all(conn: sqlite3.Connection, *, role: str | None = None, enabled_only: bool = False) -> list[dict[str, Any]]:
    sql, args = "SELECT * FROM mailboxes WHERE 1 = 1", []
    if role:
        sql += " AND role = ?"
        args.append(role)
    if enabled_only:
        sql += " AND enabled = 1"
    return [dict(r) for r in conn.execute(sql + " ORDER BY id", args)]


def get(conn: sqlite3.Connection, mb_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM mailboxes WHERE id = ?", (mb_id,)).fetchone()
    return dict(row) if row else None


def public(mb: dict[str, Any]) -> dict[str, Any]:
    """A copy that is safe to show in the browser (the password is masked)."""
    out = dict(mb)
    password = str(out.get("smtp_password") or "")
    out["imap_enabled"] = 1 if out.get("imap_enabled") else 0
    out["smtp_password"] = f"set {MASK}{password[-4:]}" if password else ""
    return out


# ------------------------------------------------------------------------------------------------ saving
def _derive_imap(smtp_host: str) -> str:
    host = smtp_host.strip()
    return "imap." + host[5:] if host.lower().startswith("smtp.") else host


def _check_limit(conn: sqlite3.Connection, role: str, skip_id: int | None) -> None:
    limit, noun = (MAX_OUTREACH, "sending mailboxes") if role == "outreach" else (MAX_PARTNERS, "warm-up partners")
    count = int(conn.execute("SELECT COUNT(*) FROM mailboxes WHERE role = ? AND enabled = 1 AND id != ?",
                             (role, skip_id or 0)).fetchone()[0])
    if count >= limit:
        raise MailboxError(f"You can use at most {limit} {noun}. Turn one off or delete it first.")


def save(conn: sqlite3.Connection, data: dict[str, Any]) -> int:
    """Insert (no ``id``) or update a mailbox and return its id. A masked or empty password keeps the stored one."""
    mb_id = int(data["id"]) if data.get("id") else None
    old = get(conn, mb_id) if mb_id else None
    if mb_id and old is None:
        raise MailboxError("That mailbox no longer exists.")
    row: dict[str, Any] = dict(old) if old else {
        "label": "", "role": "outreach", "from_name": "", "from_email": "", "smtp_host": "", "smtp_port": 465,
        "smtp_security": "ssl", "smtp_user": "", "smtp_password": "", "imap_host": "", "imap_port": 993,
        "enabled": 1, "daily_max": 30, "warmup_daily_max": 15, "warmup_start": "", "paused_reason": "",
        "imap_state": "{}", "imap_status": "", "imap_enabled": 0, "created_at": iso()}
    for key in _TEXT:
        if key in data and data[key] is not None:
            row[key] = str(data[key]).strip()
    for key in _INTS:
        if data.get(key) not in (None, ""):
            try:
                row[key] = int(data[key])
            except (TypeError, ValueError):
                raise MailboxError(f"'{key}' must be a number.") from None
    if data.get("enabled") is not None:
        row["enabled"] = 1 if data["enabled"] else 0
    if data.get("imap_enabled") is not None:
        flag = data["imap_enabled"]
        row["imap_enabled"] = 0 if str(flag).strip().lower() in ("", "0", "false", "off", "no") else 1
    password = data.get("smtp_password")
    if password is not None and str(password).strip() and MASK not in str(password):
        row["smtp_password"] = str(password)
    if old is not None and (not row["imap_enabled"] or any(row[k] != old[k] for k in (
            "imap_enabled", "imap_host", "imap_port", "smtp_user", "smtp_password"))):
        row["imap_status"] = ""
    if row["role"] not in ROLES:
        raise MailboxError("Role must be a sending mailbox or a warm-up partner.")
    if not _EMAIL.match(row["from_email"]):
        raise MailboxError("Type a valid email address for this mailbox.")
    if not row["smtp_host"]:
        raise MailboxError("Type the outgoing mail server (SMTP host) for this mailbox.")
    if row["smtp_security"] not in ("ssl", "starttls"):
        row["smtp_security"] = "ssl"
    if not row["smtp_user"]:
        row["smtp_user"] = row["from_email"]
    if row["imap_enabled"] and not row["imap_host"]:  # inbox reading off: keep whatever is stored, derive nothing
        row["imap_host"] = _derive_imap(row["smtp_host"])
    for key in ("smtp_port", "imap_port"):
        if not 1 <= row[key] <= 65535:
            raise MailboxError("A port number must be between 1 and 65535 (usually 465 or 587 for sending, 993 for reading).")
    row["daily_max"] = max(0, row["daily_max"])
    row["warmup_daily_max"] = max(0, row["warmup_daily_max"])
    if not row["label"]:
        row["label"] = row["from_email"]
    try:
        date.fromisoformat(row["warmup_start"])
    except ValueError:
        row["warmup_start"] = now_ist().date().isoformat()
    if row["enabled"] and (old is None or not old["enabled"] or old["role"] != row["role"]):
        _check_limit(conn, row["role"], mb_id)
    cols = [c for c in row if c != "id"]
    if mb_id:
        conn.execute(f"UPDATE mailboxes SET {', '.join(c + ' = ?' for c in cols)} WHERE id = ?",
                     [row[c] for c in cols] + [mb_id])
    else:
        cur = conn.execute(f"INSERT INTO mailboxes ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                           [row[c] for c in cols])
        mb_id = int(cur.lastrowid or 0)
    conn.commit()
    return mb_id


def set_state(conn: sqlite3.Connection, mb_id: int, *, enabled: bool | None = None,
              paused_reason: str | None = None) -> None:
    if enabled is not None:
        mb = get(conn, mb_id)
        if mb is not None and enabled and not mb["enabled"]:
            _check_limit(conn, mb["role"], mb_id)
        conn.execute("UPDATE mailboxes SET enabled = ? WHERE id = ?", (1 if enabled else 0, mb_id))
    if paused_reason is not None:
        conn.execute("UPDATE mailboxes SET paused_reason = ? WHERE id = ?", (paused_reason, mb_id))
    conn.commit()


def delete(conn: sqlite3.Connection, mb_id: int) -> None:
    used = conn.execute("SELECT 1 FROM messages WHERE mailbox_id = ? LIMIT 1", (mb_id,)).fetchone() or \
        conn.execute("SELECT 1 FROM warmup_mails WHERE from_mb = ? OR to_mb = ? LIMIT 1", (mb_id, mb_id)).fetchone()
    if used:
        raise MailboxError("This mailbox has already sent or received mail here, so it cannot be deleted. "
                           "Turn it off instead.")
    conn.execute("DELETE FROM mailboxes WHERE id = ?", (mb_id,))
    conn.commit()


# ------------------------------------------------------------------------------------------------ the warm-up ramp
def _start(mb: dict[str, Any]) -> date:
    try:
        return date.fromisoformat(str(mb["warmup_start"]))
    except ValueError:
        return now_ist().date()


def warmup_day(mb: dict[str, Any], today: date) -> int:
    """1 on the warm-up start day, 0 and below before it."""
    return (today - _start(mb)).days + 1


def outreach_start(mb: dict[str, Any]) -> date:
    return _start(mb) + timedelta(days=WARMUP_DAYS)


def outreach_cap(mb: dict[str, Any], today: date) -> int:
    """How many outreach emails this mailbox may send today: none for two weeks, then 5 a day, +5 each week."""
    if mb.get("role") != "outreach":
        return 0
    day = warmup_day(mb, today)
    if day <= WARMUP_DAYS:
        return 0
    return max(0, min(int(mb["daily_max"]), 5 * ((day - WARMUP_DAYS - 1) // 7 + 1)))


def warmup_cap(mb: dict[str, Any], today: date) -> int:
    day = warmup_day(mb, today)
    return 0 if day <= 0 else min(int(mb["warmup_daily_max"]), 2 * day)


# ------------------------------------------------------------------------------------------------ today's counts
def _midnight(now: datetime) -> str:
    return iso(now.replace(hour=0, minute=0, second=0, microsecond=0))


def sent_today(conn: sqlite3.Connection, mb_id: int, now: datetime) -> int:
    return int(conn.execute(
        "SELECT COUNT(*) FROM messages WHERE mailbox_id = ? AND channel = 'email' "
        "AND status IN ('sending', 'sent', 'check_manually', 'bounced') AND sending_at >= ?", (mb_id, _midnight(now)),
    ).fetchone()[0])


def warmup_sent_today(conn: sqlite3.Connection, mb_id: int, now: datetime) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM warmup_mails WHERE from_mb = ? AND sent_at >= ?",
                            (mb_id, _midnight(now))).fetchone()[0])


def room_today(conn: sqlite3.Connection, mb: dict[str, Any], now: datetime) -> int:
    """Outreach emails this mailbox can still send today (0 when off, paused or still warming up)."""
    if not mb["enabled"] or mb["paused_reason"] or mb["role"] != "outreach":
        return 0
    return max(0, outreach_cap(mb, now.date()) - sent_today(conn, mb["id"], now))


def outreach_ready(conn: sqlite3.Connection, today: date, *, test_mode: bool = False) -> bool:
    """True when an enabled, unpaused Outreach mailbox could send today (test mode skips the warm-up wait)."""
    for mb in list_all(conn, role="outreach", enabled_only=True):
        if mb["paused_reason"]:
            continue
        if test_mode or outreach_cap(mb, today) > 0:
            return True
    return False


def pick_for_send(conn: sqlite3.Connection, now: datetime, *,
                  exclude: frozenset[int] = frozenset()) -> dict[str, Any] | None:
    """The mailbox that should send next: fewest sent today, then lowest id."""
    best: tuple[int, int] | None = None
    chosen: dict[str, Any] | None = None
    for mb in list_all(conn, role="outreach", enabled_only=True):
        if mb["id"] in exclude or room_today(conn, mb, now) <= 0:
            continue
        key = (sent_today(conn, mb["id"], now), mb["id"])
        if best is None or key < best:
            best, chosen = key, mb
    return chosen


def smtp_settings(mb: dict[str, Any]) -> dict[str, Any]:
    """The dict ``mailer.send_mail`` takes."""
    return {"host": mb["smtp_host"], "port": mb["smtp_port"], "security": mb["smtp_security"],
            "user": mb["smtp_user"], "password": mb["smtp_password"], "from_email": mb["from_email"],
            "from_name": mb["from_name"]}


# ------------------------------------------------------------------------------------------------ one-time move
def migrate_from_settings(settings: Any) -> int | None:
    """First start after the update: the single SMTP account from Settings becomes mailbox 1 (kept in Settings too)."""
    cfg = settings.load()
    smtp = cfg.get("smtp") or {}
    host = str(smtp.get("host") or "").strip()
    from_email = str(smtp.get("from_email") or smtp.get("user") or "").strip()
    if not host or not from_email:
        return None
    with store.db() as conn:
        if conn.execute("SELECT 1 FROM mailboxes LIMIT 1").fetchone():
            return None
        try:
            mb_id = save(conn, {
                "label": "Mailbox 1", "role": "outreach", "from_name": (cfg.get("sender") or {}).get("name", ""),
                "from_email": from_email, "smtp_host": host, "smtp_port": smtp.get("port") or 465,
                "smtp_security": smtp.get("security") or "ssl", "smtp_user": smtp.get("user") or from_email,
                "smtp_password": smtp.get("password") or "", "warmup_start": now_ist().date().isoformat()})  # new outreach domain (2026-11-20): warm it up first
        except MailboxError:
            return None
        with conn:
            conn.execute("UPDATE messages SET mailbox_id = ? WHERE channel = 'email' AND mailbox_id IS NULL "
                         "AND status IN ('sent', 'check_manually')", (mb_id,))
            store.log(conn, "info", f"Your existing email account ({from_email}) is now Mailbox 1: it warms up for "
                                      "14 days before outreach emails start (change 'Warm-up started on' to skip)")
    return mb_id
