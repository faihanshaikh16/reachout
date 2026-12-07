"""WhatsApp numbers (1 to 10): one saved WhatsApp Web login folder each, a daily limit each, and the rule that keeps
a lead's follow-up on the number that sent the first message."""

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from reachout import config, store
from reachout.config import iso

MAX_ACCOUNTS = 10
SCAN_PAUSE = "scan the QR code in this number's WhatsApp window"  # a number not linked yet is paused with this
ORIGINAL_PROFILE = "wa-profile"  # the login folder of the first number (before several numbers existed)


class WaAccountError(Exception):
    """A problem the user can fix; the message is shown as is."""


# ------------------------------------------------------------------------------------------------ reading
def list_all(conn: sqlite3.Connection, *, enabled_only: bool = False) -> list[dict[str, Any]]:
    sql = "SELECT * FROM wa_accounts" + (" WHERE enabled = 1" if enabled_only else "") + " ORDER BY id"
    return [dict(r) for r in conn.execute(sql)]


def get(conn: sqlite3.Connection, acc_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM wa_accounts WHERE id = ?", (acc_id,)).fetchone()
    return dict(row) if row else None


def profile_dir(acc: dict[str, Any]) -> Path:
    """The folder that keeps this number's WhatsApp Web login."""
    return config.data_dir() / str(acc["profile"])


# ------------------------------------------------------------------------------------------------ saving
def _need(conn: sqlite3.Connection, acc_id: int) -> dict[str, Any]:
    acc = get(conn, acc_id)
    if acc is None:
        raise WaAccountError("That WhatsApp number no longer exists.")
    return acc


def _limit(value: Any) -> int:
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise WaAccountError("The daily limit must be a whole number.") from None
    if number < 0:
        raise WaAccountError("The daily limit cannot be below 0.")
    return number


def add(conn: sqlite3.Connection, label: str = "", daily_max: int = 30) -> int:
    """Add a number and return its id. It starts paused (not linked yet). Its login folder is named after the id (ids are never reused)."""
    if int(conn.execute("SELECT COUNT(*) FROM wa_accounts").fetchone()[0]) >= MAX_ACCOUNTS:
        raise WaAccountError(f"You can use at most {MAX_ACCOUNTS} WhatsApp numbers. Delete one first.")
    limit = _limit(daily_max)
    cur = conn.execute("INSERT INTO wa_accounts (label, profile, daily_max, paused_reason, created_at) "
                       "VALUES (?, '', ?, ?, ?)", (str(label or "").strip(), limit, SCAN_PAUSE, iso()))
    acc_id = int(cur.lastrowid or 0)
    conn.execute("UPDATE wa_accounts SET profile = ?, label = CASE WHEN label = '' THEN ? ELSE label END WHERE id = ?",
                 (f"wa-profile-{acc_id}", f"WhatsApp {acc_id}", acc_id))
    conn.commit()
    return acc_id


def update(conn: sqlite3.Connection, acc_id: int, *, label: str | None = None, daily_max: int | None = None) -> None:
    _need(conn, acc_id)
    if label is not None and not str(label).strip():
        raise WaAccountError("Give this WhatsApp number a name.")
    limit = _limit(daily_max) if daily_max is not None else None
    if label is not None:
        conn.execute("UPDATE wa_accounts SET label = ? WHERE id = ?", (str(label).strip(), acc_id))
    if limit is not None:
        conn.execute("UPDATE wa_accounts SET daily_max = ? WHERE id = ?", (limit, acc_id))
    conn.commit()


def set_state(conn: sqlite3.Connection, acc_id: int, *, enabled: bool | None = None,
              paused_reason: str | None = None) -> None:
    if enabled is not None:
        conn.execute("UPDATE wa_accounts SET enabled = ? WHERE id = ?", (1 if enabled else 0, acc_id))
    if paused_reason is not None:
        conn.execute("UPDATE wa_accounts SET paused_reason = ? WHERE id = ?", (paused_reason, acc_id))
    conn.commit()


def delete(conn: sqlite3.Connection, acc_id: int) -> None:
    """Remove a number from the list (its login folder stays on disk)."""
    acc = _need(conn, acc_id)
    if acc["profile"] == ORIGINAL_PROFILE:
        raise WaAccountError("This is your original WhatsApp number, so it cannot be deleted. Turn it off instead.")
    if conn.execute("SELECT 1 FROM messages WHERE wa_account_id = ? LIMIT 1", (acc_id,)).fetchone():
        raise WaAccountError("This number has already sent messages here, so it cannot be deleted. "
                             "Turn it off instead.")
    conn.execute("DELETE FROM wa_accounts WHERE id = ?", (acc_id,))
    conn.commit()


# ------------------------------------------------------------------------------------------------ today's counts
def _midnight(now: datetime) -> str:
    return iso(now.replace(hour=0, minute=0, second=0, microsecond=0))


def sent_today(conn: sqlite3.Connection, acc_id: int, now: datetime) -> int:
    return int(conn.execute(
        "SELECT COUNT(*) FROM messages WHERE wa_account_id = ? AND channel = 'whatsapp' "
        "AND status IN ('sending', 'sent', 'check_manually') AND sending_at >= ?", (acc_id, _midnight(now)),
    ).fetchone()[0])


def room_today(conn: sqlite3.Connection, acc: dict[str, Any], now: datetime) -> int:
    """Messages this number can still send today (0 when off or paused)."""
    if not acc["enabled"] or acc["paused_reason"]:
        return 0
    return max(0, int(acc["daily_max"]) - sent_today(conn, acc["id"], now))


def total_cap(conn: sqlite3.Connection) -> int:
    """The most WhatsApp messages all turned-on numbers together may send in a day."""
    return int(conn.execute("SELECT COALESCE(SUM(daily_max), 0) FROM wa_accounts WHERE enabled = 1").fetchone()[0])


# ------------------------------------------------------------------------------------------------ which number sends
def first_accounts(conn: sqlite3.Connection, lead_ids: list[int] | set[int]) -> dict[int, int]:
    """lead id -> the number that sent that lead's first WhatsApp message."""
    ids = list(lead_ids)
    out: dict[int, int] = {}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        rows = conn.execute(
            "SELECT lead_id, wa_account_id FROM messages WHERE kind = 'first' AND channel = 'whatsapp' "
            "AND status IN ('sent', 'check_manually') AND wa_account_id IS NOT NULL "
            f"AND lead_id IN ({', '.join('?' * len(chunk))}) ORDER BY id", chunk)
        for row in rows:
            out[int(row["lead_id"])] = int(row["wa_account_id"])
    return out


def may_send(acc_id: int, msg: dict[str, Any], first_acc: dict[int, int]) -> bool:
    if msg.get("wa_account_id"):
        return int(msg["wa_account_id"]) == acc_id
    if msg["kind"] == "follow_up" and msg["lead_id"] in first_acc:
        return first_acc[msg["lead_id"]] == acc_id
    return True


# ------------------------------------------------------------------------------------------------ one-time move
def migrate(settings: Any) -> int | None:
    """First start after the update: the existing WhatsApp login becomes number 1 (safe to call on every start)."""
    with store.db() as conn:
        if conn.execute("SELECT 1 FROM wa_accounts LIMIT 1").fetchone():
            return None
        try:
            limit = int((settings.load().get("caps") or {}).get("whatsapp"))
            if limit < 0:
                limit = 30
        except (TypeError, ValueError, AttributeError):
            limit = 30
        with conn:
            cur = conn.execute(
                "INSERT INTO wa_accounts (label, profile, daily_max, created_at) VALUES ('WhatsApp 1', ?, ?, ?)",
                (ORIGINAL_PROFILE, limit, iso()))
            acc_id = int(cur.lastrowid or 0)
            conn.execute("UPDATE messages SET wa_account_id = ? WHERE channel = 'whatsapp' AND wa_account_id IS NULL "
                         "AND status IN ('sent', 'check_manually')", (acc_id,))
            store.log(conn, "info", f"Your WhatsApp number is now 'WhatsApp 1' ({limit} messages a day). "
                                    "Add more numbers on the Send tab.")
    return acc_id
