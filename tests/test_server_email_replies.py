"""Email reply endpoints and status field (temp DB, fake IMAP, fake sender)."""

import imaplib
import queue
import types
from pathlib import Path

import pytest

from reachout import jobalerts, server, store, wa_accounts
from reachout.config import Settings, iso

SECRET = "abcd efgh ijkl mnop"


class FakeImap:
    def __init__(self, error=""):
        self.error = error
        self.log = []

    def login(self, user, password):
        if self.error:
            raise imaplib.IMAP4.error(self.error + " " + password)
        return "OK", [b""]

    def select(self, mailbox="INBOX", readonly=False):
        self.log.append(("select", mailbox, readonly))
        return "OK", [b"0"]

    def uid(self, command, *args):
        self.log.append(("uid", command))
        return "OK", [b""]

    def logout(self):
        return "BYE", [b""]


class FakeSender:
    def __init__(self):
        self.commands = queue.Queue()

    def snapshot(self):
        return {"mb_next_due": {}, "replies": {}}


@pytest.fixture
def app(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    store.init(tmp_path / "reachout.db")
    monkeypatch.setattr(server, "mailbox_stats", lambda conn, now, worker=None: {})
    settings = Settings(tmp_path / "settings.json")
    wa_accounts.migrate(settings)
    return server.App(settings, FakeSender(), types.SimpleNamespace(jobs=queue.Queue(), current=""), "tok", 1, None)


def _on(app):
    app.settings.update({"email_replies": {"on": True},
                         "jobs": {"alerts": {"imap_user": "me@gmail.com", "app_password": SECRET}}})


def test_routes_are_posts(app):
    for path in ("/api/email_replies/test", "/api/email_replies/check"):
        assert any(m == "POST" and p.fullmatch(path) for m, p, _ in app.routes)
        assert not any(m == "GET" and p.fullmatch(path) for m, p, _ in app.routes)


def test_test_endpoint_examines_inbox_only(app, monkeypatch):
    _on(app)
    fake = FakeImap()
    monkeypatch.setattr(jobalerts, "_connect", lambda h, p: fake)
    out = app.email_replies_test({})
    assert out["ok"] and "me@gmail.com" in out["message"]
    assert fake.log == [("select", "INBOX", True)]


def test_test_endpoint_scrubs_password(app, monkeypatch):
    _on(app)
    monkeypatch.setattr(jobalerts, "_connect", lambda h, p: FakeImap("AUTHENTICATIONFAILED"))
    out = app.email_replies_test({})
    assert out["ok"] is False and SECRET not in str(out)


def test_check_off_gives_error(app):
    out = app.email_replies_check({})
    assert out["ok"] is False and "off" in out["error"]


def test_check_runs_and_status_shows_last_run(app, monkeypatch):
    _on(app)
    monkeypatch.setattr(jobalerts, "_connect", lambda h, p: FakeImap())
    with store.db() as conn, conn:
        cur = conn.execute("INSERT INTO leads (name, email, stage, source, created_at, updated_at) "
                           "VALUES ('L', 'l@l.in', 'contacted', 't', ?, ?)", (iso(), iso()))
        conn.execute("INSERT INTO messages (lead_id, kind, channel, body, source, status, provider_ref, created_at, sent_at) "
                     "VALUES (?, 'first', 'email', 'hi', 't', 'sent', '<a@b>', ?, ?)", (cur.lastrowid, iso(), iso()))
    assert app.status({})["email_replies"] == {"last_at": "", "last_summary": ""}
    out = app.email_replies_check({})
    assert out["ok"] and out["summary"]["matched"] == 0
    st = app.status({})["email_replies"]
    assert st["last_at"] and "Read" in st["last_summary"]


def test_check_one_run_at_a_time(app):
    _on(app)
    app.email_reader.lock.acquire()
    try:
        out = app.email_replies_check({})
    finally:
        app.email_reader.lock.release()
    assert out["ok"] is False and "already running" in out["error"]
