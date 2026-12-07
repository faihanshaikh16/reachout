"""Learning routes, reject reasons, core_final on save, settings checks, start-up fixes (temp DB, no network)."""

import json
import queue
import threading
import types
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from reachout import learning, server, steer, store, writer
from reachout.config import Settings

SENDER = {"name": "Asha", "business": "CareWeb", "city": "Pune"}


class FakeSender:
    def snapshot(self) -> dict:
        return {"mb_next_due": {}}


class FakeLearner:
    def __init__(self) -> None:
        self.calls: list = []

    def add_request(self, market=None, force=False, segment=None) -> None:
        self.calls.append((market, force))

    def status(self) -> dict:
        return {"running": False, "last": None}

    def stop(self) -> None:
        pass


@pytest.fixture
def app(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    store.init(tmp_path / "reachout.db")
    a = server.App(Settings(tmp_path / "settings.json"), FakeSender(),
                   types.SimpleNamespace(jobs=queue.Queue(), current=""), "tok", 1, None, learner=FakeLearner())
    a.settings.update({"sender": SENDER})
    return a


def _lead(country: str = "") -> int:
    with store.db() as conn, conn:
        cur = conn.execute("INSERT INTO leads (source, name, stage, country, created_at, updated_at) "
                           "VALUES ('test', 'Sunrise School', 'drafted', ?, 'now', 'now')", (country,))
        return int(cur.lastrowid)


def _msg(lead_id: int, kind: str = "first", ai_body: str = "AI text", core: str = "core text") -> int:
    with store.db() as conn, conn:
        cur = conn.execute(
            "INSERT INTO messages (lead_id, kind, channel, body, source, status, created_at, ai_body, ai_subject, core) "
            "VALUES (?, ?, 'whatsapp', 'AI text', 'ai', 'draft', 'now', ?, 'subj', ?)", (lead_id, kind, ai_body, core))
        return int(cur.lastrowid)


def _row(message_id: int):
    with store.db() as conn:
        return conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()


def test_save_first_sets_core_final(app, monkeypatch):
    seen = []
    monkeypatch.setattr(steer, "core_final", lambda a, c, n: seen.append((a, c, n)) or "FINAL")
    mid = _msg(_lead())
    app.message({"body": "My own words"}, str(mid), "save")
    assert seen == [("AI text", "core text", "My own words")]
    row = _row(mid)
    assert row["core_final"] == "FINAL" and row["ai_body"] == "AI text" and row["core"] == "core text"
    assert row["body"] == "My own words"


def test_save_without_ai_body_or_followup_leaves_core_final_empty(app, monkeypatch):
    monkeypatch.setattr(steer, "core_final", lambda a, c, n: "FINAL")
    manual = _msg(_lead(), ai_body="")
    follow = _msg(_lead(), kind="follow_up")
    app.message({"body": "edited one"}, str(manual), "save")
    app.message({"body": "edited two"}, str(follow), "save")
    assert _row(manual)["core_final"] == "" and _row(follow)["core_final"] == ""


def test_reject_with_and_without_reason(app):
    lead = _lead()
    a, b = _msg(lead), _msg(lead)
    app.message({"reason": "  too   pushy \n at start " + "x" * 400}, str(a), "reject")
    app.message({}, str(b), "reject")
    ra, rb = _row(a), _row(b)
    assert ra["status"] == "rejected" and ra["detail"] == "rejected by you"
    assert ra["reject_reason"].startswith("too pushy at start") and len(ra["reject_reason"]) == 300
    assert rb["status"] == "rejected" and rb["reject_reason"] == "" and rb["detail"] == "rejected by you"
    with store.db() as conn:
        assert store.get_lead(conn, lead)["stage"] == "ready"


def test_learning_get_shape(app, monkeypatch):
    out = app.learning_get({})
    assert out["on"] is True and set(out["markets"]) == {"india", "intl"} and out["learner"]["running"] is False
    monkeypatch.setattr(learning, "summary", lambda conn, settings=None, running=False, segment="local": {"on": False, "running": running})
    assert app.learning_get({})["on"] is False


def test_review_route_guards_and_request(app, monkeypatch):
    app.settings.update({"learning": {"on": False}})
    with pytest.raises(server.ApiError) as exc:
        app.learning_review({})
    assert exc.value.status == 409 and "switched off" in str(exc.value)
    app.settings.update({"learning": {"on": True}})
    monkeypatch.setattr(writer, "configured", lambda cfg: [])
    with pytest.raises(server.ApiError) as exc:
        app.learning_review({})
    assert exc.value.status == 409 and "AI key" in str(exc.value)
    monkeypatch.setattr(writer, "configured", lambda cfg: ["gemini"])
    with pytest.raises(server.ApiError) as exc:
        app.learning_review({"market": "mars"})
    assert exc.value.status == 400
    assert app.learning_review({"market": "intl"}) == {"ok": True}
    assert app.learning_review({}) == {"ok": True}
    assert app.learner.calls == [("intl", True), (None, True)]
    app.learner = None
    with pytest.raises(server.ApiError) as exc:
        app.learning_review({})
    assert exc.value.status == 503


def test_lessons_add_toggle_delete(app):
    out = app.lesson_add({"market": "india", "text": "Keep it short"})
    lid = str(out["id"])
    assert app.lesson_action({}, lid, "off") == {"ok": True}
    with store.db() as conn:
        assert conn.execute("SELECT status FROM lessons WHERE id = ?", (lid,)).fetchone()[0] == "off"
    app.lesson_action({}, lid, "on")
    app.lesson_action({}, lid, "delete")
    with store.db() as conn:
        assert conn.execute("SELECT status FROM lessons WHERE id = ?", (lid,)).fetchone()[0] == "deleted"
    with pytest.raises(server.ApiError) as exc:
        app.lesson_action({}, "9999", "on")
    assert exc.value.status == 404
    with pytest.raises(server.ApiError) as exc:
        app.lesson_add({"market": "india", "text": "   "})
    assert exc.value.status == 400
    with pytest.raises(server.ApiError) as exc:
        app.lesson_add({"market": "moon", "text": "x"})
    assert exc.value.status == 400


def test_settings_learning_and_scraper(app):
    out = app.save_settings({"learning": {"on": False, "every_days": 14}, "scraper": {"folder": "D:\\x", "url": "http://h"}})
    assert out["learning"] == {"on": False, "every_days": 14} and out["scraper"]["folder"] == "D:\\x"
    for bad in ({"learning": {"every_days": 0}}, {"learning": {"every_days": 61}}, {"learning": {"every_days": "7"}},
                {"learning": {"on": "yes"}}, {"learning": 5}, {"scraper": {"folder": 5}}, {"scraper": "x"}):
        with pytest.raises(server.ApiError) as exc:
            app.save_settings(bad)
        assert exc.value.status == 400
    assert app.settings.load()["learning"]["every_days"] == 14


def test_leads_carry_market_and_no_ai_fields(app):
    india, abroad = _lead(""), _lead("US")
    _msg(india)
    leads = {r["id"]: r for r in app.leads({})["leads"]}
    assert leads[india]["market"] == "india" and leads[abroad]["market"] == "intl" and leads[abroad]["country"] == "US"
    msg = leads[india]["messages"][0]
    assert "ai_body" not in msg and "ai_subject" not in msg and msg["core"] == "core text"


def test_startup_fixes_logs_count_and_swallows_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    store.init(tmp_path / "reachout.db")
    seen = []
    monkeypatch.setattr(writer, "strip_place_from_unsent", lambda conn, city: seen.append(city) or 3, raising=False)
    server._startup_fixes({"sender": {"city": "Pune"}})
    assert seen == ["Pune"]
    with store.db() as conn:
        assert any("removed the place from 3 unsent" in r["msg"] for r in conn.execute("SELECT msg FROM log"))

    def boom(conn, city):
        raise RuntimeError("kaput")

    monkeypatch.setattr(writer, "strip_place_from_unsent", boom, raising=False)
    server._startup_fixes({"sender": {"city": "Pune"}})  # must not raise
    with store.db() as conn:
        assert any("kaput" in r["msg"] for r in conn.execute("SELECT msg FROM log"))


def test_tokenless_post_to_new_routes_is_refused(app):
    class H(server.Handler):
        pass

    H.app = app
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
    port = httpd.server_address[1]
    app.port = port
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        def post(path: str, token: str | None) -> int:
            headers = {"Content-Type": "application/json"}
            if token:
                headers["X-Reachout-Token"] = token
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", json.dumps({"market": "india", "text": "x"}).encode(),
                                         headers, method="POST")
            try:
                return urllib.request.urlopen(req).status
            except urllib.error.HTTPError as exc:
                return exc.code

        assert post("/api/lessons", None) == 403
        assert post("/api/learning/review", None) == 403
        assert post("/api/lessons/1/on", "wrong") == 403
        assert post("/api/lessons", "tok") == 200
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_startup_fixes_also_tries_the_old_default_city(tmp_path, monkeypatch):
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    store.init(tmp_path / "reachout.db")
    seen = []
    monkeypatch.setattr(writer, "strip_place_from_unsent", lambda conn, city: seen.append(city) or 0, raising=False)
    server._startup_fixes({"sender": {"city": "India"}})  # Settings city changed since the drafts were made
    assert seen == ["India", "Pune"]
