"""Mailboxes: ramp, limits, picking, the sender's per-mailbox email path and the database migration (no network)."""

import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from reachout import config, mailboxes, sender, store
from reachout.mailer import MailAuthError, MailNotSent
from reachout.mailboxes import MailboxError

TODAY = config.now_ist().date()
OLD_START = (TODAY - timedelta(days=40)).isoformat()  # warmed up: ramp is at 20 a day or more


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "reachout.db"
    store.init(path)
    return path


@pytest.fixture
def conn(db_path: Path):
    connection = store.connect(db_path)
    yield connection
    connection.close()


def _mb(conn, n: int = 1, **extra) -> int:
    data = {"label": f"M{n}", "from_email": f"m{n}@example.com", "smtp_host": "smtp.example.com",
            "smtp_password": "pw", "warmup_start": OLD_START, **extra}
    return mailboxes.save(conn, data)


def _lead(conn, n: int, **extra) -> int:
    now = config.iso()
    cur = conn.execute(
        "INSERT INTO leads (source, name, email, stage, created_at, updated_at) VALUES ('t', ?, ?, 'approved', ?, ?)",
        (f"Biz {n}", f"biz{n}@example.org", now, now))
    conn.commit()
    return int(cur.lastrowid or 0)


def _msg(conn, lead_id: int, kind: str = "first", status: str = "approved", mailbox_id: int | None = None,
         ref: str = "") -> int:
    now = config.iso()
    cur = conn.execute(
        "INSERT INTO messages (lead_id, kind, channel, subject, body, source, status, provider_ref, mailbox_id, "
        "created_at, approved_at, sending_at, sent_at) VALUES (?, ?, 'email', 'Hello', 'Body', 'test', ?, ?, ?, ?, ?, "
        "?, ?)", (lead_id, kind, status, ref, mailbox_id, now, now,
                  now if status in ("sent", "check_manually", "sending") else None,
                  now if status == "sent" else None))
    conn.commit()
    return int(cur.lastrowid or 0)


def _cfg(**extra) -> dict[str, Any]:
    cfg = {**config.DEFAULTS, "test_mode": False, "sending_enabled": True, **extra}
    cfg["caps"] = {"whatsapp": 50, "email": 25, **extra.get("caps", {})}
    return cfg


@pytest.fixture
def snd(tmp_path: Path, db_path: Path, monkeypatch):
    s = sender.Sender(config.Settings(tmp_path / "settings.json"))
    calls: list[dict[str, Any]] = []

    def fake_send(smtp, sender_info, to, subject, body, *, in_reply_to="", **kw):
        calls.append({"smtp": smtp, "to": to, "in_reply_to": in_reply_to})
        return f"<ref{len(calls)}@example.com>"

    monkeypatch.setattr(sender, "send_mail", fake_send)
    s.calls = calls  # type: ignore[attr-defined]
    return s


def _status(conn, msg_id: int) -> sqlite3.Row:
    return conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()


# ------------------------------------------------------------------------------------------------ ramp
def test_ramp_math():
    mb = {"role": "outreach", "warmup_start": "2026-01-01", "daily_max": 30, "warmup_daily_max": 15}
    start = date(2026, 1, 1)

    def cap(day: int) -> int:
        return mailboxes.outreach_cap(mb, start + timedelta(days=day - 1))

    assert [cap(d) for d in (1, 14, 15, 21, 22, 28, 29, 35, 36, 42, 43)] == [0, 0, 5, 5, 10, 10, 15, 15, 20, 20, 25]
    assert cap(200) == 30  # never above daily_max
    assert mailboxes.outreach_cap({**mb, "role": "warmup_partner"}, start + timedelta(days=60)) == 0
    assert mailboxes.warmup_cap(mb, start - timedelta(days=1)) == 0
    assert [mailboxes.warmup_cap(mb, start + timedelta(days=d)) for d in (0, 1, 4, 20)] == [2, 4, 10, 15]
    assert mailboxes.warmup_day(mb, start) == 1 and mailboxes.warmup_day(mb, start - timedelta(days=2)) == -1
    assert mailboxes.outreach_start(mb) == date(2026, 1, 15)


# ------------------------------------------------------------------------------------------------ save / delete
def test_save_limits_password_and_imap(conn):
    first = _mb(conn, 1, smtp_host="smtp.zoho.in", imap_enabled=1)
    row = mailboxes.get(conn, first)
    assert row["imap_host"] == "imap.zoho.in" and row["smtp_user"] == "m1@example.com"
    shown = mailboxes.public(row)["smtp_password"]
    assert shown.startswith("set ") and "pw" not in shown.replace("set ", "")[:-2] or shown.endswith("pw")
    mailboxes.save(conn, {"id": first, "smtp_password": shown, "label": "Renamed"})  # masked: keeps the password
    assert mailboxes.get(conn, first)["smtp_password"] == "pw"
    mailboxes.save(conn, {"id": first, "smtp_password": ""})
    assert mailboxes.get(conn, first)["smtp_password"] == "pw"
    mailboxes.save(conn, {"id": first, "smtp_password": "new"})
    assert mailboxes.get(conn, first)["smtp_password"] == "new"
    with pytest.raises(MailboxError):
        mailboxes.save(conn, {"from_email": "nope", "smtp_host": "smtp.x.com"})
    with pytest.raises(MailboxError):
        mailboxes.save(conn, {"from_email": "a@b.com", "smtp_host": ""})
    for n in range(2, 16):
        _mb(conn, n)
    with pytest.raises(MailboxError):
        _mb(conn, 16)
    for n in range(5):
        _mb(conn, 100 + n, role="warmup_partner")
    with pytest.raises(MailboxError):
        _mb(conn, 105, role="warmup_partner")
    assert len(mailboxes.list_all(conn, role="outreach")) == 15
    # a disabled one does not count, so it can be added back only while there is room
    mailboxes.set_state(conn, first, enabled=False)
    _mb(conn, 16)
    with pytest.raises(MailboxError):
        mailboxes.set_state(conn, first, enabled=True)


def test_delete_refused_when_referenced(conn):
    a, b = _mb(conn, 1), _mb(conn, 2)
    _msg(conn, _lead(conn, 1), status="sent", mailbox_id=a)
    with pytest.raises(MailboxError):
        mailboxes.delete(conn, a)
    conn.execute("INSERT INTO warmup_mails (from_mb, to_mb, message_id, sent_at) VALUES (?, 99, '<x>', ?)",
                 (b, config.iso()))
    with pytest.raises(MailboxError):
        mailboxes.delete(conn, b)
    c = _mb(conn, 3)
    mailboxes.delete(conn, c)
    assert mailboxes.get(conn, c) is None


# ------------------------------------------------------------------------------------------------ picking
def test_pick_for_send(conn):
    now = config.now_ist()
    assert mailboxes.pick_for_send(conn, now) is None
    a = _mb(conn, 1)
    assert mailboxes.pick_for_send(conn, now)["id"] == a
    b = _mb(conn, 2)
    _msg(conn, _lead(conn, 1), status="sent", mailbox_id=a)
    assert mailboxes.pick_for_send(conn, now)["id"] == b  # fewest sent today
    assert mailboxes.pick_for_send(conn, now, exclude=frozenset({b}))["id"] == a
    mailboxes.set_state(conn, b, paused_reason="login refused")
    assert mailboxes.pick_for_send(conn, now)["id"] == a
    mailboxes.set_state(conn, a, enabled=False)
    assert mailboxes.pick_for_send(conn, now) is None
    mailboxes.set_state(conn, a, enabled=True)
    mailboxes.set_state(conn, b, paused_reason="")
    _mb(conn, 3, warmup_start=TODAY.isoformat())  # still warming: no outreach
    _mb(conn, 4, role="warmup_partner")
    assert {mailboxes.pick_for_send(conn, now, exclude=frozenset(s))["id"] for s in ({a}, {b})} == {a, b}
    assert mailboxes.pick_for_send(conn, now, exclude=frozenset({a, b})) is None


def test_cap_reached_excludes_mailbox(conn):
    a = _mb(conn, 1, daily_max=5, warmup_start=(TODAY - timedelta(days=15)).isoformat())  # day 16: cap 5
    for i in range(5):
        _msg(conn, _lead(conn, i), status="sent", mailbox_id=a)
    assert mailboxes.sent_today(conn, a, config.now_ist()) == 5
    assert mailboxes.pick_for_send(conn, config.now_ist()) is None


# ------------------------------------------------------------------------------------------------ the sender
def test_unassigned_message_gets_mailbox_and_goes_out(conn, snd):
    a = _mb(conn, 1)
    m = _msg(conn, _lead(conn, 1))
    snd._send_one(dict(_status(conn, m)), "email", _cfg())
    row = _status(conn, m)
    assert row["status"] == "sent" and row["mailbox_id"] == a
    assert snd.calls[0]["smtp"]["from_email"] == "m1@example.com"


def test_no_mailbox_means_no_send_no_crash(conn, snd):
    m = _msg(conn, _lead(conn, 1))
    snd._send_one(dict(_status(conn, m)), "email", _cfg())
    assert _status(conn, m)["status"] == "approved" and not snd.calls


def test_followup_waits_for_its_first_mailbox(conn, snd):
    a, b = _mb(conn, 1), _mb(conn, 2)
    lead = _lead(conn, 1)
    _msg(conn, lead, "first", "sent", mailbox_id=a, ref="<first@example.com>")
    follow = _msg(conn, lead, "follow_up")
    mailboxes.set_state(conn, a, paused_reason="paused")
    snd._send_one(dict(_status(conn, follow)), "email", _cfg())
    assert _status(conn, follow)["status"] == "approved" and not snd.calls  # b must not take it
    mailboxes.set_state(conn, a, paused_reason="")
    snd._send_one(dict(_status(conn, follow)), "email", _cfg())
    row = _status(conn, follow)
    assert row["status"] == "sent" and row["mailbox_id"] == a
    assert snd.calls[0]["in_reply_to"] == "<first@example.com>"
    assert b  # b exists but was never used


def test_tick_rotates_across_mailboxes_and_respects_overall_cap(conn, snd, monkeypatch):
    a, b = _mb(conn, 1), _mb(conn, 2)
    ids = [_msg(conn, _lead(conn, i)) for i in range(4)]
    snd.settings.update({"test_mode": False, "sending_enabled": True, "caps": {"email": 3},
                         "window": {"days": [0, 1, 2, 3, 4, 5, 6], "start": "00:00", "end": "23:59"}})
    monkeypatch.setattr(sender, "now_ist", lambda: config.now_ist().replace(hour=12, minute=0))
    monkeypatch.setattr(sender, "_keep_awake", lambda on: None)
    snd._tick()
    sent = [r for r in conn.execute("SELECT mailbox_id FROM messages WHERE status = 'sent' ORDER BY id")]
    assert sorted(r["mailbox_id"] for r in sent) == [a, b]  # one each this tick (gaps are per mailbox)
    assert set(snd.snapshot()["mb_next_due"]) == {str(a), str(b)}
    snd._tick()  # both are in their gap now
    assert len(snd.calls) == 2
    snd._mb_due.clear()
    snd._tick()
    assert len(snd.calls) == 3  # caps.email = 3 for all mailboxes together
    snd._mb_due.clear()
    snd._tick()
    assert len(snd.calls) == 3 and len(ids) == 4


def test_auth_error_pauses_only_that_mailbox(conn, snd, monkeypatch):
    a, b = _mb(conn, 1), _mb(conn, 2)
    m = _msg(conn, _lead(conn, 1), mailbox_id=a)

    def refuse(*args, **kwargs):
        raise MailAuthError("SMTP login refused: 535")

    monkeypatch.setattr(sender, "send_mail", refuse)
    snd._send_one(dict(_status(conn, m)), "email", _cfg())
    assert _status(conn, m)["status"] == "approved"
    assert mailboxes.get(conn, a)["paused_reason"] and mailboxes.get(conn, b)["paused_reason"] == ""
    assert snd.snapshot()["paused"]["email"] == ""
    assert conn.execute("SELECT COUNT(*) FROM log WHERE msg LIKE '%paused%'").fetchone()[0] == 1


def test_three_failures_pause_one_mailbox(conn, snd, monkeypatch):
    a, b = _mb(conn, 1), _mb(conn, 2)

    def fail(*args, **kwargs):
        raise MailNotSent("could not connect")

    monkeypatch.setattr(sender, "send_mail", fail)
    for i in range(3):
        m = _msg(conn, _lead(conn, i), mailbox_id=a)
        snd._send_one(dict(_status(conn, m)), "email", _cfg())
    assert mailboxes.get(conn, a)["paused_reason"] and mailboxes.get(conn, b)["paused_reason"] == ""


# ------------------------------------------------------------------------------------------------ migration
def test_migrate_from_settings(tmp_path, conn):
    settings = config.Settings(tmp_path / "settings.json")
    assert mailboxes.migrate_from_settings(settings) is None  # no smtp host yet
    settings.update({"sender": {"name": "Asha"}, "smtp": {"host": "smtp.zoho.in", "user": "asha@x.in",
                                                          "password": "secret", "from_email": "asha@x.in"}})
    old = _msg(conn, _lead(conn, 1), status="sent")
    mid = mailboxes.migrate_from_settings(settings)
    assert mid is not None
    mb = mailboxes.get(conn, mid)
    assert mb["imap_host"] == "" and mb["imap_enabled"] == 0 and mb["from_name"] == "Asha" and mb["smtp_password"] == "secret"
    assert _status(conn, old)["mailbox_id"] == mid
    assert mailboxes.migrate_from_settings(settings) is None
    assert len(mailboxes.list_all(conn)) == 1
    assert settings.load()["smtp"]["host"] == "smtp.zoho.in"  # kept


# ------------------------------------------------------------------------------------------------ schema migration
def test_db_migration_on_old_database_is_idempotent(tmp_path):
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    raw.executescript(store.SCHEMA.split("CREATE TABLE IF NOT EXISTS mailboxes")[0])  # the tables of the old release
    raw.execute("INSERT INTO leads (source, name, stage, created_at, updated_at) VALUES ('x', 'Old', 'ready', 'a', 'a')")
    raw.commit()
    raw.close()
    store.init(path)
    store.init(path)  # twice
    conn = store.connect(path)
    try:
        lead_cols = {r[1] for r in conn.execute("PRAGMA table_info(leads)")}
        msg_cols = {r[1] for r in conn.execute("PRAGMA table_info(messages)")}
        assert {"email_status", "reply_snippet", "reply_at"} <= lead_cols and "mailbox_id" in msg_cols
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"mailboxes", "warmup_mails"} <= tables
        row = conn.execute("SELECT name, email_status, reply_snippet, reply_at FROM leads").fetchone()
        assert tuple(row) == ("Old", "", "", None)
    finally:
        conn.close()


# ------------------------------------------------------------------------------------------------ review fixes
def test_migrated_mailbox_warms_up_first(tmp_path, conn):
    """The user's outreach domain is new (2026-11-20): mailbox 1 warms up 14 days before outreach (plan decision)."""
    settings = config.Settings(tmp_path / "settings.json")
    settings.update({"smtp": {"host": "smtp.zoho.in", "user": "asha@x.in", "password": "s", "from_email": "asha@x.in"}})
    mid = mailboxes.migrate_from_settings(settings)
    mb = mailboxes.get(conn, mid)
    assert mb["warmup_start"] == TODAY.isoformat()
    assert mailboxes.outreach_cap(mb, TODAY) == 0 and mailboxes.warmup_cap(mb, TODAY) == 2
    assert mailboxes.outreach_cap(mb, TODAY + timedelta(days=14)) == 5


def test_port_zero_is_refused(conn):
    with pytest.raises(MailboxError):
        _mb(conn, 1, smtp_port=0)


def _tick_env(snd, monkeypatch, **cfg):
    snd.settings.update({"sending_enabled": True, "caps": {"email": 25},
                         "window": {"days": [0, 1, 2, 3, 4, 5, 6], "start": "00:00", "end": "23:59"}, **cfg})
    monkeypatch.setattr(sender, "now_ist", lambda: config.now_ist().replace(hour=12, minute=0))
    monkeypatch.setattr(sender, "_keep_awake", lambda on: None)


def test_test_mode_sends_from_a_mailbox_that_is_still_warming_up(conn, snd, monkeypatch):
    _mb(conn, 1, warmup_start=TODAY.isoformat())
    lead = _lead(conn, 1)
    conn.execute("UPDATE leads SET is_test = 1, email = 'me@example.com' WHERE id = ?", (lead,))
    m = _msg(conn, lead)
    conn.commit()
    _tick_env(snd, monkeypatch, test_mode=True, test_email="me@example.com")
    snd._tick()
    assert _status(conn, m)["status"] == "sent"


def test_warming_up_mailbox_is_explained_in_the_log(conn, snd, monkeypatch):
    _mb(conn, 1, warmup_start=TODAY.isoformat())
    _msg(conn, _lead(conn, 1))
    _tick_env(snd, monkeypatch, test_mode=False)
    snd._tick()
    assert conn.execute("SELECT COUNT(*) FROM log WHERE msg LIKE '%still warming up%'").fetchone()[0] == 1


def test_resumed_mailbox_starts_with_a_clean_failure_count(conn, snd, monkeypatch):
    a = _mb(conn, 1)
    _tick_env(snd, monkeypatch, test_mode=False)
    snd._mb_fails[a] = 3
    mailboxes.set_state(conn, a, paused_reason="3 problems in a row")
    snd._tick()
    mailboxes.set_state(conn, a, paused_reason="")
    snd._tick()
    assert snd._mb_fails.get(a, 0) == 0


def test_retried_message_is_not_pinned_to_the_mailbox_that_failed(conn, snd, monkeypatch):
    a, b = _mb(conn, 1), _mb(conn, 2)
    m = _msg(conn, _lead(conn, 1))

    def refuse(*args, **kwargs):
        raise MailAuthError("SMTP login refused: 535")

    monkeypatch.setattr(sender, "send_mail", refuse)
    snd._send_one(dict(_status(conn, m)), "email", _cfg())
    row = _status(conn, m)
    assert row["status"] == "approved" and row["mailbox_id"] is None
    mailboxes.set_state(conn, a, paused_reason="login refused")
    monkeypatch.setattr(sender, "send_mail", lambda *a, **k: "<ok@example.com>")
    snd._send_one(dict(_status(conn, m)), "email", _cfg())
    assert _status(conn, m)["mailbox_id"] == b


def test_unclear_results_pause_the_mailbox_after_three(conn, snd, monkeypatch):
    a = _mb(conn, 1)

    def unclear(*args, **kwargs):
        raise sender.MailUncertain("connection dropped after DATA")

    monkeypatch.setattr(sender, "send_mail", unclear)
    for i in range(3):
        snd._send_one(dict(_status(conn, _msg(conn, _lead(conn, i)))), "email", _cfg())
    assert mailboxes.get(conn, a)["paused_reason"]


# ------------------------------------------------------------------------------------------------ inbox reading optional
def test_imap_off_keeps_host_and_public_shows_flag(conn):
    a = _mb(conn, 1)
    row = mailboxes.get(conn, a)
    assert row["imap_enabled"] == 0 and row["imap_host"] == "" and mailboxes.public(row)["imap_enabled"] == 0
    mailboxes.save(conn, {"id": a, "imap_host": "imap.custom.example"})
    mailboxes.save(conn, {"id": a, "imap_enabled": "on"})
    assert mailboxes.get(conn, a)["imap_enabled"] == 1
    mailboxes.save(conn, {"id": a, "imap_enabled": 0})
    row = mailboxes.get(conn, a)
    assert row["imap_enabled"] == 0 and row["imap_host"] == "imap.custom.example"
    b = _mb(conn, 2, smtp_host="smtp.zoho.in", imap_enabled=True)
    assert mailboxes.get(conn, b)["imap_host"] == "imap.zoho.in"


def test_presets_carry_imap_enabled():
    assert [mailboxes.PRESETS[k]["imap_enabled"] for k in ("zoho_in", "hostinger", "gmail", "custom")] == [0, 0, 1, 0]


def test_migration_clears_old_imap_errors_once(tmp_path):
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    raw.executescript(store.SCHEMA)
    raw.execute("ALTER TABLE mailboxes DROP COLUMN imap_enabled") if "imap_enabled" in store.SCHEMA else None
    raw.execute("INSERT INTO mailboxes (from_email, warmup_start, imap_status, created_at) "
                "VALUES ('a@x.com', '2026-01-01', 'IMAP problem: nope', 'a')")
    raw.commit()
    raw.close()
    store.init(path)
    conn = store.connect(path)
    try:
        assert conn.execute("SELECT imap_status, imap_enabled FROM mailboxes").fetchone()[:] == ("", 0)
        conn.execute("UPDATE mailboxes SET imap_status = 'IMAP problem: again'")
        conn.commit()
    finally:
        conn.close()
    store.init(path)  # the column exists now: nothing is cleared a second time
    conn = store.connect(path)
    try:
        assert conn.execute("SELECT imap_status FROM mailboxes").fetchone()[0] == "IMAP problem: again"
    finally:
        conn.close()


def test_imap_status_cleared_when_reading_settings_change(conn):
    mb_id = mailboxes.save(conn, {"from_email": "a@b.com", "smtp_host": "smtp.b.com", "smtp_password": "pw123456",
                                  "imap_enabled": 1, "imap_host": "imap.b.com"})
    conn.execute("UPDATE mailboxes SET imap_status = 'ok, checked 10:00' WHERE id = ?", (mb_id,))
    conn.commit()
    mailboxes.save(conn, {"id": mb_id, "label": "renamed"})
    assert mailboxes.get(conn, mb_id)["imap_status"] == "ok, checked 10:00"
    mailboxes.save(conn, {"id": mb_id, "smtp_password": "newpass99"})
    assert mailboxes.get(conn, mb_id)["imap_status"] == ""
    conn.execute("UPDATE mailboxes SET imap_status = 'ok' WHERE id = ?", (mb_id,))
    conn.commit()
    mailboxes.save(conn, {"id": mb_id, "imap_enabled": 0})
    assert mailboxes.get(conn, mb_id)["imap_status"] == ""
