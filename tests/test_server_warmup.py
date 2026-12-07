"""Warm-up list routes through the App methods (temp DB, no network, no real mail)."""

import queue
import types
from pathlib import Path

import pytest

from reachout import mailwork, server, store
from reachout.config import Settings


class FakeSender:
    def snapshot(self) -> dict:
        return {"mb_next_due": {}}


@pytest.fixture
def app(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    store.init(tmp_path / "reachout.db")
    monkeypatch.setattr(mailwork, "domain_hint", lambda email: "" if not email.endswith("@nomx.invalid") else "no mx")
    return server.App(Settings(tmp_path / "settings.json"), FakeSender(),
                      types.SimpleNamespace(jobs=queue.Queue(), current=""), "tok", 1, None)


def test_add_list_toggle_delete(app):
    out = app.warmup_list_add({"text": "a@gmail.test, bad, b@nomx.invalid\nc@gmail.test"})
    assert out["added"] == 2
    reasons = {r["email"]: r["reason"] for r in out["refused"]}
    assert set(reasons) == {"bad", "b@nomx.invalid"}
    got = app.warmup_list_get({})
    assert got["total"] == 2 and got["manual"] is True and got["rows"][0]["sent_7d"] == 0
    first = got["rows"][0]["id"]
    app.warmup_list_action(None, str(first), "disable")
    assert app.warmup_list_get({})["rows"][0]["enabled"] == 0
    app.warmup_list_action(None, str(first), "enable")
    assert app.warmup_list_get({})["rows"][0]["enabled"] == 1
    app.warmup_list_action(None, str(first), "delete")
    assert app.warmup_list_get({})["total"] == 1


def test_search_and_offset(app):
    app.warmup_list_add({"text": " ".join(f"u{i:03d}@gmail.test" for i in range(150))})
    assert len(app.warmup_list_get({})["rows"]) == 100
    assert len(app.warmup_list_get({"offset": "100"})["rows"]) == 50
    assert app.warmup_list_get({"search": "u007"})["total"] == 1
    assert app.warmup_list_get({"offset": "junk"})["offset"] == 0


def test_errors(app):
    with pytest.raises(server.ApiError):
        app.warmup_list_add({"text": "  "})
    with pytest.raises(server.ApiError):
        app.warmup_list_add(None)
    with pytest.raises(server.ApiError) as e:
        app.warmup_list_action(None, "999", "delete")
    assert e.value.status == 404


def test_today_and_manual_setting(app):
    assert app.warmup_today_get(None) == {"rows": []}
    app.save_settings({"warmup": {"manual": False}})
    assert app.warmup_list_get({})["manual"] is False
    assert app.settings.load()["warmup"]["manual"] is False


def test_oversized_paste_is_refused_not_cut(app):
    with pytest.raises(server.ApiError) as e:
        app.warmup_list_add({"text": "a@b.com " * 100_000})
    assert e.value.status == 400 and "Too many" in str(e.value)


def test_warmup_now_route_queues_the_command(app):
    app.mailworker = types.SimpleNamespace(commands=queue.Queue())
    assert app.warmup_now({}) == {"ok": True}
    assert app.mailworker.commands.get_nowait() == ("warmup_now", None)
    assert any(m == "POST" and p.fullmatch("/api/warmup_now") for m, p, _ in app.routes)


def test_warmup_now_without_mail_helper_is_409(app):
    with pytest.raises(server.ApiError) as err:
        app.warmup_now({})
    assert err.value.status == 409
