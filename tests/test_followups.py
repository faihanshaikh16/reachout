"""Follow-up on the other channel and the 'Email only Gmail / Yahoo-type addresses' option (no network, no sends)."""

import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from reachout import config, importers, mailboxes, sender, store, writer
from reachout.contacts import is_free_mail
from reachout.whatsapp import WaResult

TODAY = config.now_ist().date()
OLD_START = (TODAY - timedelta(days=40)).isoformat()  # past the 14-day warm-up
NEW_START = TODAY.isoformat()  # still warming up
SENDER = {"name": "Asha", "business": "CareWeb", "city": "Pune", "address": "1 MG Road, Pune 411001",
          "phone": "+91 90000 00000", "email": "asha@careweb.example", "website": "https://careweb.example"}
FINDING = {"code": "no_https_redirect", "severity": "medium", "title": "Website still opens without the padlock",
           "evidence": "http://sunrise.example/ answered 200", "needs_manual_check": False, "fix_hint": "",
           "owner_message": "Your website still opens without the padlock. Visitors see 'Not secure' in the browser."}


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


@pytest.fixture
def snd(tmp_path: Path, db_path: Path, monkeypatch):
    s = sender.Sender(config.Settings(tmp_path / "settings.json"))
    calls: list[dict[str, Any]] = []

    def fake_send(smtp, sender_info, to, subject, body, *, in_reply_to="", **kw):
        calls.append({"to": to, "subject": subject, "in_reply_to": in_reply_to})
        return f"<ref{len(calls)}@example.com>"

    monkeypatch.setattr(sender, "send_mail", fake_send)
    s.calls = calls  # type: ignore[attr-defined]
    return s


def _settings(**channels: Any) -> dict[str, Any]:
    return {"sender": SENDER, "gemini": {"api_key": "", "model": "test-model"},
            "channels": {"whatsapp": True, "email": True, "prefer": "whatsapp", **channels}}


def _lead(conn, *, email: str = "owner@gmail.com", no_site: bool = False, **extra) -> int:
    lead = {"source": "test", "name": "Sunrise School", "category": "school", "city": "Pune",
            "website": "" if no_site else "http://sunrise.example", "host": "" if no_site else "sunrise.example",
            "phone_raw": "+91 98000 26600", "phone_e164": "+919800026600", "phone_type": "mobile", "email": email,
            "findings": None if no_site else [FINDING], "language": "en", "stage": "contacted", **extra}
    lead_id = importers._insert(conn, lead)
    conn.commit()
    return lead_id


def _sent_first(conn, lead_id: int, channel: str = "whatsapp", code: str = "no_https_redirect") -> int:
    now = config.iso()
    cur = conn.execute(
        "INSERT INTO messages (lead_id, kind, channel, language, angle, finding_code, subject, body, source, status, "
        "created_at, sent_at) VALUES (?, 'first', ?, 'en', 'template', ?, ?, 'Hi Sunrise team, ...', 'template', "
        "'sent', ?, ?)", (lead_id, channel, code, "Your site" if channel == "email" else "", now, now))
    conn.commit()
    return int(cur.lastrowid or 0)


def _mailbox(conn, start: str = OLD_START, **extra) -> int:
    return mailboxes.save(conn, {"label": "M1", "from_email": "m1@example.com", "smtp_host": "smtp.example.com",
                                 "smtp_password": "pw", "warmup_start": start, **extra})


def _followup(conn, lead_id: int, settings: dict[str, Any]) -> dict[str, Any]:
    return dict(store.get_message(conn, writer.draft_followup(conn, lead_id, settings)))


def _channel(conn, lead_id: int, first_id: int, settings: dict[str, Any]) -> tuple[str, str]:
    return writer.followup_channel(conn, store.get_lead(conn, lead_id), store.get_message(conn, first_id), settings)


# ------------------------------------------------------------------------------------------------ helpers
@pytest.mark.parametrize(("email", "expected"), [
    ("a@gmail.com", True), ("a@yahoo.co.in", True), ("A@GMAIL.COM", True), ("a@Yahoo.In", True),
    ("info@sunrise.example", False), ("", False), ("not-an-email", False), ("a@gmail.com.example", False),
])
def test_is_free_mail(email, expected):
    assert is_free_mail(email) is expected


def test_outreach_ready(conn):
    assert not mailboxes.outreach_ready(conn, TODAY)
    mb = _mailbox(conn, NEW_START)
    assert not mailboxes.outreach_ready(conn, TODAY)  # still warming up
    assert mailboxes.outreach_ready(conn, TODAY, test_mode=True)
    assert mailboxes.outreach_ready(conn, TODAY + timedelta(days=20))
    mailboxes.set_state(conn, mb, enabled=False)
    assert not mailboxes.outreach_ready(conn, TODAY + timedelta(days=20), test_mode=True)


def test_outreach_ready_ignores_paused_and_other_roles(conn):
    mb = _mailbox(conn)
    assert mailboxes.outreach_ready(conn, TODAY)
    mailboxes.set_state(conn, mb, paused_reason="login refused")
    assert not mailboxes.outreach_ready(conn, TODAY)
    _mailbox(conn, role="warmup_partner", from_email="p@example.com")
    assert not mailboxes.outreach_ready(conn, TODAY)


def test_email_usable_and_pick_channel():
    gmail = {"email": "o@gmail.com", "phone_e164": "", "is_test": 0}
    biz = {"email": "info@sunrise.example", "phone_e164": "", "is_test": 0}
    bounced = {**gmail, "email_status": "bounced"}
    test_lead = {**biz, "is_test": 1}
    off, on = _settings(), _settings(email_personal_only=True)
    assert writer.email_usable(biz, off) and writer.email_usable(gmail, on)
    assert not writer.email_usable(biz, on) and not writer.email_usable(bounced, off)
    assert not writer.email_usable({"email": ""}, off)
    assert writer.email_usable(test_lead, on)  # test leads are exempt
    assert writer.pick_channel(biz, off) == "email" and writer.pick_channel(biz, on) is None
    assert writer.pick_channel(gmail, on) == "email" and writer.pick_channel(test_lead, on) == "email"
    assert writer.pick_channel(bounced, off) is None


def test_draft_first_explains_a_refused_business_address(conn):
    lead_id = _lead(conn, email="info@sunrise.example", phone_e164="", phone_raw="")
    with pytest.raises(writer.DraftError) as refused:
        writer.draft_first(conn, lead_id, _settings(email_personal_only=True))
    assert str(refused.value).startswith("no usable contact for the enabled channels (")
    assert "business-domain" in str(refused.value)
    other = _lead(conn, email="", phone_e164="", phone_raw="")
    with pytest.raises(writer.DraftError) as bare:
        writer.draft_first(conn, other, _settings())
    assert str(bare.value) == "no usable contact for the enabled channels"


# ------------------------------------------------------------------------------------------------ drafting
def test_whatsapp_first_gets_an_email_followup_when_a_mailbox_is_ready(conn):
    _mailbox(conn)
    lead_id = _lead(conn)
    first = _sent_first(conn, lead_id)
    assert _channel(conn, lead_id, first, _settings()) == ("email", "")
    msg = _followup(conn, lead_id, _settings())
    assert msg["channel"] == "email" and msg["kind"] == "follow_up" and msg["source"] == "template"
    assert msg["subject"] == "A quick check of sunrise.example" and "Re:" not in msg["subject"]
    assert msg["body"].startswith("Hello ")
    assert "WhatsApp message to your number" in msg["body"] and "free one-page report" in msg["body"]
    assert "this is my only email about it" in msg["body"]
    assert msg["body"].rstrip().endswith('Reply "stop" and we won\'t write again.')
    assert "Asha, CareWeb, Pune" in msg["body"] and msg["language"] == "en"


def test_no_website_whatsapp_first_gets_the_sample_email(conn):
    _mailbox(conn)
    lead_id = _lead(conn, no_site=True)
    _sent_first(conn, lead_id, code=writer.NO_SITE_CODE)
    msg = _followup(conn, lead_id, _settings())
    assert msg["channel"] == "email" and "Re:" not in msg["subject"]
    assert msg["subject"].startswith("A simple website for ")
    assert "about a simple website for you" in msg["body"] and "free sample" in msg["body"]
    assert "WhatsApp message" in msg["body"] and 'Reply "stop"' in msg["body"]


@pytest.mark.parametrize(("channels", "mailbox", "email", "extra", "note"), [
    ({}, False, "o@gmail.com", {}, "email not ready: no Outreach mailbox past warm-up"),
    ({"followup_other": False}, True, "o@gmail.com", {}, ""),
    ({"email_personal_only": True}, True, "info@sunrise.example", {}, "business-domain address"),
    ({"email": False}, True, "o@gmail.com", {}, "email is switched off in Settings"),
    ({}, True, "o@gmail.com", {"email_status": "bounced"}, "email bounced"),
    ({}, True, "", {}, ""),
])
def test_followup_stays_on_whatsapp_with_the_old_text(conn, channels, mailbox, email, extra, note):
    if mailbox:
        _mailbox(conn)
    lead_id = _lead(conn, email=email, **extra)
    first = _sent_first(conn, lead_id)
    settings = _settings(**channels)
    assert _channel(conn, lead_id, first, settings) == ("whatsapp", note)
    msg = _followup(conn, lead_id, settings)
    assert msg["channel"] == "whatsapp" and msg["subject"] == ""
    assert msg["body"].startswith("Hi") and "Asha from CareWeb here again" in msg["body"]
    assert "free one-page note about your website. If not, no problem - I won't message again." in msg["body"]


def test_old_settings_without_the_new_keys_still_work(conn):
    _mailbox(conn)
    lead_id = _lead(conn)
    first = _sent_first(conn, lead_id)
    settings = _settings()
    assert "followup_other" not in settings["channels"] and "email_personal_only" not in settings["channels"]
    assert _channel(conn, lead_id, first, settings)[0] == "email"  # a missing switch counts as on
    assert config.DEFAULTS["channels"]["email_personal_only"] is False
    assert config.DEFAULTS["channels"]["followup_other"] is True


def test_email_first_still_gets_the_re_followup(conn):
    _mailbox(conn)
    lead_id = _lead(conn)
    first = _sent_first(conn, lead_id, channel="email")
    assert _channel(conn, lead_id, first, _settings()) == ("email", "")
    msg = _followup(conn, lead_id, _settings())
    assert msg["channel"] == "email" and msg["subject"] == "Re: Your site"
    assert "Just following up on my note about sunrise.example" in msg["body"]


# ------------------------------------------------------------------------------------------------ sending
def _approved_followup(conn, lead_id: int) -> int:
    msg_id = writer.draft_followup(conn, lead_id, _settings())
    conn.execute("UPDATE messages SET status = 'approved', approved_at = ? WHERE id = ?", (config.iso(), msg_id))
    conn.commit()
    return msg_id


def _row(conn, msg_id: int) -> sqlite3.Row:
    return conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()


def _cfg(personal_only: bool) -> dict[str, Any]:
    return {**config.DEFAULTS, "test_mode": False, "sending_enabled": True,
            "channels": {**config.DEFAULTS["channels"], "email_personal_only": personal_only}}


def test_cross_channel_email_followup_sends_without_in_reply_to(conn, snd):
    _mailbox(conn)
    lead_id = _lead(conn)
    _sent_first(conn, lead_id)
    msg_id = _approved_followup(conn, lead_id)
    snd._send_one(dict(_row(conn, msg_id)), "email", _cfg(False))
    assert len(snd.calls) == 1 and snd.calls[0]["to"] == "owner@gmail.com" and snd.calls[0]["in_reply_to"] == ""
    assert _row(conn, msg_id)["status"] == "sent" and _row(conn, msg_id)["mailbox_id"]
    assert store.get_lead(conn, lead_id)["stage"] == "followed_up"


def test_business_address_email_is_failed_not_sent_when_the_option_is_on(conn, snd):
    mb = _mailbox(conn)
    lead_id = _lead(conn, email="info@sunrise.example")
    _sent_first(conn, lead_id)
    msg_id = _approved_followup(conn, lead_id)
    snd._send_one(dict(_row(conn, msg_id)), "email", _cfg(True))
    row = _row(conn, msg_id)
    assert row["status"] == "failed" and "business-domain address" in row["detail"]
    assert snd.calls == [] and row["mailbox_id"] is None
    assert mailboxes.sent_today(conn, mb, config.now_ist()) == 0
    # the same message goes out once the option is off
    conn.execute("UPDATE messages SET status = 'approved' WHERE id = ?", (msg_id,))
    conn.commit()
    snd._send_one(dict(_row(conn, msg_id)), "email", _cfg(False))
    assert len(snd.calls) == 1


def _not_on_wa(conn, snd, lead_id: int, personal_only: bool) -> sqlite3.Row:
    first = _sent_first(conn, lead_id)
    conn.execute("UPDATE messages SET status = 'sending' WHERE id = ?", (first,))
    conn.commit()
    snd.settings.update({"channels": {"email_personal_only": personal_only}})
    snd._finish_wa(dict(_row(conn, first)), store.get_lead(conn, lead_id), WaResult("not_on_wa", "not on WhatsApp"))
    return store.get_lead(conn, lead_id)


def test_not_on_whatsapp_goes_to_ready_only_with_a_usable_email(conn, snd):
    biz = _not_on_wa(conn, snd, _lead(conn, email="info@sunrise.example", stage="approved"), True)
    assert biz["stage"] == "skipped" and "business-domain" in biz["skip_reason"]
    gmail = _not_on_wa(conn, snd, _lead(conn, email="o@gmail.com", stage="approved"), True)
    assert gmail["stage"] == "ready"
    plain = _not_on_wa(conn, snd, _lead(conn, email="info@sunrise.example", stage="approved"), False)
    assert plain["stage"] == "ready"
    none = _not_on_wa(conn, snd, _lead(conn, email="", stage="approved"), False)
    assert none["stage"] == "skipped" and none["skip_reason"] == "not on WhatsApp and no email"
