"""SQLite storage: leads, messages, Do-Not-Contact list and a short activity log.

The double-send rule lives here: a message only moves to ``sending`` from ``approved`` (compare-and-set), the partial
unique index allows one sending/sent/check_manually message per lead and kind, and any ``sending`` row found at
start-up becomes ``check_manually`` (it is never resent automatically).
"""

import base64
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from reachout import dbdriver, vault
from reachout.config import iso

DB_PATH: Path | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    name TEXT NOT NULL,
    short_name TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    website TEXT NOT NULL DEFAULT '',
    host TEXT NOT NULL DEFAULT '',
    site_key TEXT NOT NULL DEFAULT '',
    report_path TEXT NOT NULL DEFAULT '',
    phone_raw TEXT NOT NULL DEFAULT '',
    phone_e164 TEXT NOT NULL DEFAULT '',
    phone_type TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    maps_url TEXT NOT NULL DEFAULT '',
    findings TEXT,
    priority INTEGER NOT NULL DEFAULT 0,
    legacy_findings TEXT NOT NULL DEFAULT '',
    language TEXT NOT NULL DEFAULT '',
    language_note TEXT NOT NULL DEFAULT '',
    wa_status TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL,
    skip_reason TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    is_test INTEGER NOT NULL DEFAULT 0,
    outcome_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS leads_phone ON leads(phone_e164);
CREATE INDEX IF NOT EXISTS leads_host ON leads(host);
CREATE INDEX IF NOT EXISTS leads_stage ON leads(stage);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    lead_id INTEGER NOT NULL REFERENCES leads(id),
    kind TEXT NOT NULL,
    channel TEXT NOT NULL,
    language TEXT NOT NULL DEFAULT 'en',
    angle TEXT NOT NULL DEFAULT '',
    finding_code TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    core TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    guard_notes TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '',
    provider_ref TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    approved_at TEXT,
    sending_at TEXT,
    sent_at TEXT
);
CREATE INDEX IF NOT EXISTS messages_status ON messages(status, channel);
CREATE INDEX IF NOT EXISTS messages_lead ON messages(lead_id);
CREATE UNIQUE INDEX IF NOT EXISTS one_send_per_kind
    ON messages(lead_id, kind) WHERE status IN ('sending', 'sent', 'check_manually');
CREATE TABLE IF NOT EXISTS dnc (
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL,
    PRIMARY KEY (kind, value)
);
CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, at TEXT NOT NULL, level TEXT NOT NULL, msg TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS mailboxes (
    id INTEGER PRIMARY KEY,
    label TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'outreach',
    from_name TEXT NOT NULL DEFAULT '',
    from_email TEXT NOT NULL,
    smtp_host TEXT NOT NULL DEFAULT '',
    smtp_port INTEGER NOT NULL DEFAULT 465,
    smtp_security TEXT NOT NULL DEFAULT 'ssl',
    smtp_user TEXT NOT NULL DEFAULT '',
    smtp_password TEXT NOT NULL DEFAULT '',
    imap_host TEXT NOT NULL DEFAULT '',
    imap_port INTEGER NOT NULL DEFAULT 993,
    enabled INTEGER NOT NULL DEFAULT 1,
    daily_max INTEGER NOT NULL DEFAULT 30,
    warmup_daily_max INTEGER NOT NULL DEFAULT 15,
    warmup_start TEXT NOT NULL,
    paused_reason TEXT NOT NULL DEFAULT '',
    imap_state TEXT NOT NULL DEFAULT '{}',
    imap_status TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS warmup_mails (
    id INTEGER PRIMARY KEY,
    from_mb INTEGER NOT NULL,
    to_mb INTEGER NOT NULL,
    message_id TEXT NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    in_reply_to TEXT NOT NULL DEFAULT '',
    sent_at TEXT NOT NULL,
    seen_at TEXT,
    folder TEXT NOT NULL DEFAULT '',
    rescued INTEGER NOT NULL DEFAULT 0,
    replied_at TEXT
);
CREATE INDEX IF NOT EXISTS warmup_mails_msgid ON warmup_mails(message_id);
CREATE TABLE IF NOT EXISTS warmup_contacts (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lessons (
    id INTEGER PRIMARY KEY,
    market TEXT NOT NULL,
    text TEXT NOT NULL,
    why TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'ai',
    status TEXT NOT NULL DEFAULT 'on',
    review_id INTEGER,
    created_at TEXT NOT NULL,
    segment TEXT NOT NULL DEFAULT 'local'
);
CREATE TABLE IF NOT EXISTS learning_reviews (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    market TEXT NOT NULL,
    lessons_n INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    segment TEXT NOT NULL DEFAULT 'local'
);
CREATE TABLE IF NOT EXISTS unsub_events (
    code TEXT PRIMARY KEY,
    clicked_at TEXT NOT NULL DEFAULT '',
    how TEXT NOT NULL DEFAULT '',
    lead_id INTEGER,
    applied_at TEXT
);
CREATE TABLE IF NOT EXISTS wa_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL DEFAULT '',
    profile TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    daily_max INTEGER NOT NULL DEFAULT 30,
    paused_reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS imported_files (
    name TEXT PRIMARY KEY,
    path TEXT NOT NULL DEFAULT '',
    batch TEXT NOT NULL DEFAULT '',
    at TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS store_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '');
"""

# Lead columns added after the first release (MapsScraper import): added to older databases on start-up.
LATER_LEAD_COLUMNS = (
    ("address", "TEXT NOT NULL DEFAULT ''"),
    ("pincode", "TEXT NOT NULL DEFAULT ''"),
    ("rating", "REAL"),
    ("reviews", "INTEGER"),
    ("place_id", "TEXT NOT NULL DEFAULT ''"),
    ("listing_status", "TEXT NOT NULL DEFAULT ''"),  # Google's business status, e.g. "Open", "Permanently closed"
    ("pitch", "TEXT NOT NULL DEFAULT ''"),  # "no_website" when sitecheck found the listed website unusable
    ("dup_of", "INTEGER"),  # the lead that gets the message for a shared phone number / website
    ("import_batch", "TEXT NOT NULL DEFAULT ''"),  # export file + targeting it came from
    ("scan_dir", "TEXT NOT NULL DEFAULT ''"),  # sitecheck run folder that holds this lead's assessment
    ("extra", "TEXT"),  # JSON: every other column of the MapsScraper export (hours, socials, all emails, ...)
    ("email_status", "TEXT NOT NULL DEFAULT ''"),  # delivery / bounce state of the lead's email
    ("reply_snippet", "TEXT NOT NULL DEFAULT ''"),  # start of the lead's reply
    ("reply_at", "TEXT"),
    ("reply_guess", "TEXT NOT NULL DEFAULT ''"),  # AI suggestion for a WhatsApp reply: interested / not_interested / stop / unclear
    ("reply_why", "TEXT NOT NULL DEFAULT ''"),
    ("reply_channel", "TEXT NOT NULL DEFAULT ''"),  # 'whatsapp' when the scanner (not the user) set stage replied
    ("country", "TEXT NOT NULL DEFAULT ''"),  # 2-letter upper-case country; '' counts as India
    ("unsub_token", "TEXT NOT NULL DEFAULT ''"),  # random code in this lead's email unsubscribe link (made at first email)
)

# Message columns added later (multiple sending mailboxes).
LATER_MESSAGE_COLUMNS = (
    ("mailbox_id", "INTEGER"),  # the mailbox an email goes out from (set when it is claimed for sending)
    ("wa_account_id", "INTEGER"),  # the WhatsApp number a message goes out from
    ("ai_body", "TEXT NOT NULL DEFAULT ''"),  # what the AI wrote (never changed later)
    ("ai_subject", "TEXT NOT NULL DEFAULT ''"),
    ("core_final", "TEXT NOT NULL DEFAULT ''"),  # the owner's rewrite of the AI core (learning)
    ("reject_reason", "TEXT NOT NULL DEFAULT ''"),
    ("learn_note", "TEXT NOT NULL DEFAULT ''"),  # what learning used for this draft
)

# Warm-up mail columns added later (the user's own warm-up list: such a mail has to_mb = 0 and to_contact set).
LATER_WARMUP_COLUMNS = (
    ("to_contact", "INTEGER"),
    ("to_email", "TEXT NOT NULL DEFAULT ''"),
)

# Stages a lead can be in (see README): not yet contacted ...
OPEN_STAGES = ("needs_scan", "ready", "drafted", "approved")
# ... and after the first message.
CONTACTED_STAGES = ("contacted", "followed_up", "check_manually")
OUTCOME_STAGES = ("replied", "interested", "not_interested", "opted_out")


# ---------------------------------------------------------------------------------------------------------------
# Encryption (SQLCipher). The database key is 32 random bytes kept in <data folder>/db.key, wrapped by Windows
# (DPAPI, this Windows user only). The user also has a recovery key (``recovery_key``) on paper.
# ---------------------------------------------------------------------------------------------------------------

KEY_FILE = "db.key"
PLAIN_HEADER = b"SQLite format 3\x00"
_log = logging.getLogger("reachout.store")
_keys: dict[str, bytes] = {}
_keys_lock = threading.Lock()
_warned_plain: set[str] = set()


class DbKeyError(RuntimeError):
    """The database key is missing / cannot be unwrapped, or it does not open the database."""


RECOVER_HINT = ("Reachout cannot read its protected key (this happens after the Windows password was reset or the "
                "Windows profile changed). Close this window, double-click recover_key.bat in the Reachout folder "
                "and type your recovery key (the 13 groups of letters and numbers you saved).")


def _folder_of(path: Path | str) -> Path:
    return Path(path).resolve().parent


def is_plain_file(path: Path | str) -> bool:
    """True when the file exists and is an ordinary (unencrypted) SQLite file."""
    try:
        with open(path, "rb") as fh:
            return fh.read(16) == PLAIN_HEADER
    except OSError:
        return False


def _write_key_file(folder: Path, key: bytes, *, replace: bool = False) -> None:
    """Write db.key atomically (temp file, then a hard link so a second start never half-overwrites a key)."""
    target = folder / KEY_FILE
    tmp = folder / f"{KEY_FILE}.tmp-{os.getpid()}-{secrets.token_hex(4)}"
    tmp.write_bytes(vault.protect_bytes(key))
    try:
        if replace:
            os.replace(tmp, target)
        else:
            try:
                os.link(tmp, target)  # fails when another start made it first: that one wins
            except FileExistsError:
                pass
            except OSError:
                if not target.exists():
                    os.replace(tmp, target)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def key_for(folder: Path | str, *, create: bool = True) -> bytes:
    """The 32-byte database key of this data folder (made on first need)."""
    folder = Path(folder).resolve()
    name = str(folder)
    with _keys_lock:
        cached = _keys.get(name)
        if cached:
            return cached
        target = folder / KEY_FILE
        if not target.exists():
            if not create:
                raise DbKeyError(f"{KEY_FILE} is missing in {folder}")
            folder.mkdir(parents=True, exist_ok=True)
            _write_key_file(folder, secrets.token_bytes(32))
        try:
            key = vault.unprotect_bytes(target.read_bytes())
        except (vault.VaultError, OSError) as exc:
            raise DbKeyError(f"{RECOVER_HINT} ({exc})") from exc
        if len(key) != 32:
            raise DbKeyError(f"{KEY_FILE} is damaged. {RECOVER_HINT}")
        _keys[name] = key
        return key


def forget_keys() -> None:
    with _keys_lock:
        _keys.clear()


def _key_pragma(key: bytes) -> str:
    return f"PRAGMA key = \"x'{key.hex()}'\""


def _open_keyed(path: Path | str, key: bytes) -> "dbdriver.Connection":
    conn = dbdriver.connect(str(path), timeout=10)
    try:
        conn.execute(_key_pragma(key))
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except dbdriver.DatabaseError as exc:
        conn.close()
        if "not a database" in str(exc).lower() or "encrypted" in str(exc).lower():
            raise DbKeyError(f"The database key does not open {Path(path).name}. {RECOVER_HINT}") from exc
        raise
    return conn


def connect(path: Path | None = None) -> sqlite3.Connection:
    target = path or DB_PATH
    if target is None:
        raise RuntimeError("store.DB_PATH is not set")
    plain = is_plain_file(target)
    if plain:  # migration did not (or could not yet) run: keep working on the plain file, say so once
        if str(target) not in _warned_plain:
            _warned_plain.add(str(target))
            _log.warning("the database %s is NOT encrypted (migration did not finish); running on the plain file",
                         target)
        conn = dbdriver.connect(str(target), timeout=10)
    else:
        conn = _open_keyed(target, key_for(_folder_of(target)))
    conn.row_factory = dbdriver.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    """A connection that is always closed (``with store.db() as conn, conn:`` also wraps a transaction)."""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def init(path: Path) -> None:
    """Create the schema and recover from a crash: ``sending`` -> ``check_manually`` (never resent)."""
    global DB_PATH
    DB_PATH = path
    # FIRST, before anything opens the database: encrypt an old plain file (failure keeps the plain file in use).
    result = encrypt_if_plain(path)
    if result.startswith("failed"):
        print(f"Reachout: the database could not be encrypted yet ({result}); it keeps working unencrypted.",
              flush=True)
    _start_backup_encryption(path)
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        had_imported_files = bool(conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'imported_files'").fetchone())
        conn.executescript(SCHEMA)
        if not had_imported_files:
            _first_imported_files_init(conn)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(leads)")}
        if "short_name" not in columns:  # databases made before short names existed
            try:
                conn.execute("ALTER TABLE leads ADD COLUMN short_name TEXT NOT NULL DEFAULT ''")
                conn.commit()
            except dbdriver.OperationalError as exc:  # another Reachout start added it a moment ago
                if "duplicate column" not in str(exc).lower():
                    raise
            else:
                with conn:
                    shortened = _shorten_existing_names(conn)
                    if shortened:
                        log(conn, "warn", f"{shortened} draft / approved message(s) greeted with the full Google Maps "
                                          "title: greeting shortened and moved back to drafts - check and approve again")
        _add_later_columns(conn)
        with conn:
            rows = conn.execute("SELECT id, lead_id FROM messages WHERE status = 'sending'").fetchall()
            for row in rows:
                conn.execute(
                    "UPDATE messages SET status = 'check_manually', detail = ? WHERE id = ?",
                    ("the app stopped while this message was being sent - check the chat or mailbox", row["id"]),
                )
                set_stage(conn, row["lead_id"], "check_manually")
            if rows:
                log(conn, "warn", f"{len(rows)} message(s) were mid-send when the app stopped: marked 'check manually'")
    finally:
        conn.close()


_IMPORT_LOG_LINE = re.compile(r"imported MapsScraper export (.+?\.(?:csv|xlsx|xlsm)) \(", re.IGNORECASE)


def _first_imported_files_init(conn: sqlite3.Connection) -> None:
    """Once, when the imported_files table is first made: remember when, and take the names from the log lines."""
    with conn:
        conn.execute("INSERT OR IGNORE INTO store_meta (key, value) VALUES ('imported_files_since', ?)", (iso(),))
        for at, msg in conn.execute("SELECT at, msg FROM log ORDER BY id").fetchall():
            match = _IMPORT_LOG_LINE.search(msg or "")
            if match:
                conn.execute("INSERT OR IGNORE INTO imported_files (name, path, batch, at, source) "
                             "VALUES (?, '', '', ?, 'log')", (match.group(1).casefold(), at))


def record_imported_file(conn: sqlite3.Connection, name: str, path: str = "", batch: str = "",
                         source: str = "import") -> None:
    """Remember that this scraper file (case-folded name) was imported; the newest import wins."""
    conn.execute("INSERT OR REPLACE INTO imported_files (name, path, batch, at, source) VALUES (?, ?, ?, ?, ?)",
                 (name.casefold(), path, batch, iso(), source))


def imported_file_names(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM imported_files")}


def imported_files_since(conn: sqlite3.Connection) -> str:
    """ISO time of the first start that knew the imported_files table ('' if unknown)."""
    row = conn.execute("SELECT value FROM store_meta WHERE key = 'imported_files_since'").fetchone()
    return row[0] if row else ""


def _add_columns(conn: sqlite3.Connection, table: str, wanted: tuple[tuple[str, str], ...]) -> None:
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    for name, kind in wanted:
        if name in columns:
            continue
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
            conn.commit()
        except dbdriver.OperationalError as exc:  # another Reachout start added it a moment ago
            if "duplicate column" not in str(exc).lower():
                raise


def _add_later_columns(conn: sqlite3.Connection) -> None:
    """Add the columns that came after the first release to an older database (existing rows keep empty values)."""
    _add_columns(conn, "leads", LATER_LEAD_COLUMNS)
    _add_columns(conn, "messages", LATER_MESSAGE_COLUMNS)
    for table in ("lessons", "learning_reviews"):  # learning is kept apart per segment (local / ecom)
        _add_columns(conn, table, (("segment", "TEXT NOT NULL DEFAULT 'local'"),))
    _add_columns(conn, "warmup_mails", LATER_WARMUP_COLUMNS)
    had = {row[1] for row in conn.execute("PRAGMA table_info(mailboxes)")}
    _add_columns(conn, "mailboxes", (("imap_enabled", "INTEGER NOT NULL DEFAULT 0"),))
    if "imap_enabled" not in had:  # inbox reading is now optional and off: old "IMAP problem" notes no longer apply
        conn.execute("UPDATE mailboxes SET imap_status = ''")
        conn.commit()
    conn.execute("CREATE INDEX IF NOT EXISTS leads_place ON leads(place_id)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS leads_unsub_token ON leads(unsub_token) WHERE unsub_token != ''")
    conn.execute("CREATE INDEX IF NOT EXISTS messages_mailbox ON messages(mailbox_id, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS messages_wa_account ON messages(wa_account_id, status)")
    conn.commit()
    _backfill_country(conn)


def _backfill_country(conn: sqlite3.Connection) -> int:
    """Fill ``leads.country`` where it is empty: the export's country, else the phone's country. Touches nothing else
    (no stage, no updated_at); running it again changes nothing."""
    from reachout import contacts  # lazy import, like writer in _shorten_existing_names

    changed = 0
    rows = conn.execute("SELECT id, extra, phone_e164 FROM leads WHERE country = ''").fetchall()
    for r in rows:
        try:
            extra = json.loads(r["extra"]) if r["extra"] else {}
        except ValueError:
            extra = {}
        if not isinstance(extra, dict):
            extra = {}
        value = (contacts.country_code(extra.get("country_code") or extra.get("country"))
                 or contacts.country_from_phone(r["phone_e164"]))
        if value:
            conn.execute("UPDATE leads SET country = ? WHERE id = ?", (value, r["id"]))
            changed += 1
    conn.commit()
    return changed


def _shorten_existing_names(conn: sqlite3.Connection) -> int:
    """One-time step when short names arrive: messages written before greet with the full Maps title. Shorten those
    greetings (draft / approved, not the user's own edits) and move them back to drafts so the user approves the
    text that is actually sent; remember names the user already shortened by hand for the follow-up."""
    from reachout import writer  # lazy import: writer imports store

    changed = 0
    rows = conn.execute(
        "SELECT m.id, m.lead_id, m.body, m.status, m.source, m.guard_notes, l.name, l.category, l.stage "
        "FROM messages m JOIN leads l ON l.id = m.lead_id WHERE m.kind = 'first' ORDER BY m.id"
    ).fetchall()
    for r in rows:
        used = writer.greeting_name(r["body"], r["name"])
        if used:  # already a short name (often the user's own edit): keep it for the follow-up
            conn.execute("UPDATE leads SET short_name = ? WHERE id = ? AND short_name = ''", (used, r["lead_id"]))
            continue
        if r["status"] not in ("draft", "approved") or r["source"] == "edited":
            continue
        short = writer.short_business_name(r["name"])
        body = writer.rewrite_listing_name(r["body"], r["name"], short, r["category"])
        if body == r["body"]:
            continue
        note = ((r["guard_notes"] + " | ") if r["guard_notes"] else "") + \
            "greeting shortened from the Google Maps title: check and approve again"
        conn.execute("UPDATE messages SET body = ?, status = 'draft', approved_at = NULL, guard_notes = ? WHERE id = ?",
                     (body, note[:1000], r["id"]))
        conn.execute("UPDATE leads SET short_name = ? WHERE id = ?", (short, r["lead_id"]))
        if r["stage"] == "approved":
            set_stage(conn, r["lead_id"], "drafted")
        changed += 1
    return changed


def log(conn: sqlite3.Connection, level: str, msg: str) -> None:
    conn.execute("INSERT INTO log (at, level, msg) VALUES (?, ?, ?)", (iso(), level, msg[:500]))
    conn.execute("DELETE FROM log WHERE id < (SELECT MAX(id) - 2000 FROM log)")


def set_stage(conn: sqlite3.Connection, lead_id: int, stage: str, reason: str = "") -> None:
    conn.execute(
        "UPDATE leads SET stage = ?, skip_reason = ?, updated_at = ? WHERE id = ?", (stage, reason, iso(), lead_id)
    )


def skip_lead(conn: sqlite3.Connection, lead: dict[str, Any], reason: str, detail: str) -> None:
    """Set an uncontacted lead aside: reject its open messages, mark it skipped, log it. The caller owns the transaction."""
    conn.execute("UPDATE messages SET status = 'rejected', detail = ? "
                 "WHERE lead_id = ? AND status IN ('draft', 'approved', 'failed', 'not_on_wa')", (detail, lead["id"]))
    set_stage(conn, lead["id"], "skipped", reason)
    log(conn, "info", f"{lead['name']}: {reason}")


def lead_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    try:
        data["findings"] = json.loads(row["findings"]) if row["findings"] else None
    except ValueError:
        data["findings"] = None
    try:
        extra = json.loads(data["extra"]) if data.get("extra") else {}
    except ValueError:
        extra = {}
    data["extra"] = extra if isinstance(extra, dict) else {}
    return data


def get_lead(conn: sqlite3.Connection, lead_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    return lead_dict(row) if row else None


def get_message(conn: sqlite3.Connection, message_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
    return dict(row) if row else None


# ----------------------------------------------------------------------------------------------------------------
# Do-Not-Contact
# ----------------------------------------------------------------------------------------------------------------
def dnc_keys(lead: dict[str, Any]) -> list[tuple[str, str]]:
    keys = []
    if lead.get("phone_e164"):
        keys.append(("phone", lead["phone_e164"]))
    if lead.get("email"):
        keys.append(("email", lead["email"].strip().lower()))
    if lead.get("host"):
        keys.append(("host", lead["host"]))
    return keys


def is_dnc(conn: sqlite3.Connection, lead: dict[str, Any]) -> bool:
    return any(
        conn.execute("SELECT 1 FROM dnc WHERE kind = ? AND value = ?", key).fetchone() for key in dnc_keys(lead)
    )


def add_dnc(conn: sqlite3.Connection, lead: dict[str, Any], reason: str) -> None:
    for kind, value in dnc_keys(lead):
        conn.execute("INSERT OR IGNORE INTO dnc (kind, value, reason, at) VALUES (?, ?, ?, ?)", (kind, value, reason, iso()))


# ----------------------------------------------------------------------------------------------------------------
# the send claim (point of no return)
# ----------------------------------------------------------------------------------------------------------------
def claim_for_send(conn: sqlite3.Connection, message_id: int) -> bool:
    """approved -> sending, committed before anything leaves the laptop. False when someone else got there first or
    this lead already has a sending/sent/unclear message of the same kind (the unique index)."""
    try:
        with conn:
            cur = conn.execute(
                "UPDATE messages SET status = 'sending', sending_at = ?, attempts = attempts + 1 "
                "WHERE id = ? AND status = 'approved'",
                (iso(), message_id),
            )
            return cur.rowcount == 1
    except dbdriver.IntegrityError:
        with conn:
            conn.execute(
                "UPDATE messages SET status = 'rejected', detail = 'this lead was already contacted' WHERE id = ?",
                (message_id,),
            )
        return False


# ---------------------------------------------------------------------------------------------------------------
# Migration of a plain database / plain backups to an encrypted file
# ---------------------------------------------------------------------------------------------------------------

LOCK_FILE = "db.migrate.lock"
_LOCK_STALE_SECONDS = 600
_LOCK_WAIT_SECONDS = 60


def _sql_str(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _user_tables(conn: Any) -> list[str]:
    return [row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def _row_counts(conn: Any) -> dict[str, int]:
    return {name: conn.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0] for name in _user_tables(conn)}


def _remove_quietly(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        _log.warning("could not delete %s", path)


def _remove_side_files(path: Path) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        side = Path(str(path) + suffix)
        if side.exists():
            side.unlink()  # raises when another program still has it open: the caller treats that as a failure


def _encrypt_file(src: Path, key: bytes) -> None:
    """Replace the plain SQLite file ``src`` by an encrypted copy (same content, verified). Raises on any problem and
    then leaves ``src`` untouched."""
    tmp = src.with_name(src.name + ".enc-tmp")
    for leftover in (tmp, Path(str(tmp) + "-wal"), Path(str(tmp) + "-shm"), Path(str(tmp) + "-journal")):
        _remove_quietly(leftover)
    plain = None
    try:
        wal = Path(str(src) + "-wal")
        if wal.exists() and wal.stat().st_size > 0:  # bring the write-ahead log into the main file first
            check = sqlite3.connect(str(src), timeout=10)
            try:
                check.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                check.close()
        plain = dbdriver.connect(str(src), timeout=10)  # no key: a plain file
        version = plain.execute("PRAGMA user_version").fetchone()[0]
        before = _row_counts(plain)
        plain.execute(f"ATTACH DATABASE {_sql_str(str(tmp))} AS enc KEY \"x'{key.hex()}'\"")
        plain.execute("SELECT sqlcipher_export('enc')")
        plain.execute(f"PRAGMA enc.user_version = {int(version)}")
        plain.commit()
        plain.execute("DETACH DATABASE enc")
        plain.close()
        plain = None
        verify = _open_keyed(tmp, key)
        try:
            if verify.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("the encrypted copy failed the integrity check")
            if verify.execute("PRAGMA cipher_integrity_check").fetchall():
                raise RuntimeError("the encrypted copy failed the cipher integrity check")
            if verify.execute("PRAGMA user_version").fetchone()[0] != version:
                raise RuntimeError("the encrypted copy lost the schema version")
            after = _row_counts(verify)
            if after != before:
                raise RuntimeError(f"row counts differ after encryption: {before} -> {after}")
        finally:
            verify.close()
        for suffix in ("-wal", "-shm", "-journal"):
            _remove_quietly(Path(str(tmp) + suffix))
        _remove_side_files(src)
        os.replace(tmp, src)
    except BaseException:
        if plain is not None:
            try:
                plain.close()
            except Exception:
                pass
        for leftover in (tmp, Path(str(tmp) + "-wal"), Path(str(tmp) + "-shm"), Path(str(tmp) + "-journal")):
            _remove_quietly(leftover)
        raise


class _Lock:
    """A lock file shared by every Reachout start (two starts must not migrate the same database)."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / LOCK_FILE
        self.held = False

    def __enter__(self) -> "_Lock":
        deadline = time.monotonic() + _LOCK_WAIT_SECONDS
        while True:
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                self.held = True
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > _LOCK_STALE_SECONDS:
                        self.path.unlink()
                        continue
                except OSError:
                    pass
                if time.monotonic() > deadline:
                    raise TimeoutError("another Reachout start is still encrypting the database")
                time.sleep(0.25)

    def __exit__(self, *exc: Any) -> None:
        if self.held:
            _remove_quietly(self.path)


def encrypt_if_plain(db_path: Path | str) -> str:
    """Encrypt a plain database file in place. Returns "encrypted", "already" or "failed: <reason>".

    Run at start-up before anything else opens the database. On any failure the plain file stays as it was and the
    app keeps running on it (``connect`` opens a plain file without a key)."""
    path = Path(db_path)
    try:
        if not path.exists() or not is_plain_file(path):
            return "already"
        folder = _folder_of(path)
        key = key_for(folder)
        with _Lock(folder):
            if not is_plain_file(path):  # another start finished it while we waited
                return "already"
            _encrypt_file(path, key)
        _warned_plain.discard(str(path))
        _log.info("database %s encrypted", path)
        return "encrypted"
    except BaseException as exc:
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        reason = f"{type(exc).__name__}: {exc}"
        _log.error("database encryption failed, the plain file is kept and used: %s", reason)
        return f"failed: {reason}"


def _backups_folder(folder: Path | str | None) -> tuple[Path, Path]:
    """(data folder, backups folder) from either of the two."""
    base = Path(folder) if folder else (DB_PATH.parent if DB_PATH else None)
    if base is None:
        from reachout.config import data_dir
        base = data_dir()
    if base.name.lower() == "backups":
        return base.parent, base
    return base, base / "backups"


def _plain_backups(backups: Path) -> list[Path]:
    if not backups.is_dir():
        return []
    return [p for p in sorted(backups.glob("*.db")) if is_plain_file(p)]


def encrypt_backups(folder: Path | str | None = None) -> tuple[int, int]:
    """Encrypt every plain ``backups/*.db`` in place with the database key. Idempotent; a file that fails is logged
    and skipped. Returns (files encrypted now, files that were plain)."""
    data, backups = _backups_folder(folder)
    todo = _plain_backups(backups)
    if not todo:
        return (0, 0)
    key = key_for(data)
    done = 0
    for path in todo:
        try:
            with _Lock(data):
                if is_plain_file(path):
                    _encrypt_file(path, key)
            done += 1
        except Exception as exc:
            _log.error("backup %s was not encrypted: %s: %s", path.name, type(exc).__name__, exc)
    return (done, len(todo))


def backup_to(dest: Path | str, source: Path | None = None) -> None:
    """Make a consistent, ENCRYPTED copy of the database (for deploy backups / rehearsals); never writes a plain file."""
    src = source or DB_PATH
    if src is None:
        raise RuntimeError("store.DB_PATH is not set")
    dest = Path(dest)
    if dest.exists():
        raise FileExistsError(str(dest))
    key = key_for(_folder_of(src))
    conn = connect(src)
    try:
        if is_plain_file(src):
            raise RuntimeError("the database is not encrypted yet; refusing to write a plain backup")
        conn.execute(f"ATTACH DATABASE {_sql_str(str(dest))} AS bk KEY \"x'{key.hex()}'\"")
        conn.execute("SELECT sqlcipher_export('bk')")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        conn.execute(f"PRAGMA bk.user_version = {int(version)}")
        conn.commit()
        conn.execute("DETACH DATABASE bk")
    finally:
        conn.close()


def security_status(data_folder: Path | str | None = None) -> dict[str, Any]:
    """What the Security box shows: is the database / are the backups encrypted, does the key file exist."""
    if data_folder:
        data = Path(data_folder)
        db_path = DB_PATH if DB_PATH and _folder_of(DB_PATH) == data.resolve() else data / "reachout.db"
    else:
        db_path = DB_PATH if DB_PATH else None
        data = _folder_of(db_path) if db_path else None
    data, backups = _backups_folder(data)
    if db_path is None:
        db_path = data / "reachout.db"
    files = sorted(backups.glob("*.db")) if backups.is_dir() else []
    return {
        "db_encrypted": db_path.exists() and db_path.stat().st_size > 0 and not is_plain_file(db_path),
        "backups_total": len(files),
        "backups_encrypted": sum(1 for p in files if not is_plain_file(p)),
        "key_file": (data / KEY_FILE).exists(),
    }


def recovery_key() -> str:
    """The database key as 13 groups of 4 (upper-case base32, no padding), for the user to write down."""
    if DB_PATH is None:
        raise RuntimeError("store.DB_PATH is not set")
    return format_recovery_key(key_for(_folder_of(DB_PATH)))


def format_recovery_key(key: bytes) -> str:
    text = base64.b32encode(key).decode("ascii").rstrip("=")
    return "-".join(text[i:i + 4] for i in range(0, len(text), 4))


def parse_recovery_key(text: str) -> bytes:
    """Back from what ``recovery_key`` shows (spaces, dashes and case do not matter). Raises ValueError."""
    clean = "".join(ch for ch in (text or "").upper() if ch.isalnum())
    try:
        raw = base64.b32decode(clean + "=" * (-len(clean) % 8))
    except Exception as exc:
        raise ValueError("that is not a valid recovery key") from exc
    if len(raw) != 32:
        raise ValueError("that is not a valid recovery key (wrong length)")
    return raw


def _start_backup_encryption(db_path: Path) -> None:
    """Encrypt old plain backups in the background (about 30 files; each takes a moment)."""
    if not _plain_backups(_backups_folder(_folder_of(db_path))[1]):
        return

    def work() -> None:
        try:
            done, total = encrypt_backups(_folder_of(db_path))
            _log.info("backups encrypted: %s of %s", done, total)
        except Exception as exc:
            _log.error("backup encryption stopped: %s", exc)

    threading.Thread(target=work, name="backup-encryption", daemon=True).start()
