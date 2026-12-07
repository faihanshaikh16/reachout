"""Hiring brands source scorecard: per source key, how many companies were found, had an email, were imported,
were sent a message and replied. Read-only SQL; the counts are by each candidate's own source (not sightings)."""

from __future__ import annotations

import sqlite3
from typing import Any

REPLIED_STAGES = ("replied", "interested")


def scorecard(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    from reachout import jobleads

    rows = {k: {"key": k, "found": 0, "email_found": 0, "imported": 0, "sent": 0, "replied": 0}
            for k in jobleads.SOURCE_KEYS}
    sql = (f"SELECT c.found_via AS found_via, c.found_platform AS platform, c.email AS email, c.lead_id AS lead_id, "
           f"l.stage AS stage, "
           f"EXISTS (SELECT 1 FROM messages m WHERE m.lead_id = l.id AND m.status = 'sent') AS was_sent "
           f"FROM job_candidates c LEFT JOIN leads l ON l.id = c.lead_id")
    for r in conn.execute(sql):
        key = jobleads.source_key(r["found_via"] or "", r["platform"] or "")
        row = rows.get(key)
        if row is None:
            continue
        row["found"] += 1
        if (r["email"] or "").strip():
            row["email_found"] += 1
        if r["lead_id"] is not None:
            row["imported"] += 1
            if r["was_sent"]:
                row["sent"] += 1
            if r["stage"] in REPLIED_STAGES:
                row["replied"] += 1
    return [rows[k] for k in jobleads.SOURCE_KEYS]


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    try:
        return any(r[1] == column for r in conn.execute(f"PRAGMA table_info({table})"))
    except sqlite3.Error:
        return False


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is not None


def amazon_row(conn: sqlite3.Connection) -> dict[str, Any]:
    """The Amazon sellers scorecard row, counted like the hiring-brands rows (own candidates, not sightings)."""
    row = {"key": "amazon", "found": 0, "email_found": 0, "imported": 0, "sent": 0, "replied": 0}
    if not _table_exists(conn, "ecom_candidates"):
        return row
    sql = ("SELECT c.email AS email, c.lead_id AS lead_id, l.stage AS stage, "
           "EXISTS (SELECT 1 FROM messages m WHERE m.lead_id = l.id AND m.status = 'sent') AS was_sent "
           "FROM ecom_candidates c LEFT JOIN leads l ON l.id = c.lead_id WHERE c.marketplace = 'amazon'")
    for r in conn.execute(sql):
        row["found"] += 1
        if (r["email"] or "").strip():
            row["email_found"] += 1
        if r["lead_id"] is not None:
            row["imported"] += 1
            if r["was_sent"]:
                row["sent"] += 1
            if r["stage"] in REPLIED_STAGES:
                row["replied"] += 1
    return row


def _jobs_contact_found(conn: sqlite3.Connection) -> int:
    """Hiring-brand rows with a usable email, or (when the column exists) a phone."""
    if not _table_exists(conn, "job_candidates"):
        return 0
    cond = "TRIM(COALESCE(email, '')) != ''"
    if _has_column(conn, "job_candidates", "phone"):
        cond += " OR TRIM(COALESCE(phone, '')) != ''"
    return int(conn.execute(f"SELECT COUNT(*) FROM job_candidates WHERE {cond}").fetchone()[0])


def amazon_contact_found(conn: sqlite3.Connection) -> int:
    if not _table_exists(conn, "ecom_candidates"):
        return 0
    return int(conn.execute("SELECT COUNT(*) FROM ecom_candidates WHERE marketplace = 'amazon' AND "
                            "(TRIM(COALESCE(email, '')) != '' OR TRIM(COALESCE(phone, '')) != '')").fetchone()[0])


def overview(conn: sqlite3.Connection) -> dict[str, Any]:
    """E-commerce Overview: ``sources`` (found, contact_found, imported, sent, replied per source) and the combined
    ``scorecard`` (hiring-brand rows plus an 'amazon' row). Read-only SQL."""
    rows = scorecard(conn) if _table_exists(conn, "job_candidates") else []
    amazon = amazon_row(conn)
    jobs = {"key": "jobs", "found": 0, "contact_found": _jobs_contact_found(conn), "imported": 0, "sent": 0, "replied": 0}
    for r in rows:
        for k in ("found", "imported", "sent", "replied"):
            jobs[k] += int(r[k])
    az = {"key": "amazon", "found": amazon["found"], "contact_found": amazon_contact_found(conn),
          "imported": amazon["imported"], "sent": amazon["sent"], "replied": amazon["replied"]}
    return {"sources": [jobs, az], "scorecard": rows + [amazon]}
