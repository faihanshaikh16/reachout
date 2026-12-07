"""Reply-To: the one Gmail for email replies (header, reply_address, outreach + test email carry it, warm-up never)."""

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from reachout import config, importers, mailboxes, mailer, mailwork, sender, store
from reachout.config import Settings

SENDER = {"name": "Asha", "business": "CareWeb", "city": "Pune"}
SMTP = {"host": "smtp.example.com", "port": 465, "from_email": "m1@example.com", "user": "u", "password": "p"}


def _cfg(on=True, user="Me@Gmail.com", pw="app-pass", **extra) -> dict[str, Any]:
    return {"email_replies": {"on": on}, "jobs": {"alerts": {"imap_user": user, "app_password": pw}}, **extra}


@pytest.fixture
def sent_msgs(monkeypatch) -> list:
    out: list = []

    class FakeSMTP:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def login(self, *a):
            pass

        def send_message(self, msg):
            out.append(msg)

    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeSMTP)
    return out


def test_header_default_is_from_address(sent_msgs):
    mailer.send_mail(SMTP, SENDER, "to@example.com", "s", "b")
    assert sent_msgs[-1]["Reply-To"] == "m1@example.com"
    mailer.send_mail(SMTP, SENDER, "to@example.com", "s", "b", reply_to="")
    assert sent_msgs[-1]["Reply-To"] == "m1@example.com"


def test_header_with_reply_to(sent_msgs):
    mailer.send_mail(SMTP, SENDER, "to@example.com", "s", "b", reply_to="me@gmail.com")
    msg = sent_msgs[-1]
    assert msg["Reply-To"] == "m1@example.com, me@gmail.com" and msg["From"].endswith("<m1@example.com>")
    assert msg["List-Unsubscribe"] == "<mailto:m1@example.com?subject=stop>"  # stop mails stay on the mailbox


def test_reply_address_cases():
    assert mailer.reply_address(_cfg()) == "me@gmail.com"
    assert mailer.reply_address(_cfg(on=False)) == ""
    assert mailer.reply_address(_cfg(pw="")) == ""
    assert mailer.reply_address(_cfg(pw="  ")) == ""
    for bad in ("", "no-at", "a@b", "a b@gmail.com", "a@@gmail.com", "a@gmail.com, b@gmail.com", "<a@gmail.com>",
                "a@gmail.com\nBcc: x@y.com", "@gmail.com", "a@.com"):
        assert mailer.reply_address(_cfg(user=bad)) == "", bad
    assert mailer.reply_address({}) == ""
    assert mailer.reply_address(None) == ""
    assert mailer.reply_address({"email_replies": None, "jobs": None}) == ""
    assert mailer.reply_address({"email_replies": {"on": True}, "jobs": {"alerts": None}}) == ""
    assert mailer.reply_address({"email_replies": {"on": True}, "jobs": {"alerts": {"imap_user": None}}}) == ""


def test_reply_address_accepts_a_settings_object(tmp_path: Path):
    s = Settings(tmp_path / "settings.json")
    assert mailer.reply_address(s) == ""  # default: off
    s.update({"email_replies": {"on": True}, "jobs": {"alerts": {"imap_user": "x@gmail.com", "app_password": "pw"}}})
    assert mailer.reply_address(s) == "x@gmail.com" and mailer.reply_address(s.load()) == "x@gmail.com"


def test_default_setting_is_off():
    assert config.DEFAULTS["email_replies"] == {"on": False}


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    path = tmp_path / "reachout.db"
    store.init(path)
    return path


@pytest.fixture
def conn(db_path):
    c = store.connect(db_path)
    yield c
    c.close()


@pytest.fixture
def snd(tmp_path, db_path, monkeypatch):
    s = sender.Sender(Settings(tmp_path / "settings.json"))
    s.settings.update({"sender": SENDER})
    calls: list[dict[str, Any]] = []

    def fake_send(smtp, sender_info, to, subject, body, **kw):
        calls.append({"to": to, "kw": kw})
        return f"<ref{len(calls)}@example.com>"

    monkeypatch.setattr(sender, "send_mail", fake_send)
    s.calls = calls  # type: ignore[attr-defined]
    return s


def _setup(conn, kind="first") -> dict[str, Any]:
    mailboxes.save(conn, {"label": "M1", "from_email": "m1@example.com", "smtp_host": "smtp.example.com",
                          "smtp_password": "pw", "warmup_start": "2020-01-01"})
    lead = {"source": "test", "name": "Sunrise School", "category": "school", "city": "Pune",
            "website": "http://sunrise.example", "host": "sunrise.example", "phone_raw": "+91 98000 26600",
            "phone_e164": "+919800026600", "phone_type": "mobile", "email": "owner@gmail.com", "findings": None,
            "language": "en", "stage": "approved"}
    lead_id = importers._insert(conn, lead)
    cur = conn.execute(
        "INSERT INTO messages (lead_id, kind, channel, subject, body, source, status, created_at, ai_body, core, "
        "core_final) VALUES (?, ?, 'email', 'Your site', 'Hi there', 'ai', 'approved', ?, 'Hi there', 'hi', 'hi')",
        (lead_id, kind, config.iso()))
    conn.commit()
    return dict(conn.execute("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,)).fetchone())


def test_first_email_sends_with_reply_to(conn, snd):
    msg = _setup(conn)
    snd._send_one(msg, "email", {**config.DEFAULTS, "test_mode": False, "sending_enabled": True, **_cfg()})
    assert snd.calls and snd.calls[0]["kw"]["reply_to"] == "me@gmail.com"


def test_follow_up_sends_with_reply_to(conn, snd):
    first = _setup(conn)
    conn.execute("UPDATE messages SET status = 'sent', provider_ref = '<a@x>' WHERE id = ?", (first["id"],))
    cur = conn.execute(
        "INSERT INTO messages (lead_id, kind, channel, subject, body, source, status, created_at, ai_body, core, "
        "core_final) VALUES (?, 'follow_up', 'email', 's', 'b', 'ai', 'approved', ?, 'b', 'c', 'c')",
        (first["lead_id"], config.iso()))
    conn.commit()
    msg = dict(conn.execute("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,)).fetchone())
    snd._send_one(msg, "email", {**config.DEFAULTS, "test_mode": False, "sending_enabled": True, **_cfg()})
    assert snd.calls[0]["kw"]["reply_to"] == "me@gmail.com" and snd.calls[0]["kw"]["in_reply_to"] == "<a@x>"


def test_outreach_without_setting_has_empty_reply_to(conn, snd):
    msg = _setup(conn)
    snd._send_one(msg, "email", {**config.DEFAULTS, "test_mode": False, "sending_enabled": True})
    assert snd.calls[0]["kw"]["reply_to"] == ""


def test_test_email_carries_reply_to(conn, snd):
    mailboxes.save(conn, {"label": "M1", "from_email": "m1@example.com", "smtp_host": "smtp.example.com",
                          "smtp_password": "pw", "warmup_start": "2020-01-01"})
    snd.settings.update({"test_email": "me@example.com", "email_replies": {"on": True},
                         "jobs": {"alerts": {"imap_user": "g@gmail.com", "app_password": "pw"}}})
    snd._test_email("Self-test.")
    assert snd.calls[0]["kw"]["reply_to"] == "g@gmail.com"


def test_warmup_mail_never_gets_reply_to(tmp_path, sent_msgs):
    store.init(tmp_path / "reachout.db")
    conn = store.connect(tmp_path / "reachout.db")
    a = mailboxes.save(conn, {"label": "A", "from_email": "a@example.com", "smtp_host": "smtp.example.com",
                              "smtp_password": "pw", "role": "outreach", "warmup_start": "2020-01-01"})
    b = mailboxes.save(conn, {"label": "B", "from_email": "b@example.com", "smtp_host": "smtp.example.com",
                              "smtp_password": "pw", "role": "warmup_partner", "warmup_start": "2020-01-01"})
    cfg = {**config.DEFAULTS, **_cfg()}  # the Gmail replies setting is fully on
    ok = mailwork._send_warmup(conn, cfg, mailboxes.get(conn, a), mailboxes.get(conn, b), "S", "B",
                               datetime(2026, 1, 5, 11, 0, tzinfo=config.IST))
    conn.close()
    assert ok and sent_msgs[-1]["Reply-To"] == "a@example.com"


def test_header_dedupes_when_gmail_is_the_sending_mailbox(sent_msgs):
    mailer.send_mail(SMTP, SENDER, "to@example.com", "s", "b", reply_to="M1@Example.com")
    assert sent_msgs[-1]["Reply-To"] == "M1@Example.com"


def test_header_follows_the_sending_mailbox(sent_msgs):
    other = {**SMTP, "from_email": "m2@example.com", "user": "m2@example.com"}
    mailer.send_mail(other, SENDER, "to@example.com", "s", "b", reply_to="me@gmail.com")
    assert sent_msgs[-1]["Reply-To"] == "m2@example.com, me@gmail.com"
