"""'Email bounced' endpoint + font whitelist through the App methods (temp DB, no network, no real sends)."""

import queue
import types
from datetime import timedelta
from pathlib import Path

import pytest

from reachout import importers, server, store, writer
from reachout.config import Settings, iso, now_ist

_n = {"i": 0}


class FakeSender:
    def snapshot(self) -> dict:
        return {"mb_next_due": {}}


@pytest.fixture
def app(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    store.init(tmp_path / "reachout.db")
    a = server.App(Settings(tmp_path / "settings.json"), FakeSender(),
                   types.SimpleNamespace(jobs=queue.Queue(), current=""), "tok", 1, None)
    a.settings.update({"sender": {"name": "Asha", "business": "CareWeb", "city": "Pune"}})
    return a


def _lead(stage: str = "contacted", phone: bool = True, **extra) -> int:
    _n["i"] += 1
    with store.db() as conn, conn:
        lid = importers._insert(conn, {
            "source": "test", "name": f"Biz {_n['i']}", "category": "school", "city": "Pune", "website": "", "host": "",
            "phone_raw": "+91 98000 26600" if phone else "",
            "phone_e164": f"+9198000{_n['i']:05d}0" if phone else "", "phone_type": "mobile" if phone else "",
            "email": f"biz{_n['i']}@gmail.com", "findings": [], "language": "en", "stage": stage})
        for col, val in extra.items():
            conn.execute(f"UPDATE leads SET {col} = ? WHERE id = ?", (val, lid))
        return lid


def _msg(lead_id: int, status: str = "sent", kind: str = "first", channel: str = "email", mailbox_id=None,
         sent_at: str | None = None) -> int:
    with store.db() as conn, conn:
        return conn.execute(
            "INSERT INTO messages (lead_id, kind, channel, subject, body, source, status, created_at, sent_at, mailbox_id) "
            "VALUES (?, ?, ?, 's', 'Hi there', 'ai', ?, 'now', ?, ?)",
            (lead_id, kind, channel, status, sent_at or (iso() if status == "sent" else None), mailbox_id)).lastrowid


def _q(sql: str, *args):
    with store.db() as conn:
        return conn.execute(sql, args).fetchone()


def _bounce(app, lid, flag=True):
    return app.lead_action({"bounced": flag}, str(lid), "email_bounced")


def _mailbox(label="m1") -> int:
    with store.db() as conn:
        from reachout import mailboxes
        return mailboxes.save(conn, {"label": label, "from_email": f"{label}@example.invalid",
                                     "smtp_host": "smtp.invalid", "smtp_password": "x"})


def test_fonts_whitelisted_and_traversal_is_not():
    assert server._STATIC_FILES["fonts/plusjakarta.woff2"] == "font/woff2"
    assert server._STATIC_FILES["fonts/dmsans.woff2"] == "font/woff2"
    assert "fonts/../server.py" not in server._STATIC_FILES
    assert "../server.py" not in server._STATIC_FILES


def test_first_email_bounce_with_phone_goes_back_to_ready(app):
    lid = _lead()
    sent = _msg(lid)
    draft = _msg(lid, "draft", "follow_up")
    approved = _msg(lid, "approved", "follow_up")
    wa_draft = _msg(lid, "draft", "first", "whatsapp")
    out = _bounce(app, lid)
    assert out == {"ok": True, "stage": "ready", "email_status": "bounced", "paused_mailbox": None}
    assert _q("SELECT status FROM messages WHERE id = ?", sent)[0] == "bounced"
    assert _q("SELECT status, detail FROM messages WHERE id = ?", draft)[:] == ("rejected", "email bounced")
    assert _q("SELECT status FROM messages WHERE id = ?", approved)[0] == "rejected"
    assert _q("SELECT status FROM messages WHERE id = ?", wa_draft)[0] == "draft"  # WhatsApp message untouched
    assert _q("SELECT COUNT(*) FROM dnc")[0] == 0
    lead = _q("SELECT email_status FROM leads WHERE id = ?", lid)
    assert lead[0] == "bounced"
    with store.db() as conn:
        assert not writer.email_usable(store.get_lead(conn, lid), app.settings.load())
        assert "Email bounced" in conn.execute("SELECT msg FROM log ORDER BY id DESC LIMIT 1").fetchone()[0]


def test_first_email_bounce_without_phone_is_skipped(app):
    lid = _lead(phone=False)
    _msg(lid)
    out = _bounce(app, lid)
    assert out["stage"] == "skipped"
    assert _q("SELECT skip_reason FROM leads WHERE id = ?", lid)[0] == "email bounced"
    assert _q("SELECT COUNT(*) FROM dnc")[0] == 0


def test_first_email_bounce_not_on_whatsapp_or_channel_off_is_skipped(app):
    lid = _lead(wa_status="not_on_wa")
    _msg(lid)
    assert _bounce(app, lid)["stage"] == "skipped"
    app.settings.update({"channels": {"whatsapp": False}})
    lid2 = _lead()
    _msg(lid2)
    assert _bounce(app, lid2)["stage"] == "skipped"


def test_follow_up_bounce_keeps_stage(app):
    lid = _lead(stage="followed_up")
    first = _msg(lid, "sent", "first", "whatsapp")
    fu = _msg(lid, "sent", "follow_up", "email")
    out = _bounce(app, lid)
    assert out["stage"] == "followed_up"
    assert _q("SELECT status FROM messages WHERE id = ?", fu)[0] == "bounced"
    assert _q("SELECT status FROM messages WHERE id = ?", first)[0] == "sent"


def test_replied_lead_keeps_its_stage(app):
    lid = _lead(stage="interested")
    _msg(lid)
    assert _bounce(app, lid)["stage"] == "interested"


def test_no_sent_email_is_400(app):
    lid = _lead()
    _msg(lid, "sent", "first", "whatsapp")
    _msg(lid, "draft", "follow_up", "email")
    with pytest.raises(server.ApiError) as err:
        _bounce(app, lid)
    assert err.value.status == 400


@pytest.mark.parametrize("body", [None, {}, {"bounced": "yes"}, {"bounced": 1}, {"bounced": None}, []])
def test_bad_body_is_400(app, body):
    lid = _lead()
    _msg(lid)
    with pytest.raises(server.ApiError) as err:
        app.lead_action(body, str(lid), "email_bounced")
    assert err.value.status == 400
    assert _q("SELECT status FROM messages WHERE lead_id = ?", lid)[0] == "sent"


def test_unknown_lead_is_404(app):
    with pytest.raises(server.ApiError) as err:
        _bounce(app, 99999)
    assert err.value.status == 404


def test_route_is_registered(app):
    assert any(p.fullmatch("/api/leads/5/email_bounced") for _, p, _ in app.routes)


def test_undo_restores_message_and_email_status(app):
    lid = _lead()
    mid = _msg(lid)
    _bounce(app, lid)
    out = _bounce(app, lid, False)
    assert out["email_status"] == "" and out["stage"] == "ready" and "note" not in out
    assert _q("SELECT status FROM messages WHERE id = ?", mid)[0] == "sent"
    assert _q("SELECT email_status FROM leads WHERE id = ?", lid)[0] == ""


def test_undo_when_not_bounced_changes_nothing(app):
    lid = _lead()
    mid = _msg(lid)
    out = _bounce(app, lid, False)
    assert out["email_status"] == "" and _q("SELECT status FROM messages WHERE id = ?", mid)[0] == "sent"


def test_undo_keeps_message_bounced_when_kind_taken_again(app):
    lid = _lead()
    old = _msg(lid)
    _bounce(app, lid)
    _msg(lid, "sent", "first", "whatsapp")  # contacted again on WhatsApp meanwhile
    out = _bounce(app, lid, False)
    assert out["email_status"] == "" and out["note"]
    assert _q("SELECT status FROM messages WHERE id = ?", old)[0] == "bounced"


def test_mailbox_guard_pauses_after_two_recent_bounces(app):
    mb = _mailbox()
    a, b = _lead(), _lead()
    _msg(a, mailbox_id=mb)
    _msg(b, mailbox_id=mb)
    assert _bounce(app, a)["paused_mailbox"] is None
    out = _bounce(app, b)
    assert out["paused_mailbox"] == "m1"
    assert "too many bounces" in _q("SELECT paused_reason FROM mailboxes WHERE id = ?", mb)[0]
    c = _lead()
    _msg(c, mailbox_id=mb)
    assert _bounce(app, c)["paused_mailbox"] is None  # already paused: not paused again


def test_mailbox_guard_ignores_old_bounces(app):
    mb = _mailbox()
    old = iso(now_ist() - timedelta(hours=100))
    a, b = _lead(), _lead()
    _msg(a, mailbox_id=mb, sent_at=old)
    _msg(b, mailbox_id=mb)
    _bounce(app, a)
    out = _bounce(app, b)
    assert out["paused_mailbox"] is None
    assert _q("SELECT paused_reason FROM mailboxes WHERE id = ?", mb)[0] == ""


def test_whatsapp_first_can_be_claimed_after_a_first_email_bounce(app):
    lid = _lead()
    _msg(lid)
    _bounce(app, lid)
    wa = _msg(lid, "approved", "first", "whatsapp")
    with store.db() as conn:
        assert store.claim_for_send(conn, wa) is True
    assert _q("SELECT status FROM messages WHERE id = ?", wa)[0] == "sending"


def test_bounced_email_still_counts_toward_todays_limits(app):
    from reachout import mailboxes
    from reachout.sender import sent_today
    mb = _mailbox()
    lid = _lead()
    now = now_ist()
    mid = _msg(lid, mailbox_id=mb)
    wa_lead = _lead()
    _msg(wa_lead, "sent", "first", "whatsapp")
    with store.db() as conn, conn:
        conn.execute("UPDATE messages SET sending_at = ? WHERE status = 'sent'", (iso(now),))
    with store.db() as conn:
        before = (sent_today(conn, "email", now), sent_today(conn, "whatsapp", now),
                  mailboxes.sent_today(conn, mb, now), mailboxes.room_today(conn, mailboxes.get(conn, mb), now))
    assert before[0] == 1 and before[1] == 1 and before[2] == 1
    _bounce(app, lid)
    assert _q("SELECT status FROM messages WHERE id = ?", mid)[0] == "bounced"
    with store.db() as conn:
        after = (sent_today(conn, "email", now), sent_today(conn, "whatsapp", now),
                 mailboxes.sent_today(conn, mb, now), mailboxes.room_today(conn, mailboxes.get(conn, mb), now))
    assert after == before


def test_status_carries_followup_days(app):
    out = app.status(None)
    assert out["followup_days"] == {"whatsapp": 3, "email": 5}


def test_pause_one_lane_stops_only_that_lane_and_resume_clears(app, tmp_path, monkeypatch):
    from reachout import config, sender
    snd = sender.Sender(config.Settings(tmp_path / "settings.json"))
    snd.settings.update({"sending_enabled": True, "channels": {"whatsapp": True, "email": True}})
    now = now_ist()
    monkeypatch.setattr(sender, "window_bounds", lambda cfg, n: (n - timedelta(hours=1), n + timedelta(hours=1)))
    monkeypatch.setattr(snd, "_auto_replies", lambda cfg: None)
    calls: list[str] = []
    monkeypatch.setattr(snd, "_tick_email", lambda *a: calls.append("email"))
    monkeypatch.setattr(snd, "_tick_whatsapp", lambda *a: calls.append("whatsapp"))
    app.sender = snd
    out = app.sender_action({"action": "pause_email"})
    assert snd.state["paused"] == {"whatsapp": "", "email": "paused by you"} and out
    snd._tick()
    assert calls == ["whatsapp"]
    app.sender_action({"action": "resume_email"})
    assert snd.state["paused"]["email"] == ""
    calls.clear()
    snd._tick()
    assert calls == ["email", "whatsapp"] or sorted(calls) == ["email", "whatsapp"]
    app.sender_action({"action": "pause_whatsapp"})
    assert snd.state["paused"]["whatsapp"] == "paused by you"
    assert app.settings.load()["sending_enabled"] is True  # global switch untouched
