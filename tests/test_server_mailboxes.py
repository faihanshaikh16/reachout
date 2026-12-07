"""Mailbox API routes through the App methods (temp DB, no network, no real mail)."""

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
    sys.modules["reachout.mailwork"] = stub

from reachout import server, store  # noqa: E402
from reachout.config import Settings  # noqa: E402


class FakeWorker:
    def __init__(self) -> None:
        self.commands: queue.Queue = queue.Queue()

    def snapshot(self) -> dict:
        return {"busy": "", "last_test": "ok"}


class FakeSender:
    def snapshot(self) -> dict:
        return {"mb_next_due": {}}


@pytest.fixture
def app(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    store.init(tmp_path / "reachout.db")
    monkeypatch.setattr(server, "mailbox_stats", lambda conn, now, worker=None: {})
    return server.App(Settings(tmp_path / "settings.json"), FakeSender(), types.SimpleNamespace(jobs=queue.Queue(), current=""), "tok", 1, FakeWorker())


def _box(n: int = 1, **extra) -> dict:
    return {"label": f"m{n}", "from_email": f"a{n}@example.invalid", "smtp_host": "smtp.invalid",
            "smtp_password": "secret-pass", **extra}


def test_save_list_masks_password(app):
    out = app.mailbox_save(_box())
    data = app.mailboxes_list(None)
    assert data["mailboxes"][0]["id"] == out["id"]
    assert "secret-pass" not in str(data)
    assert data["max_outreach"] == 15 and data["worker"]["last_test"] == "ok"


def test_bad_mailbox_is_400(app):
    with pytest.raises(server.ApiError) as err:
        app.mailbox_save({"from_email": "nope", "smtp_host": ""})
    assert err.value.status == 400


def test_actions(app):
    mb = app.mailbox_save(_box())["id"]
    app.mailbox_action(None, str(mb), "pause")
    assert app.mailboxes_list(None)["mailboxes"][0]["paused_reason"] == "paused by you"
    app.mailbox_action(None, str(mb), "resume")
    app.mailbox_action(None, str(mb), "disable")
    assert app.mailboxes_list(None)["mailboxes"][0]["enabled"] == 0
    app.mailbox_action(None, str(mb), "test")
    assert app.mailworker.commands.get_nowait() == ("test", mb)
    app.mailbox_action(None, str(mb), "delete")
    assert app.mailboxes_list(None)["mailboxes"] == []
    with pytest.raises(server.ApiError):
        app.mailbox_action(None, "999", "pause")


def test_sixteenth_enable_refused(app):
    ids = [app.mailbox_save(_box(i))["id"] for i in range(15)]
    app.mailbox_action(None, str(ids[0]), "disable")
    extra = app.mailbox_save(_box(50))["id"]
    with pytest.raises(server.ApiError) as err:
        app.mailbox_action(None, str(ids[0]), "enable")
    assert err.value.status == 400 and extra


def test_status_has_mailboxes(app):
    app.mailbox_save(_box())
    status = app.status(None)
    assert status["mailboxes"][0]["from_email"] == "a1@example.invalid"
    assert status["mail_worker"]["last_test"] == "ok"
