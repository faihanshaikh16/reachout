"""Follow-ups tab routes through the App methods (temp DB, no network, no real sends)."""

import queue
import types
from datetime import timedelta
from pathlib import Path

import pytest

from reachout import importers, server, store
from reachout.config import Settings, now_ist

SENDER = {"name": "Asha", "business": "CareWeb", "city": "Pune"}


class FakeSender:
    def snapshot(self) -> dict:
        return {"mb_next_due": {}}


@pytest.fixture
def app(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    store.init(tmp_path / "reachout.db")
    a = server.App(Settings(tmp_path / "settings.json"), FakeSender(),
                   types.SimpleNamespace(jobs=queue.Queue(), current=""), "tok", 1, None)
    a.settings.update({"sender": SENDER})
    return a


def _lead(name: str, email: str = "", stage: str = "contacted", days_ago: int = 10, channel: str = "whatsapp") -> int:
    sent = (now_ist() - timedelta(days=days_ago)).isoformat()
    with store.db() as conn:
        with conn:
            lead_id = importers._insert(conn, {
                "source": "test", "name": name, "category": "school", "city": "Pune", "website": "", "host": "",
                "phone_raw": "+91 98000 26600", "phone_e164": f"+9198000{len(name):05d}{abs(hash(name)) % 10}",
                "phone_type": "mobile", "email": email, "findings": [], "language": "en", "stage": stage})
            conn.execute("INSERT INTO messages (lead_id, kind, channel, body, source, status, created_at, sent_at) "
                         "VALUES (?, 'first', ?, ?, 'edited', 'sent', 'now', ?)",
                         (lead_id, channel, f"Hi {name} team, I'm Asha from CareWeb in Pune.", sent))
    return lead_id


def _followups(lead_id: int) -> list:
    with store.db() as conn:
        return conn.execute("SELECT * FROM messages WHERE lead_id = ? AND kind = 'follow_up'", (lead_id,)).fetchall()


def test_due_rows_carry_followup_channel_and_note(app):
    _lead("Sunrise School")
    due = app.followups({})["due"]
    assert len(due) == 1
    row = due[0]
    assert row["followup_channel"] in ("whatsapp", "email") and isinstance(row["note"], str)
    assert row["channel"] == "whatsapp" and row["days_since"] >= 10
    assert set(app.followups({})) == {"due", "stats"}


def test_draft_all_drafts_once_and_not_twice(app):
    a, b = _lead("Sunrise School"), _lead("Moonlight School")
    out = app.followups_draft_all({})
    assert out["ok"] and out["drafted"] == 2 and out["skipped"] == []
    assert sum(out["by"].values()) == 2 and set(out["by"]) >= {"whatsapp", "email"}
    assert len(_followups(a)) == 1 and len(_followups(b)) == 1
    again = app.followups_draft_all({})
    assert again["drafted"] == 0 and sum(again["by"].values()) == 0
    assert len(_followups(a)) == 1


def test_not_due_answered_and_dnc_leads_get_nothing(app):
    fresh = _lead("Fresh School", days_ago=1)
    answered = _lead("Answered School", stage="replied")
    blocked = _lead("Blocked School")
    with store.db() as conn:
        with conn:
            store.add_dnc(conn, store.get_lead(conn, blocked), "asked to stop")
    out = app.followups_draft_all({})
    assert out["drafted"] == 0
    assert not _followups(fresh) and not _followups(answered) and not _followups(blocked)
    assert [s["name"] for s in out["skipped"]] in ([], ["Blocked School"])


def test_email_blocked_flag_on_leads(app):
    _lead("Business Mail School", email="info@sunrise-school.in")
    _lead("Gmail School", email="sunrise.school@gmail.com")
    _lead("No Email School")
    app.settings.update({"channels": {"email_personal_only": True}})
    flags = {lead["name"]: lead["email_blocked"] for lead in app.leads({})["leads"]}
    assert flags == {"Business Mail School": True, "Gmail School": False, "No Email School": False}
    app.settings.update({"channels": {"email_personal_only": False}})
    assert not any(lead["email_blocked"] for lead in app.leads({})["leads"])
