"""Clickable email unsubscribe link: codes, send path, applying clicks, settings / API, Apps Script (no network)."""

import json
import queue
import re
import shutil
import sqlite3
import subprocess
import types
from pathlib import Path
from typing import Any

import pytest

from reachout import config, helpdesk, importers, mailboxes, mailer, mailwork, sender, server, store, unsubscribe
from reachout.config import Settings

URL = "https://script.google.com/macros/s/AKfycbxTEST123/exec"
SENDER = {"name": "Asha", "business": "CareWeb", "city": "Pune"}


class FakeSender:
    def snapshot(self) -> dict:
        return {"mb_next_due": {}}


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
def settings(tmp_path: Path, db_path) -> Settings:
    s = Settings(tmp_path / "settings.json")
    s.update({"sender": SENDER})
    return s


@pytest.fixture
def app(settings):
    return server.App(settings, FakeSender(), types.SimpleNamespace(jobs=queue.Queue(), current=""), "tok", 1)


@pytest.fixture
def snd(settings, monkeypatch):
    s = sender.Sender(settings)
    calls: list[dict[str, Any]] = []

    def fake_send(smtp, sender_info, to, subject, body, **kw):
        calls.append({"to": to, "subject": subject, "body": body, **kw})
        return f"<ref{len(calls)}@example.com>"

    monkeypatch.setattr(sender, "send_mail", fake_send)
    s.calls = calls  # type: ignore[attr-defined]
    return s


def _lead(conn, email: str = "owner@gmail.com", **extra) -> int:
    lead = {"source": "test", "name": "Sunrise School", "category": "school", "city": "Pune",
            "website": "http://sunrise.example", "host": "sunrise.example", "phone_raw": "+91 98000 26600",
            "phone_e164": "+919800026600", "phone_type": "mobile", "email": email, "findings": None,
            "language": "en", "stage": "approved", **extra}
    lead_id = importers._insert(conn, lead)
    conn.commit()
    return lead_id


def _message(conn, lead_id: int, kind: str = "first", status: str = "approved", body: str = "Hi Sunrise team, hello.",
             channel: str = "email") -> int:
    cur = conn.execute(
        "INSERT INTO messages (lead_id, kind, channel, subject, body, source, status, created_at, ai_body, core, "
        "core_final) VALUES (?, ?, ?, 'Your site', ?, 'ai', ?, ?, ?, 'hello', 'hello')",
        (lead_id, kind, channel, body, status, config.iso(), body))
    conn.commit()
    return int(cur.lastrowid or 0)


def _mailbox(conn) -> int:
    return mailboxes.save(conn, {"label": "M1", "from_email": "m1@example.com", "smtp_host": "smtp.example.com",
                                 "smtp_password": "pw", "warmup_start": "2020-01-01"})


def _cfg(*, url: str = URL, verified: str | None = None, test_token: str = "") -> dict[str, Any]:
    return {**config.DEFAULTS, "test_mode": False, "sending_enabled": True,
            "unsubscribe": {**config.DEFAULTS["unsubscribe"], "url": url,
                            "verified_url": url if verified is None else verified, "test_token": test_token}}


def _row(conn, message_id: int):
    return conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()


def _send(snd, conn, message_id: int, cfg: dict[str, Any]) -> None:
    snd._send_one(dict(_row(conn, message_id)), "email", cfg)


# ------------------------------------------------------------------------------------------------ codes
def test_token_created_once_and_reused_for_a_follow_up(conn, snd):
    _mailbox(conn)
    lead_id = _lead(conn)
    first = _message(conn, lead_id)
    _send(snd, conn, first, _cfg())
    follow = _message(conn, lead_id, kind="follow_up", body="Following up.")
    _send(snd, conn, follow, _cfg())
    token = conn.execute("SELECT unsub_token FROM leads WHERE id = ?", (lead_id,)).fetchone()[0]
    assert unsubscribe.CODE_RE.match(token)
    assert len(snd.calls) == 2
    assert snd.calls[0]["unsubscribe_url"] == snd.calls[1]["unsubscribe_url"] == f"{URL}?u={token}"
    other = _lead(conn, email="b@gmail.com", phone_e164="+919800026611", host="b.example")
    assert unsubscribe.token_for(conn, other) != token


# ------------------------------------------------------------------------------------------------ sending
def test_send_with_verified_url_appends_the_line_and_keeps_the_stored_body(conn, snd):
    _mailbox(conn)
    lead_id = _lead(conn)
    approved = "Hi Sunrise team, hello.\n\nAsha, CareWeb\nReply stop to opt out."
    msg_id = _message(conn, lead_id, body=approved)
    _send(snd, conn, msg_id, _cfg())
    token = conn.execute("SELECT unsub_token FROM leads WHERE id = ?", (lead_id,)).fetchone()[0]
    sent = snd.calls[0]
    link = f"{URL}?u={token}"
    assert sent["body"] == f"{approved}\n\nOr unsubscribe with one click: {link}"
    assert sent["unsubscribe_url"] == link
    row = _row(conn, msg_id)
    assert row["status"] == "sent" and row["body"] == approved  # the stored text stays the approved text (P1)
    assert row["detail"] == "sent by email (with unsubscribe link)"
    assert row["ai_body"] == approved  # learning inputs (ai_body, core, core_final) are untouched
    assert row["core_final"] == "hello" and row["core"] == "hello"


def test_send_without_a_verified_url_is_unchanged(conn, snd):
    _mailbox(conn)
    first = _message(conn, _lead(conn))
    _send(snd, conn, first, _cfg(url="", verified=""))
    other = _lead(conn, email="b@gmail.com", phone_e164="+919800026611", host="b.example")
    second = _message(conn, other)
    _send(snd, conn, second, _cfg(verified=""))  # url set but never tested
    third_lead = _lead(conn, email="c@gmail.com", phone_e164="+919800026622", host="c.example")
    third = _message(conn, third_lead)
    _send(snd, conn, third, _cfg(verified="https://script.google.com/macros/s/OTHER/exec"))
    assert len(snd.calls) == 3
    for call in snd.calls:
        assert "unsubscribe_url" not in call and call["body"] == "Hi Sunrise team, hello."
    for message_id in (first, second, third):
        assert _row(conn, message_id)["body"] == "Hi Sunrise team, hello."
        assert _row(conn, message_id)["detail"] == "sent by email"
    assert conn.execute("SELECT COUNT(*) FROM leads WHERE unsub_token != ''").fetchone()[0] == 0


def test_mailer_headers(monkeypatch):
    sent: list[Any] = []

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
            sent.append(msg)

    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeSMTP)
    smtp = {"host": "smtp.example.com", "port": 465, "from_email": "m1@example.com", "user": "u", "password": "p"}
    mailer.send_mail(smtp, SENDER, "to@example.com", "s", "b")
    plain = sent[-1]
    assert plain["List-Unsubscribe"] == "<mailto:m1@example.com?subject=stop>" and plain["List-Unsubscribe-Post"] is None
    mailer.send_mail(smtp, SENDER, "to@example.com", "s", "b", unsubscribe_url=f"{URL}?u=abcdefgh1234")
    with_link = sent[-1]
    assert with_link["List-Unsubscribe"] == f"<{URL}?u=abcdefgh1234>, <mailto:m1@example.com?subject=stop>"
    assert with_link["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"


def test_test_email_uses_a_test_token(conn, snd, settings):
    _mailbox(conn)
    settings.update({"test_email": "me@example.com", "unsubscribe": {"url": URL, "verified_url": URL}})
    snd._test_email("Reachout self-test.")
    token = settings.load()["unsubscribe"]["test_token"]
    assert unsubscribe.CODE_RE.match(token)
    call = snd.calls[0]
    assert call["unsubscribe_url"] == f"{URL}?u={token}" and call["body"].endswith(f"one click: {URL}?u={token}")
    snd._test_email("again")
    assert settings.load()["unsubscribe"]["test_token"] == token


# ------------------------------------------------------------------------------------------------ applying
def _sent_lead(conn) -> tuple[int, str]:
    lead_id = _lead(conn, stage="contacted")
    code = unsubscribe.token_for(conn, lead_id)
    conn.commit()
    return lead_id, code


def test_apply_opts_out_blocks_and_rejects_open_messages(conn):
    lead_id, code = _sent_lead(conn)
    draft = _message(conn, lead_id, kind="follow_up", status="draft")
    approved = _message(conn, lead_id, kind="follow_up", status="approved", channel="whatsapp")
    sent = _message(conn, lead_id, kind="first", status="sent")
    with conn:
        result = unsubscribe.apply_rows(conn, [[code, "2026-11-28T10:00:00.000Z", "button"]])
    assert result["applied"] == 1
    lead = store.get_lead(conn, lead_id)
    assert lead["stage"] == "opted_out" and lead["outcome_at"] and lead["reply_channel"] == "email"
    assert lead["reply_snippet"] == "Unsubscribed with the email link"
    for message_id in (draft, approved):
        row = _row(conn, message_id)
        assert row["status"] == "rejected" and row["detail"] == "unsubscribed"
    assert _row(conn, sent)["status"] == "sent"
    assert store.is_dnc(conn, lead)
    assert conn.execute("SELECT reason FROM dnc WHERE kind = 'phone'").fetchone()[0] == "unsubscribed (email link)"
    assert any("unsubscribed with the email link" in r[0] for r in conn.execute("SELECT msg FROM log"))


def test_a_code_is_applied_once_even_if_the_lead_changes_later(conn):
    lead_id, code = _sent_lead(conn)
    with conn:
        assert unsubscribe.apply_rows(conn, [[code, "t", "button"]])["applied"] == 1
        store.set_stage(conn, lead_id, "interested")  # the user changed their mind about the lead
    with conn:
        again = unsubscribe.apply_rows(conn, [[code, "t", "button"]])
    assert again["applied"] == 0 and again["seen"] == 1
    assert store.get_lead(conn, lead_id)["stage"] == "interested"
    assert conn.execute("SELECT COUNT(*) FROM unsub_events").fetchone()[0] == 1


def test_test_code_sets_the_test_click_and_touches_no_lead(conn):
    lead_id, _code = _sent_lead(conn)
    with conn:
        result = unsubscribe.apply_rows(conn, [["testtoken_12345", "2026-11-28T10:00:00.000Z", "button"]],
                                        test_token="testtoken_12345")
    assert result["test"] == 1 and result["applied"] == 0
    assert store.get_lead(conn, lead_id)["stage"] == "contacted"
    info = unsubscribe.counts(conn, "testtoken_12345")
    assert info == {"applied_total": 0, "unknown": 0, "test_click_at": "2026-11-28T10:00:00.000Z"}


def test_unknown_codes_are_counted_and_ignored(conn):
    lead_id, _code = _sent_lead(conn)
    with conn:
        result = unsubscribe.apply_rows(conn, [["nobody-knows-me", "t", "button"], ["alsounknown99", "t", "one-click"]])
    assert result["unknown"] == 2 and result["applied"] == 0
    assert store.get_lead(conn, lead_id)["stage"] == "contacted"
    assert unsubscribe.counts(conn)["unknown"] == 2


# ------------------------------------------------------------------------------------------------ fetching
def _answer(monkeypatch, text: str, calls: list | None = None) -> None:
    def fake(url: str) -> str:
        if calls is not None:
            calls.append(url)
        return text

    monkeypatch.setattr(unsubscribe, "_get", fake)


def test_fetch_keeps_only_good_rows(monkeypatch):
    calls: list[str] = []
    rows = [["abcdefgh12", "t", "button"], ["short", "t", "x"], "text", [1, 2], [], ["bad code!!!!", "t", "x"],
            ["ABCDEFGH-_99", "t2"]]
    _answer(monkeypatch, json.dumps({"ok": True, "rows": rows}), calls)
    assert unsubscribe.fetch(URL, "k e/y") == [["abcdefgh12", "t", "button"], ["ABCDEFGH-_99", "t2", ""]]
    assert calls == [f"{URL}?key=k%20e%2Fy"]


@pytest.mark.parametrize(("text", "message"), [
    ("not json at all", unsubscribe.NOT_LIST_MSG),
    ("<html><a href='https://accounts.google.com/ServiceLogin?x=1'>Sign in</a></html>", unsubscribe.SIGN_IN_MSG),
    ("<html>Script function not found: doGet</html>", unsubscribe.NOT_LIST_MSG),
    ("[1, 2]", unsubscribe.NOT_LIST_MSG),
    (json.dumps({"ok": False, "error": "no sheet"}), unsubscribe.NO_SHEET_MSG),
    (json.dumps({"ok": False, "error": "wrong key"}), unsubscribe.WRONG_KEY_MSG),
])
def test_test_endpoint_gives_plain_errors(app, monkeypatch, text, message):
    app.settings.update({"unsubscribe": {"url": URL}})
    _answer(monkeypatch, text)
    with pytest.raises(server.ApiError) as err:
        app.unsubscribe_test(None)
    assert err.value.status == 409 and str(err.value) == message
    assert app.settings.load()["unsubscribe"]["verified_url"] == ""


def test_test_endpoint_verifies_the_url(app, monkeypatch):
    app.settings.update({"unsubscribe": {"url": URL}})
    _answer(monkeypatch, json.dumps({"ok": True, "rows": [["abcdefgh12", "t", "button"]]}))
    assert app.unsubscribe_test(None) == {"ok": True, "rows": 1, "saved": False}
    assert app.settings.load()["unsubscribe"]["verified_url"] == URL


def test_test_and_check_need_a_url(app):
    for call in (app.unsubscribe_test, app.unsubscribe_check):
        with pytest.raises(server.ApiError) as err:
            call(None)
        assert err.value.status == 409


def test_fetch_rejects_other_urls(monkeypatch):
    _answer(monkeypatch, "{}")
    with pytest.raises(unsubscribe.UnsubError):
        unsubscribe.fetch("http://script.google.com/macros/s/x/exec", "k")
    with pytest.raises(unsubscribe.UnsubError):
        unsubscribe.fetch("https://evil.example/macros/s/x/exec", "k")


def test_fetch_never_lets_the_key_into_an_error_message(monkeypatch):
    def boom(url):
        raise unsubscribe.UnsubError(f"could not reach Google: reset while requesting {url}")

    monkeypatch.setattr(unsubscribe, "_get", boom)
    with pytest.raises(unsubscribe.UnsubError) as err:
        unsubscribe.fetch(URL, "secret-KEY_123")
    assert "secret-KEY_123" not in str(err.value) and "key=..." in str(err.value)


def test_watcher_applies_verifies_and_logs_a_repeated_error_once(settings, conn, monkeypatch):
    lead_id, code = _sent_lead(conn)
    settings.update({"unsubscribe": {"url": URL}})
    watcher = unsubscribe.Watcher(settings)
    _answer(monkeypatch, "<html>accounts.google.com sign in</html>")
    for _ in range(3):
        assert watcher.check()["ok"] is False
    warns = conn.execute("SELECT COUNT(*) FROM log WHERE level = 'warn' AND msg LIKE 'unsubscribe page:%'").fetchone()[0]
    assert warns == 1 and watcher.status()["error"] == unsubscribe.SIGN_IN_MSG
    _answer(monkeypatch, json.dumps({"ok": True, "rows": [[code, "t", "button"], ["nobody-knows-me", "t", "button"]]}))
    assert watcher.check()["applied"] == 1
    st = watcher.status()
    assert st["error"] == "" and st["found"] == 2 and st["applied_total"] == 1 and st["unknown"] == 1
    assert st["configured"] is True and st["verified"] is True and st["last_at"] and st["running"] is False
    assert store.get_lead(conn, lead_id)["stage"] == "opted_out"
    _answer(monkeypatch, "<html>accounts.google.com sign in</html>")
    watcher.check()  # the same error after a success is a new problem: logged again
    assert conn.execute("SELECT COUNT(*) FROM log WHERE msg LIKE 'unsubscribe page:%'").fetchone()[0] == 2


# ------------------------------------------------------------------------------------------------ settings / API
def test_url_validation_and_change_clears_verified(app):
    for bad in ("https://example.com/exec", "http://script.google.com/macros/s/x/exec",
                "https://script.google.com/macros/s/x/dev", "not a url", URL + "/exec"):
        with pytest.raises(server.ApiError) as err:
            app.save_settings({"unsubscribe": {"url": bad}})
        assert err.value.status == 400 and "ends in /exec" in str(err.value)
    app.save_settings({"unsubscribe": {"url": URL}})
    app.settings.update({"unsubscribe": {"verified_url": URL}})
    app.save_settings({"unsubscribe": {"url": URL}})  # same URL: stays verified
    assert app.settings.load()["unsubscribe"]["verified_url"] == URL
    other = "https://script.google.com/macros/s/OTHERURL12345/exec"
    app.save_settings({"unsubscribe": {"url": other}})
    cfg = app.settings.load()["unsubscribe"]
    assert cfg["url"] == other and cfg["verified_url"] == ""
    app.save_settings({"unsubscribe": {"url": ""}})
    assert app.settings.load()["unsubscribe"]["url"] == ""


def test_page_cannot_set_the_key_or_verified_url(app):
    key = app.settings.load()["unsubscribe"]["key"]
    app.save_settings({"unsubscribe": {"key": "x" * 30, "verified_url": URL, "test_token": "forged-token-123",
                                       "every_min": 45}})
    cfg = app.settings.load()["unsubscribe"]
    assert cfg["key"] == key and cfg["verified_url"] == "" and cfg["test_token"] == "" and cfg["every_min"] == 45
    with pytest.raises(server.ApiError):
        app.save_settings({"unsubscribe": {"every_min": 1}})


def test_key_is_generated_saved_and_masked(app, settings):
    key = settings.load()["unsubscribe"]["key"]
    assert len(key) >= 30 and settings.load()["unsubscribe"]["key"] == key  # saved, stable
    shown = app.settings.masked()["unsubscribe"]
    assert shown["key"] == f"set {config.MASK}{key[-4:]}" and key not in json.dumps(app.settings.masked())
    assert set(shown) == {"url", "key", "verified_url", "every_min", "test_token"}
    assert key not in helpdesk.scrub(f"failed with {key}", settings.load())


def test_script_endpoint_fills_key_and_escapes_the_business(app):
    business = 'Bob\'s "Shop" </script>é'
    app.settings.update({"sender": {"business": business}})
    key = app.settings.load()["unsubscribe"]["key"]
    text = app.unsubscribe_script(None)["script"]
    assert "__KEY__" not in text and "__BUSINESS__" not in text
    assert f"var KEY_ = {json.dumps(key)};" in text
    assert f"var BUSINESS_ = {json.dumps(business).replace(chr(60) + chr(47), chr(60) + chr(92) + chr(47))};" in text
    assert "</script>" not in text.split("var BUSINESS_")[1].split("\n")[0]
    for name in ("doGet", "doPost", "record"):
        assert f"function {name}(" in text
    for fn in re.findall(r"^function (\w+)\(", text, re.M):
        assert fn in ("doGet", "doPost", "record") or fn.endswith("_")
    assert "LockService" in text and "HtmlService" in text and "appendRow" in text and "esc_(BUSINESS_)" in text


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_script_is_valid_javascript(app, tmp_path):
    app.settings.update({"sender": {"business": 'Bob\'s "Shop"'}})
    path = tmp_path / "script.js"
    path.write_text(app.unsubscribe_script(None)["script"], encoding="utf-8")
    result = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_status_shape(app):
    info = app.status(None)["unsubscribe"]
    assert info == {"configured": False, "verified": False, "last_at": "", "found": 0, "applied_total": 0,
                    "unknown": 0, "error": "", "test_click_at": "", "running": False}
    app.settings.update({"unsubscribe": {"url": URL, "verified_url": URL}})
    info = app.status(None)["unsubscribe"]
    assert info["configured"] is True and info["verified"] is True


def test_check_endpoint_queues_a_check(app):
    class W:
        n = 0

        def add_request(self):
            W.n += 1

        def status(self):
            return {}

    app.unsub = W()
    app.settings.update({"unsubscribe": {"url": URL}})
    assert app.unsubscribe_check(None) == {"ok": True} and W.n == 1


# ------------------------------------------------------------------------------------------------ fix round: send path
def test_real_send_mail_keeps_list_unsubscribe_as_plain_text(monkeypatch):
    """S1: the long https link must not be turned into RFC 2047 encoded-words (default policy would do that)."""
    import email
    from email import policy

    wire: list[bytes] = []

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
            wire.append(msg.as_bytes())

    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeSMTP)
    smtp = {"host": "smtp.example.com", "port": 465, "from_email": "m1@example.com", "user": "u", "password": "p"}
    long_url = "https://script.google.com/macros/s/AKfycb" + "x" * 110 + "/exec"
    link = f"{long_url}?u=u0123456789abcdef01234567"
    mailer.send_mail(smtp, SENDER, "to@example.com", "s", "b", unsubscribe_url=link)
    assert b"=?utf-8?" not in wire[-1].split(b"\r\n\r\n")[0].split(b"\n\n")[0].replace(b"Subject", b"")
    parsed = email.message_from_bytes(wire[-1], policy=policy.default)
    assert parsed["List-Unsubscribe"] == f"<{link}>, <mailto:m1@example.com?subject=stop>"
    assert parsed["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    mailer.send_mail(smtp, SENDER, "to@example.com", "s", "b")  # no link: exactly as before
    assert email.message_from_bytes(wire[-1], policy=policy.default)["List-Unsubscribe"] == \
        "<mailto:m1@example.com?subject=stop>"


def test_a_failing_code_and_a_failing_log_write_still_send_the_email(conn, snd, monkeypatch):
    """S2: two database failures in a row must not park the lead as check_manually."""
    _mailbox(conn)
    msg_id = _message(conn, _lead(conn))

    def broken_token(*a, **k):
        raise RuntimeError("no code today")

    real_log = store.log

    def broken_log(c, level, msg, *a, **k):
        if "unsubscribe link left out" in msg:
            raise sqlite3.OperationalError("database is locked")
        return real_log(c, level, msg, *a, **k)

    monkeypatch.setattr(unsubscribe, "token_for", broken_token)
    monkeypatch.setattr(store, "log", broken_log)
    _send(snd, conn, msg_id, _cfg())
    assert len(snd.calls) == 1 and "unsubscribe_url" not in snd.calls[0] and snd.calls[0]["body"] == "Hi Sunrise team, hello."
    row = _row(conn, msg_id)
    assert row["status"] == "sent" and row["detail"] == "sent by email"


def test_test_email_goes_out_even_if_the_test_code_cannot_be_saved(conn, snd, settings, monkeypatch):
    _mailbox(conn)
    settings.update({"test_email": "me@example.com", "unsubscribe": {"url": URL, "verified_url": URL}})
    real_update = settings.update

    def failing_update(patch):
        if "test_token" in json.dumps(patch):
            raise OSError("disk is busy")
        return real_update(patch)

    monkeypatch.setattr(settings, "update", failing_update)
    snd._test_email("Reachout self-test.")
    assert len(snd.calls) == 1 and unsubscribe.CODE_RE.match(snd.calls[0]["unsubscribe_url"].split("?u=")[1])


def test_finishing_a_send_does_not_undo_an_unsubscribe_that_arrived_meanwhile(conn, snd):
    """D4: the code is applied while the email is 'sending'; the send then finishes."""
    _mailbox(conn)
    lead_id, code = _sent_lead(conn)
    msg_id = _message(conn, lead_id, kind="follow_up", status="sending")
    with conn:
        unsubscribe.apply_rows(conn, [[code, "t", "button"]])
    snd._finish(dict(_row(conn, msg_id)), store.get_lead(conn, lead_id), "sent", "sent by email")
    assert store.get_lead(conn, lead_id)["stage"] == "opted_out"
    assert _row(conn, msg_id)["status"] == "sent"
    other = _lead(conn, email="z@gmail.com", phone_e164="+919800026633", host="z.example", stage="approved")
    other_msg = _message(conn, other, status="sending")
    snd._finish(dict(_row(conn, other_msg)), store.get_lead(conn, other), "sent", "sent by email")
    assert store.get_lead(conn, other)["stage"] == "contacted"  # normal sends still move the stage


def test_new_codes_start_with_a_letter_and_use_only_letters_and_digits():
    for _ in range(200):
        code = unsubscribe.new_code()
        assert re.fullmatch(r"u[0-9a-f]{24}", code) and unsubscribe.CODE_RE.match(code)


# ------------------------------------------------------------------------------------------------ fix round: fetch
@pytest.mark.parametrize("bad", [
    "https://script.google.com/macros/s/AKx y12345/exec",  # a space
    "https://script.google.com/macros/s/AKfycbxTEST123#/exec",  # a fragment would swallow ?key=
    "https://script.google.com/macros/s/AKfycbxTEST123?x=1/exec",
    "https://script.google.com/macros/s/AKfycbxTEST123/../../x/exec",
    "https://script.google.com/macros/s/AKfycbxTEST123/exec?a=b",
    "https://script.google.com/macros/s/AKfycbxTEST123/exec/",
    "https://script.google.com/macros/s/short/exec",
    "https://script.google.com@evil.example/macros/s/AKfycbxTEST123/exec",
])
def test_odd_urls_are_refused(bad, app):
    assert unsubscribe.valid_url(bad) is False
    with pytest.raises(server.ApiError):
        app.save_settings({"unsubscribe": {"url": bad}})


def test_good_urls_are_accepted():
    assert unsubscribe.valid_url(URL)
    assert unsubscribe.valid_url("https://script.google.com/a/macros/example.com/s/AKfycbxTEST123/exec")


def test_a_broken_request_never_shows_the_key(monkeypatch):
    """F1: http.client errors carry the request path (with ?key=...): the message must be a fixed plain text."""
    import http.client

    def boom(self, req, *a, **k):
        raise http.client.InvalidURL("URL can't contain control characters. '/macros/s/x/exec?key=SECRETKEY123456'")

    monkeypatch.setattr(unsubscribe.urllib.request.OpenerDirector, "open", boom)
    with pytest.raises(unsubscribe.UnsubError) as err:
        unsubscribe.fetch(URL, "SECRETKEY123456")
    assert "SECRETKEY123456" not in str(err.value) and "key=" not in str(err.value)


def test_unexpected_errors_in_a_check_are_scrubbed_of_the_key(settings, monkeypatch):
    settings.update({"unsubscribe": {"url": URL}})
    key = settings.load()["unsubscribe"]["key"]

    def boom(url, k):
        raise RuntimeError(f"odd {key} failure")

    monkeypatch.setattr(unsubscribe, "fetch", boom)
    watcher = unsubscribe.Watcher(settings)
    out = watcher.check()
    assert out["ok"] is False and key not in out["error"] and key not in watcher.status()["error"]


def test_help_tips_match_the_right_messages():
    def ids(text: str) -> list[str]:
        return [tip["id"] for tip in helpdesk.tips_for(text)]

    assert "unsub_sign_in" in ids(unsubscribe.SIGN_IN_MSG)
    assert "unsub_sign_in" not in ids(unsubscribe.NOT_LIST_MSG) and "unsub_bad_script" in ids(unsubscribe.NOT_LIST_MSG)
    assert "unsub_bad_script" in ids(unsubscribe.NO_SHEET_MSG) and "unsub_sign_in" not in ids(unsubscribe.NO_SHEET_MSG)
    assert "unsub_wrong_key" in ids(unsubscribe.WRONG_KEY_MSG)


def test_blank_business_name_is_left_blank_in_the_script(app):
    app.settings.update({"sender": {"business": ""}})
    assert "var BUSINESS_ = \"\";" in app.unsubscribe_script(None)["script"]
    assert "this sender" not in app.unsubscribe_script(None)["script"]


def test_script_asks_for_the_current_sheet_only(app):
    assert app.unsubscribe_script(None)["script"].lstrip().startswith("/** @OnlyCurrentDoc */")


# ------------------------------------------------------------------------------------------------ fix round: watcher
def _wait_for(check, seconds: float = 5.0) -> bool:
    import time as _t

    end = _t.monotonic() + seconds
    while _t.monotonic() < end:
        if check():
            return True
        _t.sleep(0.02)
    return check()


def test_watcher_checks_a_freshly_pasted_url_at_once_and_follows_a_changed_interval(settings, monkeypatch):
    import threading

    clock = [0.0]
    ran: list[float] = []
    watcher = unsubscribe.Watcher(settings, first_delay=0.05)
    watcher._clock = lambda: clock[0]
    watcher.poll = 0.03
    monkeypatch.setattr(watcher, "check", lambda: ran.append(clock[0]) or {"ok": True})
    thread = threading.Thread(target=watcher.run, daemon=True)
    thread.start()
    try:
        clock[0] = 10.0  # the first pass: no address yet, so nothing runs
        import time as _t
        _t.sleep(0.3)
        assert ran == []
        settings.update({"unsubscribe": {"url": URL, "every_min": 1440}})  # pasted now: checked now
        assert _wait_for(lambda: len(ran) == 1)
        _t.sleep(0.2)
        assert len(ran) == 1  # a day-long interval: nothing more
        settings.update({"unsubscribe": {"every_min": 5}})
        clock[0] += 5 * 60 + 1  # the shorter interval counts from the last check, not from the old wait
        assert _wait_for(lambda: len(ran) == 2)
    finally:
        watcher.stop()
        thread.join(timeout=3)


# ------------------------------------------------------------------------------------------------ fix round: data
def test_unsubscribe_keeps_an_earlier_whatsapp_stop(conn):
    lead_id, code = _sent_lead(conn)
    store.set_stage(conn, lead_id, "opted_out")
    conn.execute("UPDATE leads SET reply_snippet = 'stop it', reply_channel = 'whatsapp', reply_at = '2026-11-01T10:00:00', "
                 "outcome_at = '2026-11-01T10:00:00' WHERE id = ?", (lead_id,))
    conn.commit()
    with conn:
        assert unsubscribe.apply_rows(conn, [[code, "t", "button"]])["applied"] == 1
    lead = store.get_lead(conn, lead_id)
    assert lead["stage"] == "opted_out" and lead["reply_snippet"] == "stop it" and lead["reply_channel"] == "whatsapp"
    assert lead["outcome_at"] == "2026-11-01T10:00:00" and lead["reply_at"] == "2026-11-01T10:00:00"
    assert store.is_dnc(conn, lead)
    assert conn.execute("SELECT COUNT(*) FROM unsub_events WHERE lead_id = ?", (lead_id,)).fetchone()[0] == 1


def test_unsubscribe_stops_an_interested_lead_but_keeps_its_words_and_says_so(conn):
    lead_id, code = _sent_lead(conn)
    store.set_stage(conn, lead_id, "interested")
    conn.execute("UPDATE leads SET reply_snippet = 'please call me', reply_channel = 'whatsapp', "
                 "reply_at = '2026-11-02T09:00:00' WHERE id = ?", (lead_id,))
    conn.commit()
    with conn:
        unsubscribe.apply_rows(conn, [[code, "t", "button"]])
    lead = store.get_lead(conn, lead_id)
    assert lead["stage"] == "opted_out" and lead["reply_snippet"] == "please call me"
    assert lead["reply_channel"] == "whatsapp" and lead["reply_at"] == "2026-11-02T09:00:00"
    assert any("was interested" in r[0] for r in conn.execute("SELECT msg FROM log"))


def test_leads_list_does_not_send_the_code_to_the_page(app, conn):
    lead_id, code = _sent_lead(conn)
    leads = app.leads(None)["leads"]
    assert leads and all("unsub_token" not in lead for lead in leads) and code not in json.dumps(leads)


# ------------------------------------------------------------------------------------------------ fix round: settings file
def test_an_unreadable_settings_file_is_never_overwritten_by_a_read(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"gemini": {"api_key": "KEEPME-123", "model": "x"', encoding="utf-8")  # cut off mid-way
    before = path.read_bytes()
    s = Settings(path)
    first = s.load()
    assert path.read_bytes() == before  # the read changed nothing
    key = first["unsubscribe"]["key"]
    assert key and s.load()["unsubscribe"]["key"] == key  # a key still exists, stable while the file is bad


def test_saving_over_a_corrupt_file_keeps_a_copy(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"gemini": {"api_key": "KEEPME-123"', encoding="utf-8")
    s = Settings(path)
    s.update({"test_email": "me@example.com"})
    assert json.loads(path.read_text(encoding="utf-8"))["test_email"] == "me@example.com"
    assert "KEEPME-123" in path.with_suffix(".bad").read_text(encoding="utf-8")


def test_a_missing_settings_file_still_gets_its_key_saved(tmp_path):
    path = tmp_path / "settings.json"
    s = Settings(path)
    key = s.load()["unsubscribe"]["key"]
    assert json.loads(path.read_text(encoding="utf-8"))["unsubscribe"]["key"]  # saved (protected on Windows)
    assert Settings(path).load()["unsubscribe"]["key"] == key


# ------------------------------------------------------------------------------------------------ fix round: page text
def _app_js() -> str:
    return (Path(config.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")


def test_page_text_for_the_setup_steps_and_the_unsubscribed_label():
    js = _app_js()
    for text in ("here and wait a minute", "hasn't verified this app", "then Allow", "Version: New version > Deploy",
                 "not from script.google.com", 'api("/api/unsubscribe/test", { url: typed })',
                 "lead.unsubscribed_at", "Unsubscribed with the email link, ", "Gmail's own Unsubscribe button may show an error",
                 "Click Authorize access", "Click the gear next to", "Never delete the deployment or the Sheet",
                 "Google asks for access to this spreadsheet only"):
        assert text in js, text
    assert 'if (await act(api("/api/settings", patch), "Settings saved")) loadSettings();' in js


# ------------------------------------------------------------------------------------------------ fix round 2: contract
def test_leads_list_shows_when_the_leads_own_code_was_applied(app, conn):
    lead_id, code = _sent_lead(conn)
    other, _ = _sent_lead(conn)
    assert {x["id"]: x["unsubscribed_at"] for x in app.leads(None)["leads"]} == {lead_id: "", other: ""}
    app.settings.update({"unsubscribe": {"test_token": "utesttesttest1"}})
    with conn:
        unsubscribe.apply_rows(conn, [[code, "t", "button"], ["utesttesttest1", "t", "button"]], "utesttesttest1")
    shown = {x["id"]: x["unsubscribed_at"] for x in app.leads(None)["leads"]}
    assert shown[lead_id] and shown[other] == ""  # the test code never counts


def test_test_link_with_the_text_from_the_box_saves_and_tests_it(app, monkeypatch):
    other = "https://script.google.com/macros/s/OTHERURL12345/exec"
    for bad in ("https://example.com/exec", "https://script.google.com/macros/s/AK x/exec", 5):
        with pytest.raises(server.ApiError) as err:
            app.unsubscribe_test({"url": bad})
        assert err.value.status == 400 and "ends in /exec" in str(err.value)
    app.settings.update({"unsubscribe": {"url": URL, "verified_url": URL}})
    _answer(monkeypatch, json.dumps({"ok": True, "rows": []}))
    assert app.unsubscribe_test({"url": URL}) == {"ok": True, "rows": 0, "saved": False}
    assert app.unsubscribe_test({"url": other}) == {"ok": True, "rows": 0, "saved": True}
    cfg = app.settings.load()["unsubscribe"]
    assert cfg["url"] == other and cfg["verified_url"] == other
    _answer(monkeypatch, json.dumps({"ok": False, "error": "wrong key"}))
    with pytest.raises(server.ApiError):
        app.unsubscribe_test({"url": URL})
    cfg = app.settings.load()["unsubscribe"]
    assert cfg["url"] == URL and cfg["verified_url"] == ""  # saved, but never verified by a failed test


def test_a_good_test_also_queues_a_check(app, monkeypatch):
    app.unsub = types.SimpleNamespace(add_request=lambda: asked.append(1))
    asked: list[int] = []
    app.settings.update({"unsubscribe": {"url": URL}})
    _answer(monkeypatch, json.dumps({"ok": True, "rows": []}))
    app.unsubscribe_test({})
    assert asked == [1]


def test_the_key_made_while_the_file_is_unreadable_is_the_one_saved_later(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{ broken", encoding="utf-8")
    s = Settings(path)
    key = s.load()["unsubscribe"]["key"]
    path.write_text("{}", encoding="utf-8")  # the file is fine again
    assert s.load()["unsubscribe"]["key"] == key
    assert Settings(path).load()["unsubscribe"]["key"] == key


# ------------------------------------------------------------------------------------------------ text link (html twin)
LINK = f"{URL}?u=u0123456789abcdef01234567"
SMTP = {"host": "smtp.example.com", "port": 465, "from_email": "m1@example.com", "user": "u", "password": "p"}


def _wire(monkeypatch, *args, send=None, **kw) -> bytes:
    """What send_mail hands to SMTP, with the clock and Message-ID frozen so two runs can be compared."""
    out: list[bytes] = []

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
            out.append(msg.as_bytes())

    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(mailer, "formatdate", lambda **k: "Sat, 28 Nov 2026 12:00:00 +0530")
    (send or mailer.send_mail)(SMTP, SENDER, "to@example.com", "Subject", *args, message_id="<fixed@example.com>", **kw)
    return out[-1]


def _parts(raw: bytes):
    import email
    from email import policy
    return email.message_from_bytes(raw, policy=policy.default)


def test_to_html_escapes_keeps_line_breaks_and_has_one_link():
    body = 'Hi <b>"Sun" & rise</b>\nline two\r\nसमय चांगला आहे, नमस्ते\n\nAsha'
    link = f'{URL}?u=abc&x="1"'
    out = unsubscribe.to_html(body, link)
    assert out.startswith('<html><head><meta charset="utf-8"></head><body>') and out.endswith("</body></html>")
    assert "&lt;b&gt;&quot;Sun&quot; &amp; rise&lt;/b&gt;" in out and "<b>" not in out
    assert "<br>\nline two<br>\nसमय चांगला आहे, नमस्ते<br>\n<br>\nAsha<br>\n<br>\nOr <a href=" in out
    assert out.count("<a ") == 1 and out.count("<") == out.count(">")
    assert f'<a href="{URL}?u=abc&amp;x=&quot;1&quot;">unsubscribe with one click</a>.</body></html>' in out
    for bad in ("<style", "<font", "<img", "style="):
        assert bad not in out


def test_to_html_keeps_indents_and_runs_of_spaces():
    out = unsubscribe.to_html("   indented\na  b   c\n\tTabbed here\nsingle spaces stay", LINK)
    assert "<br>\n".join(["&nbsp;&nbsp;&nbsp;indented", "a &nbsp;b &nbsp;&nbsp;c",
                          "&nbsp;&nbsp;&nbsp;&nbsp;Tabbed here", "single spaces stay"]) in out
    assert "<style" not in out and "style=" not in out and "white-space" not in out


def test_to_html_breaks_lines_only_where_the_text_part_does():
    odd = "one\x0btwo\x0cthree\x1cfour\x85five\u2028six\u2029seven"
    out = unsubscribe.to_html(f"{odd}\rnext\r\nlast\nend", LINK)
    assert f"<br>\n{odd}<br>\n" not in out
    assert odd in out.replace("&nbsp;", " ")  # one line: no <br> inside it
    assert out.count("<br>\n") == 3 + 2  # three real breaks in the body + the blank line before the link
    assert "next<br>\nlast<br>\nend<br>\n<br>\nOr <a " in out
    # and the plain part really does break a lone CR but nothing else (mirrors the mailer)
    from email.message import EmailMessage
    m = EmailMessage()
    m.set_content(f"{odd}\rnext", charset="utf-8")
    assert m.get_content() == f"{odd}\nnext\n"


def test_to_html_ends_with_a_full_stop_after_the_link():
    out = unsubscribe.to_html("Hello", LINK)
    assert out.endswith(f'Or <a href="{LINK}">unsubscribe with one click</a>.</body></html>')
    assert unsubscribe.add_line("Hello", LINK).endswith(f"one click: {LINK}")  # the text line is unchanged


def _body_links(out: str) -> list[str]:
    """The <a ...>...</a> pieces of an html twin, without the final unsubscribe one."""
    import re as _re
    return _re.findall(r'<a href="[^"]*">[^<]*</a>', out)[:-1]


def test_to_html_links_the_signature_website_with_https():
    out = unsubscribe.to_html("Regards\n+91 98500 00000 | faihan@yaemail.store | www.yaedigital.com", LINK)
    assert '| <a href="https://www.yaedigital.com">www.yaedigital.com</a><br>' in out
    assert "faihan@yaemail.store |" in out and _body_links(out) == ['<a href="https://www.yaedigital.com">www.yaedigital.com</a>']
    assert out.count("<a ") == 2


def test_to_html_escapes_the_ampersand_in_a_link_and_keeps_scheme_case():
    out = unsubscribe.to_html("See https://x.com/a?b=1&c=2 now\nHTTP://Example.com/Path ok", LINK)
    assert '<a href="https://x.com/a?b=1&amp;c=2">https://x.com/a?b=1&amp;c=2</a> now' in out
    assert '<a href="HTTP://Example.com/Path">HTTP://Example.com/Path</a> ok' in out


def test_to_html_leaves_trailing_punctuation_outside_the_link():
    out = unsubscribe.to_html("Visit www.x.com.\n(see www.x.com)\nwww.x.com, or www.y.org!?", LINK)
    a = '<a href="https://www.x.com">www.x.com</a>'
    assert f"Visit {a}.<br>" in out and f"(see {a})<br>" in out and f"{a}, or " in out
    assert '<a href="https://www.y.org">www.y.org</a>!?<br>' in out


def test_to_html_keeps_a_closing_bracket_that_belongs_to_the_address():
    out = unsubscribe.to_html("https://x.com/a_(b) and (https://x.com/a)", LINK)
    assert '<a href="https://x.com/a_(b)">https://x.com/a_(b)</a> and (<a href="https://x.com/a">https://x.com/a</a>)' in out


def test_to_html_does_not_link_emails_bare_domains_or_lone_www():
    for text in ("info@www.x.com", "abc.www.x.com", "Node.js", "yaedigital.com", "www.", "www., end", "www.x", "a/www.x.com",
                 "https://", "awww.x.com"):
        out = unsubscribe.to_html(text, LINK)
        assert out.count("<a ") == 1, text


def test_to_html_quotes_and_brackets_around_an_address_stay_outside_the_link():
    out = unsubscribe.to_html('Go to "www.x.com" or <www.x.com> or \'www.x.com\'', LINK)
    assert _body_links(out) == ['<a href="https://www.x.com">www.x.com</a>'] * 3
    assert '&quot;<a href="https://www.x.com">www.x.com</a>&quot;' in out
    assert '&lt;<a href="https://www.x.com">www.x.com</a>&gt;' in out
    assert out.count("<") == out.count(">")
    for a in _body_links(out):
        assert "&quot;" not in a and "&lt;" not in a and "&#x27;" not in a


def test_to_html_keeps_devanagari_text_outside_the_link():
    out = unsubscribe.to_html("वेबसाइट: www.yaedigital.com पहा\nhttps://x.com/पहा", LINK)
    assert 'वेबसाइट: <a href="https://www.yaedigital.com">www.yaedigital.com</a> पहा<br>' in out
    assert '<a href="https://x.com/">https://x.com/</a>पहा' in out


def test_to_html_spaces_around_a_link_still_become_nbsp():
    out = unsubscribe.to_html("   www.x.com  b   www.y.com\n\tsee  www.x.com", LINK)
    a, b = '<a href="https://www.x.com">www.x.com</a>', '<a href="https://www.y.com">www.y.com</a>'
    assert f"&nbsp;&nbsp;&nbsp;{a} &nbsp;b &nbsp;&nbsp;{b}<br>" in out
    assert f"&nbsp;&nbsp;&nbsp;&nbsp;see &nbsp;{a}<br>" in out


def test_to_html_without_a_web_address_has_exactly_one_link():
    out = unsubscribe.to_html("Hi there\nPlease reply to info@yaedigital.com", LINK)
    assert out.count("<a ") == 1 and out.count("</a>") == 1


def test_to_html_does_not_link_addresses_with_an_at_sign_in_the_host():
    for text in ("www.john@gmail.com", "https://user@evil.com", "http://a@b.com/x", "Mail www.john@gmail.com now"):
        assert unsubscribe.to_html(text, LINK).count("<a ") == 1, text
    out = unsubscribe.to_html("https://x.com/a@b and www.x.com/?e=a@b", LINK)
    assert len(_body_links(out)) == 2  # an @ after the first / ? # is fine


def test_to_html_splits_addresses_joined_by_comma_or_semicolon():
    a, b = '<a href="https://www.a.com">www.a.com</a>', '<a href="https://www.b.com">www.b.com</a>'
    assert f"{a},{b}<br>" in unsubscribe.to_html("www.a.com,www.b.com", LINK)
    out = unsubscribe.to_html("www.x.com;www.y.com and HTTPS://q.com,Http://r.com", LINK)
    assert _body_links(out)[:2] == ['<a href="https://www.x.com">www.x.com</a>', '<a href="https://www.y.com">www.y.com</a>']
    assert len(_body_links(out)) == 4 and ";<a " in out
    assert len(_body_links(unsubscribe.to_html("a.com,b.com and www.a.com,b", LINK))) == 1


def test_to_html_links_a_second_address_after_a_shortened_match():
    out = unsubscribe.to_html('"www.x.com"https://y.com', LINK)
    assert '&quot;<a href="https://www.x.com">www.x.com</a>&quot;<a href="https://y.com">https://y.com</a><br>' in out
    out = unsubscribe.to_html("<www.a.com>,www.b.com  www.c.com", LINK)
    assert len(_body_links(out)) == 3 and "&gt;,<a href=\"https://www.b.com\">www.b.com</a> &nbsp;<a " in out
    assert out.count("<") == out.count(">")


def test_real_mail_signature_link_survives_encoding_and_plain_part_is_unchanged(monkeypatch):
    body = "Regards\nFaihan\n+91 98500 00000 | faihan@yaemail.store | www.yaedigital.com"
    msg = _parts(_wire(monkeypatch, unsubscribe.add_line(body, LINK), unsubscribe_url=LINK,
                       html=unsubscribe.to_html(body, LINK)))
    plain, html_text = (p.get_content() for p in list(msg.iter_parts())[:2])
    assert '| <a href="https://www.yaedigital.com">www.yaedigital.com</a><br>' in html_text
    assert html_text.endswith(f'Or <a href="{LINK}">unsubscribe with one click</a>.</body></html>\n')
    assert plain.rstrip("\n") == unsubscribe.add_line(body, LINK) and "<a " not in plain
    assert "| www.yaedigital.com\n" in plain


def test_real_mail_html_part_shows_odd_text_right(monkeypatch):
    body = 'Hi <script>alert("x")</script> & "q"\n   indented\na  b\nline\u2028same line\nमराठी मजकूर'
    msg = _parts(_wire(monkeypatch, unsubscribe.add_line(body, LINK), unsubscribe_url=LINK,
                       html=unsubscribe.to_html(body, LINK)))
    html_text = list(msg.iter_parts())[1].get_content()
    assert "<script>" not in html_text and "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; &quot;q&quot;" in html_text
    assert "<br>\n&nbsp;&nbsp;&nbsp;indented<br>\na &nbsp;b<br>\nline\u2028same line<br>\nमराठी मजकूर<br>\n<br>\n" in html_text
    assert html_text.endswith(f'Or <a href="{LINK}">unsubscribe with one click</a>.</body></html>\n')


def test_multipart_alternative_with_plain_first_and_html_second(monkeypatch):
    body = "Hi Sunrise team,\nनमस्ते\n\nAsha"
    plain_text = unsubscribe.add_line(body, LINK)
    msg = _parts(_wire(monkeypatch, plain_text, unsubscribe_url=LINK, html=unsubscribe.to_html(body, LINK)))
    assert msg.get_content_type() == "multipart/alternative"
    kids = list(msg.iter_parts())
    assert [k.get_content_type() for k in kids] == ["text/plain", "text/html"]
    assert kids[0].get_content().rstrip("\n") == plain_text
    assert all(k.get_content_charset() == "utf-8" for k in kids)
    html_text = kids[1].get_content()
    assert "नमस्ते" in html_text and html_text.count("<a ") == 1
    assert msg["List-Unsubscribe"] == f"<{LINK}>, <mailto:m1@example.com?subject=stop>"
    assert msg["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"


def test_plain_part_is_byte_for_byte_what_goes_out_today(monkeypatch):
    """The text/plain part keeps the headers and bytes the single-part email had (same encoding too)."""
    from email.message import EmailMessage
    from email import policy

    body = unsubscribe.add_line("Hi Sunrise team,\nनमस्ते\n\nAsha", LINK)
    old = EmailMessage(policy=policy.default.clone(max_line_length=998))
    old.set_content(body, charset="utf-8")
    new = _parts(_wire(monkeypatch, body, unsubscribe_url=LINK, html="<html></html>")).get_payload(0)
    for name in ("Content-Type", "Content-Transfer-Encoding"):
        assert new[name] == old[name]
    assert new.get_payload() == old.get_payload()  # the encoded text itself, byte for byte
    assert new.get_content() == old.get_content()


def test_no_html_part_without_a_verified_link(monkeypatch):
    msg = _parts(_wire(monkeypatch, "Hello"))
    assert msg.get_content_type() == "text/plain" and not msg.is_multipart()
    # an html text alone (no link) is ignored too
    assert _wire(monkeypatch, "Hello", html="<html></html>") == _wire(monkeypatch, "Hello")


def test_plain_only_mail_is_identical_to_the_deployed_mailer(monkeypatch):
    import importlib.util

    deployed = Path("C:/Reachout/tools/reachout/reachout/mailer.py")
    if not deployed.exists():
        pytest.skip("no deployed copy")
    spec = importlib.util.spec_from_file_location("deployed_mailer", deployed)
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    monkeypatch.setattr(old, "formatdate", lambda **k: "Sat, 28 Nov 2026 12:00:00 +0530")
    for kw in ({}, {"in_reply_to": "<a@x>"}):
        mine = _wire(monkeypatch, "Hello नमस्ते", **kw)
        theirs = _wire(monkeypatch, "Hello नमस्ते", send=old.send_mail, **kw)
        assert mine == theirs


def test_sender_passes_the_html_twin_and_keeps_the_stored_body(conn, snd):
    _mailbox(conn)
    lead_id = _lead(conn)
    approved = "Hi Sunrise team, <hello> & bye.\n\nAsha, CareWeb"
    msg_id = _message(conn, lead_id, body=approved)
    _send(snd, conn, msg_id, _cfg())
    call = snd.calls[0]
    assert call["html"] == unsubscribe.to_html(approved, call["unsubscribe_url"])
    assert "&lt;hello&gt; &amp; bye." in call["html"]
    assert call["body"] == unsubscribe.add_line(approved, call["unsubscribe_url"])
    assert _row(conn, msg_id)["body"] == approved


def test_follow_up_gets_html_and_keeps_threading(conn, snd):
    _mailbox(conn)
    lead_id = _lead(conn)
    _send(snd, conn, _message(conn, lead_id), _cfg())
    follow = _message(conn, lead_id, kind="follow_up", body="Following up.")
    _send(snd, conn, follow, _cfg())
    first_call, call = snd.calls
    assert call["html"].endswith("</a>.</body></html>") and call["in_reply_to"] == "<ref1@example.com>"
    assert set(call) == set(first_call) | {"in_reply_to"}


def test_no_html_without_a_verified_link_in_the_sender(conn, snd):
    _mailbox(conn)
    _send(snd, conn, _message(conn, _lead(conn)), _cfg(verified=""))
    assert "html" not in snd.calls[0] and "unsubscribe_url" not in snd.calls[0]


def test_test_email_gets_html_and_warmup_mail_does_not(conn, snd, settings):
    _mailbox(conn)
    settings.update({"test_email": "me@example.com", "unsubscribe": {"url": URL, "verified_url": URL}})
    snd._test_email("Reachout self-test.")
    call = snd.calls[0]
    assert call["html"] == unsubscribe.to_html("Reachout self-test.", call["unsubscribe_url"])
    import inspect
    assert "html" not in inspect.getsource(mailwork)  # warm-up mails never pass an html part
