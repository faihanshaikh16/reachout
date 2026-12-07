"""Learning: stats, evidence, the thin-data gate, the weekly review, due dates and the Learner (no real AI)."""

import contextlib
from datetime import timedelta
from pathlib import Path

import pytest

from reachout import learning, store, writer
from reachout.config import iso, now_ist

NOW = now_ist()
CORE = "Your site shows Not secure to visitors. It is a small fix, usually done in a day. Shall I send a note?"


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    path = tmp_path / "reachout.db"
    store.init(path)
    return path


class Factory:
    """conn_factory that counts open connections."""

    def __init__(self) -> None:
        self.open = 0

    @contextlib.contextmanager
    def __call__(self):
        conn = store.connect()
        self.open += 1
        try:
            yield conn
        finally:
            conn.close()
            self.open -= 1


@pytest.fixture
def conn(db_path):
    c = store.connect(db_path)
    yield c
    c.close()


def lead(conn, name, country="", stage="contacted", test=0, snippet=""):
    with conn:
        cur = conn.execute(
            "INSERT INTO leads (source, name, short_name, stage, country, is_test, reply_snippet, created_at, updated_at) "
            "VALUES ('t', ?, ?, ?, ?, ?, ?, ?, ?)", (name, name.split()[0], stage, country, test, snippet, iso(), iso()))
    return int(cur.lastrowid)


def msg(conn, lead_id, *, days_ago=10, kind="first", source="ai", status="sent", angle="fact_first", code="no_https",
        core=CORE, detail="", ai_body="", body="b", reason=""):
    when = iso(NOW - timedelta(days=days_ago))
    with conn:
        cur = conn.execute(
            "INSERT INTO messages (lead_id, kind, channel, angle, finding_code, body, core, source, status, detail, "
            "ai_body, reject_reason, created_at, sent_at) VALUES (?, ?, 'whatsapp', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (lead_id, kind, angle, code, body, core, source, status, detail, ai_body, reason, when, when))
    return int(cur.lastrowid)


def seed(conn, n_india=22, n_intl=2):
    for i in range(n_india):
        stage = "interested" if i == 0 else ("replied" if i == 1 else ("not_interested" if i == 2 else "contacted"))
        lid = lead(conn, f"Shree{i} Academy", stage=stage, snippet="Yes please send")
        msg(conn, lid, days_ago=10, code="no_website" if i == 3 else "no_https")
    for i in range(n_intl):
        lid = lead(conn, f"Acme{i} Dental", country="US", stage="interested" if i == 0 else "contacted")
        msg(conn, lid, days_ago=10)


class FakeSettings:
    def __init__(self, data=None):
        self.data = data or {"learning": {"on": True, "every_days": 7}}

    def load(self):
        return dict(self.data)


def fake_ai(monkeypatch, result, calls=None, factory=None):
    monkeypatch.setattr(writer, "configured", lambda s: ["gemini"])

    def ask(settings, system, user, schema, **kw):
        if factory is not None:
            calls.append(factory.open)
        elif calls is not None:
            calls.append(user)
        if isinstance(result, Exception):
            raise result
        return result, "gemini"

    monkeypatch.setattr(writer, "ask_json", ask)


def table(conn, name):
    return [tuple(r) for r in conn.execute(f"SELECT * FROM {name} ORDER BY id")]


def test_stats_and_summary_shape_separate_markets(conn):
    seed(conn)
    india = learning.stats(conn, "india")
    assert {tuple(sorted(r)) for r in india} == {("angle", "channel", "interested", "mature", "negative", "pitch",
                                                  "replied", "sent")}
    by = {r["pitch"]: r for r in india}
    assert by["website"]["sent"] == 21 and by["no_website"]["sent"] == 1
    assert by["website"]["replied"] == 3 and by["website"]["interested"] == 1 and by["website"]["negative"] == 1
    assert sum(r["sent"] for r in learning.stats(conn, "intl")) == 2
    lid = learning.add_lesson(conn, "india", "Keep it short")
    s = learning.summary(conn, {"learning": {"on": False}}, running=True)
    assert s["on"] is False and s["running"] is True
    assert s["markets"]["india"]["lessons"][0]["id"] == lid and s["markets"]["india"]["last_review"] is None
    assert set(s["markets"]["intl"]) == {"stats", "lessons", "last_review"}


def test_stats_skips_tests_legacy_and_immature(conn):
    t = lead(conn, "Test One", test=1)
    msg(conn, t)
    old = lead(conn, "Legacy One")
    msg(conn, old, source="legacy")
    fresh = lead(conn, "Fresh One")
    msg(conn, fresh, days_ago=1)
    rows = learning.stats(conn, "india")
    assert sum(r["sent"] for r in rows) == 1 and sum(r["mature"] for r in rows) == 0


def test_thin_data_makes_no_ai_call(conn, monkeypatch):
    seed(conn, n_india=3)
    keep = learning.add_lesson(conn, "india", "mine")
    monkeypatch.setattr(writer, "configured", lambda s: ["gemini"])
    monkeypatch.setattr(writer, "ask_json", lambda *a, **k: pytest.fail("AI must not be called"))
    res = learning.review(Factory(), FakeSettings().load(), "india", force=True)
    assert res["lessons_n"] == 0 and res["note"].startswith("not enough results yet (3 mature sends")
    row = conn.execute("SELECT * FROM learning_reviews").fetchone()
    assert row["market"] == "india" and row["lessons_n"] == 0 and row["note"] == res["note"]
    assert [r["id"] for r in learning.summary(conn)["markets"]["india"]["lessons"]] == [keep]


def test_review_replaces_ai_lessons_keeps_owner_and_filters(conn, monkeypatch):
    seed(conn)
    user = learning.add_lesson(conn, "india", "Owner rule")
    learning.set_lesson_status(conn, user, "off")
    old = conn.execute("INSERT INTO lessons (market, text, source, status, created_at) VALUES "
                       "('india', 'Old ai lesson', 'ai', 'on', ?)", (iso(),)).lastrowid
    gone = conn.execute("INSERT INTO lessons (market, text, source, status, created_at) VALUES "
                        "('india', 'Open with the finding', 'ai', 'deleted', ?)", (iso(),)).lastrowid
    conn.commit()
    calls: list = []
    fake_ai(monkeypatch, {"lessons": [
        {"text": "Open with the finding.", "why": "deleted before"},
        {"text": "Mention www.example.com", "why": "link"},
        {"text": "Call us on 98765 43210 today", "why": "phone"},
        {"text": "This is a guaranteed fix", "why": "banned word"},
        {"text": "Keep it under 30 words", "why": "<30 bucket: 1 of 3 replied"},
        {"text": "keep it under 30 WORDS!", "why": "duplicate"},
    ]}, calls)
    res = learning.review(Factory(), FakeSettings().load(), "india", force=True)
    assert res["lessons_n"] == 1, res
    rows = {r["id"]: r for r in conn.execute("SELECT * FROM lessons")}
    assert rows[old]["status"] == "replaced" and rows[gone]["status"] == "deleted"
    assert rows[user]["status"] == "off" and rows[user]["source"] == "user"
    new = [r for r in rows.values() if r["id"] > gone]
    assert len(new) == 1 and new[0]["text"] == "Keep it under 30 words" and new[0]["status"] == "on"
    assert new[0]["source"] == "ai" and new[0]["review_id"] == 1
    assert "Open with the finding" in calls[0]  # deleted lesson passed to the AI so it does not repeat it


def test_no_connection_open_during_ai_call(conn, monkeypatch):
    seed(conn)
    factory = Factory()
    seen: list = []
    fake_ai(monkeypatch, {"lessons": [{"text": "Be brief", "why": "x"}]}, seen, factory)
    learning.review(factory, FakeSettings().load(), "india", force=True)
    assert seen == [0] and factory.open == 0


def test_ai_error_keeps_old_lessons(conn, monkeypatch):
    seed(conn)
    conn.execute("INSERT INTO lessons (market, text, source, status, created_at) VALUES ('india', 'Old', 'ai', 'on', ?)",
                 (iso(),))
    conn.commit()
    fake_ai(monkeypatch, writer.AiError("quota exceeded"))
    res = learning.review(Factory(), FakeSettings().load(), "india", force=True)
    assert res["note"] == "AI error: quota exceeded" and res["lessons_n"] == 0
    assert [r["text"] for r in learning.summary(conn)["markets"]["india"]["lessons"]] == ["Old"]


def test_zero_survivors_keep_old_and_no_key_note(conn, monkeypatch):
    seed(conn)
    conn.execute("INSERT INTO lessons (market, text, source, status, created_at) VALUES ('india', 'Old', 'ai', 'on', ?)",
                 (iso(),))
    conn.commit()
    monkeypatch.setattr(writer, "configured", lambda s: [])
    assert learning.review(Factory(), FakeSettings().load(), "india", force=True)["note"] == "no AI key in Settings"
    fake_ai(monkeypatch, {"lessons": [{"text": "see https://x.com", "why": "link"}]})
    res = learning.review(Factory(), FakeSettings().load(), "india", force=True)
    assert res["lessons_n"] == 0 and "old ones are kept" in res["note"]
    assert conn.execute("SELECT status FROM lessons").fetchone()["status"] == "on"


def test_due_at_six_and_eight_days_and_off(conn):
    settings = FakeSettings().load()
    assert learning.due(conn, "india", settings, NOW)  # never reviewed
    conn.execute("INSERT INTO learning_reviews (at, market, lessons_n, note) VALUES (?, 'india', 0, 'x')",
                 (iso(NOW - timedelta(days=6)),))
    conn.commit()
    assert not learning.due(conn, "india", settings, NOW)
    assert learning.due(conn, "india", settings, NOW + timedelta(days=2))
    assert learning.due(conn, "intl", settings, NOW)
    assert not learning.due(conn, "intl", {"learning": {"on": False, "every_days": 7}}, NOW)


def test_learner_run_once_runs_only_requested_market(conn, monkeypatch):
    seed(conn)
    prompts: list = []
    fake_ai(monkeypatch, {"lessons": []}, prompts)
    learner = learning.Learner(FakeSettings(), Factory())
    learner.add_request("intl", force=True)
    out = learner.run_once()
    assert [r["market"] for r in out] == ["intl"]
    assert conn.execute("SELECT market FROM learning_reviews").fetchall()[0]["market"] == "intl"
    assert learner.status()["last"] == out and learner.status()["running"] is False
    # no request: both due markets are reviewed; the one reviewed a moment ago is not
    out2 = learner.run_once()
    assert [r["market"] for r in out2] == ["india"]
    learner.stop()


def test_learner_survives_exception(conn, monkeypatch):
    monkeypatch.setattr(learning, "review", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    learner = learning.Learner(FakeSettings(), Factory())
    learner.add_request("india", force=True)
    assert learner.run_once() == []
    assert "boom" in conn.execute("SELECT msg FROM log").fetchone()["msg"]


def test_review_never_changes_leads_or_messages(conn, monkeypatch):
    seed(conn)
    fake_ai(monkeypatch, {"lessons": [{"text": "Be brief", "why": "x"}]})
    before = (table(conn, "leads"), table(conn, "messages"))
    learning.review(Factory(), FakeSettings().load(), "india", force=True)
    learning.review(Factory(), FakeSettings().load(), "intl", force=True)
    assert (table(conn, "leads"), table(conn, "messages")) == before


def test_evidence_is_per_market_masked_and_shaped(conn):
    seed(conn)
    other = lead(conn, "Zenith Academy Pune", stage="not_interested")
    msg(conn, other, core="Zenith Academy Pune shows Not secure to parents. " + CORE)
    edited = lead(conn, "Bright Kids School")
    msg(conn, edited, source="edited", status="draft", ai_body="Bright Kids School hello " + "x" * 700, body="Hi short")
    rej = lead(conn, "Moon Dental", country="US")
    msg(conn, rej, status="rejected", detail="rejected by you", reason="too pushy")
    fu = lead(conn, "Quiet Clinic")
    msg(conn, fu, days_ago=12)
    msg(conn, fu, kind="follow_up", days_ago=8, core="")
    ev = learning.evidence(conn, "india")
    assert set(ev) >= {"stats", "word_buckets", "interested", "no_reply", "negative", "edits", "rejected",
                       "current_lessons", "deleted_lessons"}
    assert ev["word_buckets"]["<30"]["sent"] >= 20 and ev["word_buckets"][">45"]["sent"] == 0
    assert ev["interested"][0]["reply"] == "<<<Yes please send>>>"
    assert len(ev["no_reply"]) >= 1
    assert "Zenith Academy Pune" not in str(ev["negative"]) and ev["negative"]
    assert len(ev["edits"]) == 1 and len(ev["edits"][0]["ai_wrote"]) <= 600
    assert ev["rejected"] == []  # the only reject is a US lead
    intl = learning.evidence(conn, "intl")
    text = str(intl)
    assert "Shree" not in text and "Bright" not in text and "Zenith" not in text
    assert intl["rejected"][0]["reason"] == "too pushy"


def test_status_says_running_as_soon_as_a_review_is_requested():
    learner = learning.Learner(FakeSettings(), Factory())
    assert learner.status()["running"] is False
    learner.add_request("india", force=True)
    assert learner.status()["running"] is True  # queued counts: the page polls on this
