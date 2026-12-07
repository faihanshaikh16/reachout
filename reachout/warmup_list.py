"""The user's warm-up list: addresses the user owns (or whose owners agreed) that receive warm-up mail from our
mailboxes. The user opens those mails by hand, rescues them from spam and replies to some.

Hard rule: a lead, a Do-Not-Contact address or an address without mail records never gets on the list, and
``is_safe_recipient`` is asked again right before every warm-up mail. There is no limit on the list's size."""

import json
import re
import sqlite3
from datetime import timedelta
from typing import Any

from reachout import config, mailboxes

_EMAIL_IN_TEXT = re.compile(r"[^\s@<>,;\"']+@[^\s@<>,;\"']+\.[^\s@<>,;\"']+")
_TOKEN = re.compile(r'''(?P<name>(?:"[^"]*"|[^<>,;\n"])*)<(?P<addr>[^<>\s,;]+)>|(?P<plain>[^\s,;<>]+)''')


class ListError(Exception):
    """A problem the user can read as is."""


def _clean(email: str) -> str:
    return str(email or "").strip().strip("<>").strip().lower()


# ------------------------------------------------------------------------------------------------ the safety rules
def is_lead_address(conn: sqlite3.Connection, email: str) -> bool:
    """True when the address is a lead's email or sits in a lead's other addresses (extra JSON), any letter case."""
    e = _clean(email)
    if not e:
        return False
    if conn.execute("SELECT 1 FROM leads WHERE lower(trim(email)) = ? LIMIT 1", (e,)).fetchone():
        return True
    for row in conn.execute("SELECT extra FROM leads WHERE extra IS NOT NULL AND instr(lower(extra), ?) > 0", (e,)):
        # every column of the export counts (emails, mailto: links, "a@b|c@d" lists ...), not only "emails"
        text = str(row[0] or "").replace("|", " ").replace("mailto:", " ")
        if e in {m.lower().strip(".") for m in _EMAIL_IN_TEXT.findall(text)}:
            return True
    return False


def is_dnc(conn: sqlite3.Connection, email: str) -> bool:
    """On Do-Not-Contact as an address, or its domain is a business website that asked us to stop."""
    e = _clean(email)
    if conn.execute("SELECT 1 FROM dnc WHERE kind = 'email' AND value = ?", (e,)).fetchone() is not None:
        return True
    domain = e.rsplit("@", 1)[-1]
    return bool(domain) and conn.execute(
        "SELECT 1 FROM dnc WHERE kind = 'host' AND (value = ? OR value = ?)", (domain, "www." + domain)).fetchone() is not None


def _own_mailbox(conn: sqlite3.Connection, email: str) -> bool:
    return conn.execute("SELECT 1 FROM mailboxes WHERE lower(trim(from_email)) = ? LIMIT 1",
                        (_clean(email),)).fetchone() is not None


def is_safe_recipient(conn: sqlite3.Connection, email: str) -> bool:
    """An enabled list address or one of our mailbox addresses, and not a lead address, not Do-Not-Contact."""
    e = _clean(email)
    if not e:
        return False
    listed = conn.execute("SELECT 1 FROM warmup_contacts WHERE email = ? AND enabled = 1", (e,)).fetchone()
    if not (listed or _own_mailbox(conn, e)):
        return False
    return not is_lead_address(conn, e) and not is_dnc(conn, e)


# ------------------------------------------------------------------------------------------------ adding
def _refusal(conn: sqlite3.Connection, e: str, mx_cache: dict[str, str]) -> str:
    if not mailboxes._EMAIL.match(e) or len(e) > 254:
        return "this is not a valid email address"
    if conn.execute("SELECT 1 FROM warmup_contacts WHERE email = ?", (e,)).fetchone():
        return "it is already on the list"
    if _own_mailbox(conn, e):
        return "it is one of your own sending mailboxes (those already warm up with each other)"
    if is_lead_address(conn, e):
        return "it belongs to a lead: warm-up mail must never go to a business you want as a customer"
    if is_dnc(conn, e):
        return "it is on your Do-Not-Contact list"
    domain = e.rsplit("@", 1)[-1]
    if domain not in mx_cache:
        from reachout import mailwork  # lazy: mailwork imports this module
        mx_cache[domain] = mailwork.domain_hint(e)
    if mx_cache[domain]:
        return f"the domain {domain} has no email (MX) records, so it cannot receive mail"
    return ""


def _add(conn: sqlite3.Connection, email: str, name: str, mx_cache: dict[str, str]) -> int:
    e = _clean(email)
    why = _refusal(conn, e, mx_cache)
    if why:
        raise ListError(why[0].upper() + why[1:] + ".")
    cur = conn.execute("INSERT INTO warmup_contacts (email, name, enabled, note, created_at) VALUES (?, ?, 1, '', ?)",
                       (e, str(name or "").strip()[:80], config.iso()))
    return int(cur.lastrowid or 0)


def add(conn: sqlite3.Connection, email: str, name: str = "") -> int:
    contact_id = _add(conn, email, name, {})
    conn.commit()
    return contact_id


def parse(text: str) -> list[tuple[str, str]]:
    """[(email, name)] from pasted text: separated by new lines, commas, semicolons or spaces; 'Name <a@b.com>' is fine."""
    out: list[tuple[str, str]] = []
    for m in _TOKEN.finditer(str(text or "")):
        if m["plain"]:
            out.append((m["plain"], ""))
            continue
        words = m["name"].replace('"', " ").split()
        for w in [w for w in words if "@" in w]:  # "a@b.com c@d.com <e@f.com>": the first two are plain addresses
            out.append((w, ""))
        out.append((m["addr"], " ".join(w for w in words if "@" not in w)))
    return out


def add_many(conn: sqlite3.Connection, text: str) -> dict[str, Any]:
    added, refused = 0, []
    mx_cache: dict[str, str] = {}
    items = parse(text)
    # slow mail-record lookups first, before any insert, so no database write lock is held while we wait on the network
    for email, _name in items:
        e = _clean(email)
        if mailboxes._EMAIL.match(e) and len(e) <= 254:
            domain = e.rsplit("@", 1)[-1]
            if domain not in mx_cache:
                from reachout import mailwork  # lazy: mailwork imports this module
                mx_cache[domain] = mailwork.domain_hint(e)
    for email, name in items:
        try:
            _add(conn, email, name, mx_cache)
            added += 1
        except ListError as exc:
            refused.append({"email": _clean(email), "reason": str(exc)})
    conn.commit()
    return {"added": added, "refused": refused}


# ------------------------------------------------------------------------------------------------ reading and changing
def list_all(conn: sqlite3.Connection, *, search: str = "", limit: int = 100, offset: int = 0) -> dict[str, Any]:
    where, args = "", []
    term = str(search or "").strip().lower()
    if term:
        where = " WHERE instr(lower(email), ?) > 0 OR instr(lower(name), ?) > 0"
        args = [term, term]
    total = int(conn.execute(f"SELECT COUNT(*) FROM warmup_contacts{where}", args).fetchone()[0])
    rows = [dict(r) for r in conn.execute(
        f"SELECT id, email, name, enabled FROM warmup_contacts{where} ORDER BY email LIMIT ? OFFSET ?",
        [*args, max(1, int(limit)), max(0, int(offset))])]
    since = config.iso(config.now_ist() - timedelta(days=7))
    for r in rows:
        r["enabled"] = 1 if r["enabled"] else 0
        r["sent_7d"] = int(conn.execute("SELECT COUNT(*) FROM warmup_mails WHERE to_contact = ? AND sent_at >= ?",
                                        (r["id"], since)).fetchone()[0])
    return {"rows": rows, "total": total}


def enabled_contacts(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT id, email, name FROM warmup_contacts WHERE enabled = 1 ORDER BY id")]


def set_enabled(conn: sqlite3.Connection, contact_id: int, on: bool) -> None:
    conn.execute("UPDATE warmup_contacts SET enabled = ? WHERE id = ?", (1 if on else 0, int(contact_id)))
    conn.commit()


def delete(conn: sqlite3.Connection, contact_id: int) -> None:
    conn.execute("DELETE FROM warmup_contacts WHERE id = ?", (int(contact_id),))
    conn.commit()
