"""Reply check route, status fields and lead fields (temp DB, fake sender)."""

import queue
import sys
import types
from pathlib import Path

import pytest

try:
    import reachout.mailwork  # noqa: F401
except ImportError:
    stub = types.ModuleType("reachout.mailwork")
    stub.MailWorker = type("MailWorker", (), {})
    stub.mailbox_stats = lambda conn, now, worker=None: {}
    stub.warmup_today = lambda *a, **k: {}
    sys.modules["reachout.mailwork"] = stub

from reachout import server, store, wa_accounts  # noqa: E402
from reachout.config import Settings, iso, now_ist  # noqa: E402


class FakeSender:
    def __init__(self) -> None:
        self.commands: queue.Queue = queue.Queue()

    def snapshot(self) -> dict:
        return {"mb_next_due": {}, "replies": {"last_at": "", "summary": [], "running": False, "error": ""}}


@pytest.fixture
def app(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    store.init(tmp_path / "reachout.db")
    monkeypatch.setattr(server, "mailbox_stats", lambda conn, now, worker=None: {})
    settings = Settings(tmp_path / "settings.json")
    wa_accounts.migrate(settings)
    return server.App(settings, FakeSender(), types.SimpleNamespace(jobs=queue.Queue(), current=""), "tok", 1, None)


def _lead(stage, outcome_at=None, **cols):
    with store.db() as conn, conn:
        cur = conn.execute("INSERT INTO leads (name, phone_e164, stage, source, outcome_at, created_at, updated_at) "
                           "VALUES ('L', '+919800000001', ?, 't', ?, ?, ?)", (stage, outcome_at, iso(now_ist()), iso(now_ist())))
        for col, val in cols.items():
            conn.execute(f"UPDATE leads SET {col} = ? WHERE id = ?", (val, cur.lastrowid))
        return cur.lastrowid


def test_route_is_a_post_and_queues_the_command(app):
    assert any(m == "POST" and p.fullmatch("/api/replies/check") for m, p, _ in app.routes)
    assert not any(m == "GET" and p.fullmatch("/api/replies/check") for m, p, _ in app.routes)
    assert app.replies_check({}) == {"ok": True}
    assert app.sender.commands.get_nowait() == ("check_replies", None)


def test_409_without_a_whatsapp_number(app):
    with store.db() as conn, conn:
        conn.execute("DELETE FROM wa_accounts")
    with pytest.raises(server.ApiError) as err:
        app.replies_check({})
    assert "WhatsApp number" in str(err.value.args) + str(getattr(err.value, "message", ""))
    assert getattr(err.value, "status", getattr(err.value, "code", None)) == 409
    assert app.sender.commands.empty()


def test_status_has_replies_and_new_replies(app):
    _lead("replied")
    _lead("replied", outcome_at=iso(now_ist()))
    _lead("contacted")
    status = app.status(None)
    assert status["new_replies"] == 1
    assert status["replies"]["summary"] == [] and "last_at" in status["replies"]


def test_leads_carry_reply_fields(app):
    _lead("replied", reply_snippet="yes please", reply_at=iso(now_ist()), reply_guess="interested",
          reply_why="asked for a call", reply_channel="whatsapp")
    lead = app.leads(None)["leads"][0]
    for key in ("reply_snippet", "reply_at", "reply_guess", "reply_why", "reply_channel", "outcome_at"):
        assert key in lead
    assert lead["reply_guess"] == "interested"


def test_replies_setting_can_be_saved(app):
    app.save_settings({"replies": {"auto": False}})
    assert app.settings.load()["replies"] == {"auto": False, "every_min": 30}


def test_startup_fixes_repairs_false_replies_once(app):
    ours = "Hi Asha team, I am Faihan from YAE Digital in Pune. I noticed your site."
    lid = _lead("replied", reply_snippet="\u202a" + ours, reply_at=iso(now_ist()), reply_channel="whatsapp")
    with store.db() as conn, conn:
        conn.execute("INSERT INTO messages (lead_id, kind, channel, body, source, status, created_at, sent_at) "
                     "VALUES (?, 'first', 'whatsapp', ?, 't', 'sent', ?, ?)", (lid, ours, iso(now_ist()), iso(now_ist())))
    server._startup_fixes(app.settings.load())
    with store.db() as conn:
        row = conn.execute("SELECT stage, reply_snippet, reply_channel FROM leads WHERE id = ?", (lid,)).fetchone()
        assert (row["stage"], row["reply_snippet"], row["reply_channel"]) == ("contacted", "", "")
        logs = conn.execute("SELECT COUNT(*) FROM log WHERE msg LIKE 'reply clean-up:%'").fetchone()[0]
    server._startup_fixes(app.settings.load())
    with store.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM log WHERE msg LIKE 'reply clean-up:%'").fetchone()[0] == logs == 1


def test_startup_fixes_survive_a_repair_failure(app, monkeypatch):
    def boom(conn, now=None):
        raise RuntimeError("bad")

    monkeypatch.setattr(server.replies, "repair_false_replies", boom)
    server._startup_fixes(app.settings.load())  # must not raise
    with store.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM log WHERE msg LIKE 'reply clean-up failed:%'").fetchone()[0] == 1
