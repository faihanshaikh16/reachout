"""Bulk approve and draft only_ready through the App methods (temp DB, no network, no real sends)."""

import queue
import types
from pathlib import Path

import pytest

from reachout import importers, server, store
from reachout.config import Settings

SENDER = {"name": "Asha", "business": "CareWeb", "city": "Pune"}
_n = {"i": 0}


class FakeSender:
    def snapshot(self) -> dict:
        return {"mb_next_due": {}}


class FakeDrafter:
    def __init__(self) -> None:
        self.jobs, self.current, self.added = queue.Queue(), "", []

    def add(self, lead_id: int) -> bool:
        self.added.append(lead_id)
        return True


@pytest.fixture
def app(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    store.init(tmp_path / "reachout.db")
    a = server.App(Settings(tmp_path / "settings.json"), FakeSender(),
                   FakeDrafter(), "tok", 1, None)
    a.settings.update({"sender": SENDER})
    return a


def _lead(stage: str = "drafted") -> int:
    _n["i"] += 1
    with store.db() as conn, conn:
        return importers._insert(conn, {
            "source": "test", "name": f"Biz {_n['i']}", "category": "school", "city": "Pune", "website": "", "host": "",
            "phone_raw": "+91 98000 26600", "phone_e164": f"+9198000{_n['i']:05d}0", "phone_type": "mobile",
            "email": "", "findings": [], "language": "en", "stage": stage})


def _msg(lead_id: int, status: str = "draft", kind: str = "first") -> int:
    with store.db() as conn, conn:
        return conn.execute(
            "INSERT INTO messages (lead_id, kind, channel, body, source, status, created_at) "
            "VALUES (?, ?, 'whatsapp', 'Hi there', 'ai', ?, 'now')", (lead_id, kind, status)).lastrowid


def _status(mid: int) -> str:
    with store.db() as conn:
        return conn.execute("SELECT status FROM messages WHERE id = ?", (mid,)).fetchone()[0]


def _stage(lid: int) -> str:
    with store.db() as conn:
        return conn.execute("SELECT stage FROM leads WHERE id = ?", (lid,)).fetchone()[0]


def test_route_is_reachable_before_the_numbered_route(app):
    hits = [(m, p.pattern) for m, p, _ in app.routes if p.fullmatch("/api/messages/approve_many")]
    assert hits == [("POST", "/api/messages/approve_many")]
    assert any(p.fullmatch("/api/messages/7/approve") for _, p, _ in app.routes)


def test_approve_many_approves_drafts_and_moves_first_stage(app):
    lead = _lead()
    first = _msg(lead)
    out = app.approve_many({"message_ids": [first]})
    assert out == {"ok": True, "approved": 1, "skipped": []}
    assert _status(first) == "approved" and _stage(lead) == "approved"


def test_follow_up_leaves_stage_alone(app):
    lead = _lead("contacted")
    follow = _msg(lead, kind="follow_up")
    assert app.approve_many({"message_ids": [follow]})["approved"] == 1
    assert _status(follow) == "approved" and _stage(lead) == "contacted"


def test_other_statuses_and_unknown_ids_are_skipped(app):
    ids = [_msg(_lead(), s) for s in ("approved", "sent", "rejected")]
    out = app.approve_many({"message_ids": ids + [99999]})
    assert out["approved"] == 0 and len(out["skipped"]) == 4
    assert {s["reason"] for s in out["skipped"]} == {"only drafts can be approved", "message not found"}
    assert [_status(i) for i in ids] == ["approved", "sent", "rejected"]


def test_dnc_lead_is_skipped(app):
    lead, other = _lead(), _lead()
    bad, good = _msg(lead), _msg(other)
    with store.db() as conn, conn:
        store.add_dnc(conn, store.get_lead(conn, lead), "test")
        assert store.is_dnc(conn, store.get_lead(conn, lead))
    out = app.approve_many({"message_ids": [bad, good]})
    assert out["approved"] == 1 and out["skipped"][0]["id"] == bad
    assert "Do-Not-Contact" in out["skipped"][0]["reason"]
    assert _status(bad) == "draft" and _status(good) == "approved"


@pytest.mark.parametrize("body", [None, {}, {"message_ids": "1"}, {"message_ids": [1, "2"]},
                                  {"message_ids": [True]}, {"message_ids": list(range(501))}])
def test_bad_body_is_400(app, body):
    with pytest.raises(server.ApiError) as err:
        app.approve_many(body)
    assert err.value.status == 400


def test_empty_list_changes_nothing_and_500_is_allowed(app):
    mid = _msg(_lead())
    assert app.approve_many({"message_ids": []}) == {"ok": True, "approved": 0, "skipped": []}
    assert _status(mid) == "draft"
    assert app.approve_many({"message_ids": [mid] + list(range(100000, 100499))})["approved"] == 1


def test_nothing_is_ever_sent(app):
    ids = [_msg(_lead()) for _ in range(3)]
    app.approve_many({"message_ids": ids + ids})
    with store.db() as conn:
        statuses = {r[0] for r in conn.execute("SELECT status FROM messages")}
    assert statuses == {"approved"}


def test_single_approve_same_results(app):
    lead = _lead()
    mid = _msg(lead)
    assert app.message({}, str(mid), "approve") == {"ok": True}
    assert _status(mid) == "approved" and _stage(lead) == "approved"
    with pytest.raises(server.ApiError) as err:
        app.message({}, str(mid), "approve")
    assert (err.value.status, str(err.value)) == (409, "only drafts can be approved")
    dnc = _lead()
    m2 = _msg(dnc)
    with store.db() as conn, conn:
        store.add_dnc(conn, store.get_lead(conn, dnc), "test")
    with pytest.raises(server.ApiError) as err2:
        app.message({}, str(m2), "approve")
    assert (err2.value.status, str(err2.value)) == (409, "this lead is on the Do-Not-Contact list")


def test_draft_only_ready(app):
    ready, drafted, approved = _lead("ready"), _lead("drafted"), _lead("approved")
    ids = [ready, drafted, approved]
    assert app.draft({"lead_ids": ids, "only_ready": True}) == {"queued": 1}
    assert app.drafter.added == [ready]
    # without only_ready the old behaviour still queues drafted/approved leads
    assert app.draft({"lead_ids": [drafted, approved]})["queued"] == 2
