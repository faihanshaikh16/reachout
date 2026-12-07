"""WhatsApp number API routes through the App methods (temp DB, no browser, nothing is sent)."""

import queue
import sys
import types
from pathlib import Path

import pytest

try:
    import reachout.mailwork  # noqa: F401
except ImportError:  # the real module is written by another helper: stand in for it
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
        self.snap: dict = {"mb_next_due": {}}

    def snapshot(self) -> dict:
        return self.snap


@pytest.fixture
def app(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    store.init(tmp_path / "reachout.db")
    monkeypatch.setattr(server, "mailbox_stats", lambda conn, now, worker=None: {})
    settings = Settings(tmp_path / "settings.json")
    wa_accounts.migrate(settings)  # WhatsApp 1 (the original number)
    return server.App(settings, FakeSender(), types.SimpleNamespace(jobs=queue.Queue(), current=""), "tok", 1, None)


def _accounts(app):
    return {a["id"]: a for a in app.status(None)["wa_accounts"]}


def _lead_with_message(wa_id, kind="first", status="sent", phone="+919800000001"):
    with store.db() as conn, conn:
        cur = conn.execute("INSERT INTO leads (name, phone_e164, stage, source, created_at, updated_at) VALUES (?, ?, 'contacted', 'test', ?, ?)", (f"L{phone}", phone, iso(now_ist()), iso(now_ist())))
        lead_id = cur.lastrowid
        conn.execute(
            "INSERT INTO messages (lead_id, channel, kind, status, body, source, created_at, wa_account_id, sending_at, approved_at) "
            "VALUES (?, 'whatsapp', ?, ?, 'hi', 'test', ?, ?, ?, ?)", (lead_id, kind, status, iso(now_ist()), wa_id, iso(now_ist()), iso(now_ist())))
    return lead_id


def test_add_and_limit(app):
    out = app.wa_account_add({"label": "Shop phone", "daily_max": 12})
    acc = _accounts(app)[out["id"]]
    assert acc["label"] == "Shop phone" and acc["daily_max"] == 12 and not acc["is_original"]
    assert app.status(None)["max_wa_accounts"] == wa_accounts.MAX_ACCOUNTS
    for _ in range(wa_accounts.MAX_ACCOUNTS - 2):
        app.wa_account_add(None)
    with pytest.raises(server.ApiError) as err:
        app.wa_account_add({})
    assert err.value.status == 400 and "at most" in str(err.value)


def test_add_default_label(app):
    new = app.wa_account_add({})["id"]
    assert _accounts(app)[new]["label"] == f"WhatsApp {new}" and _accounts(app)[new]["daily_max"] == 30


def test_save_good_and_bad(app):
    app.wa_account_action({"label": "Second", "daily_max": "7"}, "1", "save")
    assert _accounts(app)[1]["label"] == "Second" and _accounts(app)[1]["daily_max"] == 7
    for bad in ({"daily_max": "lots"}, {"daily_max": "-3"}, {"label": "  "}):
        with pytest.raises(server.ApiError) as err:
            app.wa_account_action(bad, "1", "save")
        assert err.value.status == 400 and str(err.value)
    assert _accounts(app)[1]["daily_max"] == 7


def test_pause_resume_enable_disable(app):
    app.wa_account_action(None, "1", "pause")
    assert _accounts(app)[1]["paused_reason"] == "paused by you"
    app.wa_account_action(None, "1", "resume")
    assert _accounts(app)[1]["paused_reason"] == ""
    app.wa_account_action(None, "1", "disable")
    assert _accounts(app)[1]["enabled"] == 0
    app.wa_account_action(None, "1", "enable")
    assert _accounts(app)[1]["enabled"] == 1


def test_delete_rules(app):
    with pytest.raises(server.ApiError) as err:  # the original number
        app.wa_account_action(None, "1", "delete")
    assert err.value.status == 400
    used = app.wa_account_add({})["id"]
    _lead_with_message(used)
    with pytest.raises(server.ApiError) as err:
        app.wa_account_action(None, str(used), "delete")
    assert err.value.status == 400
    free = app.wa_account_add({})["id"]
    app.wa_account_action(None, str(free), "delete")
    assert free not in _accounts(app) and used in _accounts(app)


def test_unknown_id_is_404(app):
    for action in ("pause", "open", "test", "save", "delete"):
        with pytest.raises(server.ApiError) as err:
            app.wa_account_action({}, "999", action)
        assert err.value.status == 404


def test_open_and_test_commands(app):
    second = app.wa_account_add({})["id"]
    app.wa_account_action(None, str(second), "open")
    assert app.sender.commands.get_nowait() == ("open_wa", second)
    app.wa_account_action(None, str(second), "test")
    name, (acc_id, text) = app.sender.commands.get_nowait()
    assert name == "test_wa" and acc_id == second and text.startswith("Reachout self-test") and "WhatsApp sending works" in text


def test_old_sender_actions(app):
    app.sender_action({"action": "open_whatsapp"})
    assert app.sender.commands.get_nowait() == ("open_wa", None)
    app.sender_action({"action": "test_whatsapp"})
    name, (acc_id, text) = app.sender.commands.get_nowait()
    assert name == "test_wa" and acc_id is None and "WhatsApp sending works" in text


def test_status_counts_and_caps(app):
    app.settings.update({"test_mode": False})
    second = app.wa_account_add({"daily_max": 10})["id"]
    first_lead = _lead_with_message(1, phone="+919800000011")
    _lead_with_message(second, phone="+919800000012")
    _lead_with_message(second, phone="+919800000013")
    with store.db() as conn, conn:  # one approved follow-up whose first message went from number 1
        conn.execute("INSERT INTO messages (lead_id, channel, kind, status, body, source, created_at, approved_at) "
                     "VALUES (?, 'whatsapp', 'follow_up', 'approved', 'again', 'test', ?, ?)", (first_lead, iso(now_ist()), iso(now_ist())))
    app.sender.snap = {"mb_next_due": {}, "wa_next_due": {str(second): "2026-11-24T10:00:00+05:30"},
                       "wa_accounts": {str(second): {"wa": "ready", "detail": "ok"}}}
    st = app.status(None)
    accs = {a["id"]: a for a in st["wa_accounts"]}
    assert accs[1]["sent_today"] == 1 and accs[second]["sent_today"] == 2
    assert accs[1]["followups_waiting"] == 1 and accs[second]["followups_waiting"] == 0
    assert accs[second]["next_due"].startswith("2026-11-24") and accs[second]["wa"] == "ready" and accs[second]["wa_detail"] == "ok"
    assert accs[1]["wa"] == "" and accs[1]["next_due"] == "" and accs[1]["is_original"] and not accs[second]["is_original"]
    assert st["caps"]["whatsapp"] == 10 + _accounts(app)[1]["daily_max"]
    app.wa_account_action(None, str(second), "disable")
    assert app.status(None)["caps"]["whatsapp"] == _accounts(app)[1]["daily_max"]


def test_leads_carry_label(app):
    second = app.wa_account_add({"label": "Sales phone"})["id"]
    _lead_with_message(second, phone="+919800000021")
    _lead_with_message(None, status="draft", phone="+919800000022")
    msgs = [m for lead in app.leads(None)["leads"] for m in lead["messages"]]
    labelled = [m for m in msgs if m.get("wa_account_id")]
    assert labelled and all(m["wa_account_label"] == "Sales phone" for m in labelled)
    assert all("wa_account_label" not in m for m in msgs if not m.get("wa_account_id"))


def test_open_and_test_refused_for_a_turned_off_number(app):
    second = app.wa_account_add({})["id"]
    app.wa_account_action(None, str(second), "disable")
    for action in ("open", "test"):
        with pytest.raises(server.ApiError) as err:
            app.wa_account_action(None, str(second), action)
        assert err.value.status == 400 and str(err.value) == "Turn this number on first."
    assert app.sender.commands.empty()
    app.wa_account_action(None, str(second), "enable")
    app.wa_account_action(None, str(second), "open")
    assert app.sender.commands.get_nowait() == ("open_wa", second)
