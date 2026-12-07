"""POST /api/help and /api/ai_test through the App methods (temp DB, no network, no real AI)."""

import queue
import types
from pathlib import Path

import pytest

from reachout import helpdesk, server, store, writer
from reachout.config import MASK, Settings


class FakeWorker:
    def __init__(self) -> None:
        self.commands: queue.Queue = queue.Queue()

    def snapshot(self) -> dict:
        return {"busy": "", "last_test": ""}


class FakeSender:
    def snapshot(self) -> dict:
        return {"mb_next_due": {}}


@pytest.fixture
def app(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    store.init(tmp_path / "reachout.db")
    monkeypatch.setattr(server, "mailbox_stats", lambda conn, now, worker=None: {})
    return server.App(Settings(tmp_path / "settings.json"), FakeSender(),
                      types.SimpleNamespace(jobs=queue.Queue(), current=""), "tok", 1, FakeWorker())


def test_help_tips_only(app, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the AI must not be called")
    monkeypatch.setattr(helpdesk, "ask_ai", boom)
    out = app.help({"text": "SMTP error 535 authentication failed", "ask_ai": False})
    assert "ai" not in out and out["tips"]
    assert {"id", "title", "steps"} <= set(out["tips"][0])


def test_help_needs_text(app):
    with pytest.raises(server.ApiError) as err:
        app.help({"text": "  "})
    assert err.value.status == 400


def test_help_text_is_scrubbed_before_the_ai(app, monkeypatch):
    app.settings.update({"groq": {"api_key": "gsk_supersecretvalue12345"}})
    seen = {}

    def fake(cfg, text, state):
        seen["text"] = text
        return {"cause": "c", "steps": ["s"], "if_not_fixed": "f", "provider": "groq"}
    monkeypatch.setattr(helpdesk, "ask_ai", fake)
    out = app.help({"text": "failed with key gsk_supersecretvalue12345", "ask_ai": True})
    assert out["ai"]["provider"] == "groq"
    assert "supersecret" not in seen["text"] and "***" in seen["text"]


def test_help_rate_limit(app, monkeypatch):
    monkeypatch.setattr(helpdesk, "ask_ai", lambda *a: {"cause": "", "steps": [], "if_not_fixed": "", "provider": "x"})
    app.help({"text": "boom", "ask_ai": True})
    with pytest.raises(server.ApiError) as err:
        app.help({"text": "boom", "ask_ai": True})
    assert err.value.status == 429
    assert "wait a few seconds" in str(err.value)
    assert app.help({"text": "boom", "ask_ai": False})["tips"] is not None  # tips are never limited


def test_help_no_ai_gives_plain_400(app, monkeypatch):
    def none(*a):
        raise writer.AiError("No AI key is set (HTTP 401)")
    monkeypatch.setattr(helpdesk, "ask_ai", none)
    with pytest.raises(server.ApiError) as err:
        app.help({"text": "boom", "ask_ai": True})
    assert err.value.status == 400
    assert "could not answer" in str(err.value)


def test_ai_test_one_result_per_configured_provider(app, monkeypatch):
    assert app.ai_test({}) == {"results": []}
    app.settings.update({"groq": {"api_key": "gsk_abcdefghijklmnop"}, "gemini": {"api_key": "AIzaSyAAAAAAAAAAAAAAAAAAAAAA"}})
    monkeypatch.setattr(writer, "test_provider", lambda cfg, p: (
        {"provider": p, "label": p.title(), "model": "m", "ok": True, "message": "works"} if p == "groq"
        else {"provider": p, "label": p.title(), "model": "m", "ok": False, "message": "Gemini HTTP 429 quota"}))
    results = app.ai_test({})["results"]
    assert [r["provider"] for r in results] == ["gemini", "groq"]
    assert results[0]["ok"] is False and isinstance(results[0]["tips"], list)
    assert results[1]["tips"] == []


def test_settings_save_new_provider_keeps_masked_key(app):
    app.save_settings({"groq": {"api_key": "gsk_realsecretvalue1234", "model": "openai/gpt-oss-20b"}})
    shown = app.settings.masked()["groq"]["api_key"]
    assert shown.startswith("set ") and MASK in shown and "realsecret" not in shown
    app.save_settings({"groq": {"api_key": shown, "model": "other-model"}})  # the browser sends the mask back
    assert app.settings.load()["groq"]["api_key"] == "gsk_realsecretvalue1234"
    assert app.settings.load()["groq"]["model"] == "other-model"
    assert app.status(None)["ai_key"] is True
