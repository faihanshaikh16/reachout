"""Steering drafts from results: angle choice, examples, avoid list, edits, lessons, core_final."""

import random
from collections import Counter
from datetime import timedelta
from pathlib import Path

import pytest

from reachout import config, steer, store, writer

OLD = config.iso(config.now_ist() - timedelta(days=10))
NOW = config.iso()


@pytest.fixture
def conn(tmp_path: Path):
    path = tmp_path / "reachout.db"
    store.init(path)
    c = store.connect(path)
    yield c
    c.close()


def add(conn, *, stage="contacted", country="", name="Sunrise Preschool Kothrud", reply_guess="", angle="fact_first",
        channel="whatsapp", status="sent", sent_at=OLD, core="Core text here.", core_final="", source="gemini",
        detail="", reject_reason="", code="no_https", is_test=0, category="preschool", kind="first"):
    cur = conn.execute(
        "INSERT INTO leads (source, name, category, stage, country, reply_guess, is_test, created_at, updated_at) "
        "VALUES ('t', ?, ?, ?, ?, ?, ?, ?, ?)", (name, category, stage, country, reply_guess, is_test, NOW, NOW))
    lid = cur.lastrowid
    conn.execute(
        "INSERT INTO messages (lead_id, kind, channel, angle, finding_code, body, core, core_final, source, status, "
        "detail, reject_reason, created_at, sent_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (lid, kind, channel, angle, code, "body " + core, core, core_final, source, status, detail, reject_reason,
         NOW, sent_at))
    conn.commit()
    return lid


def test_off_india_passthrough(conn, monkeypatch):
    monkeypatch.setattr(writer, "choose_angle", lambda c, ch: "SENTINEL")
    monkeypatch.setattr(writer, "pick_examples", lambda c, ch, lang, no_site=False: ["X", no_site])
    assert steer.pick_angle(conn, "whatsapp", market="india", no_site=False, learning=False) == ("SENTINEL", "")
    assert steer.pick_examples(conn, "whatsapp", "en", market="india", no_site=True, learning=False) == ["X", True]


@pytest.mark.parametrize("learning", [False, True])
def test_intl_never_local_helper(conn, learning):
    for _ in range(200):
        angle, _note = steer.pick_angle(conn, "whatsapp", market="intl", no_site=False, learning=learning)
        assert angle != "local_helper"
        angle, _note = steer.pick_angle(conn, "email", market="intl", no_site=True, learning=learning)
        assert angle != "local_helper"


def test_off_intl_counts_only_intl(conn):
    for angle in ("fact_first", "customer_view"):
        for _ in range(3):
            add(conn, angle=angle, country="US")
    for _ in range(5):
        add(conn, angle="quick_fix", country="")  # india sends do not count
    seen = {steer.pick_angle(conn, "whatsapp", market="intl", no_site=False, learning=False)[0] for _ in range(50)}
    assert seen == {"quick_fix"}


def test_thompson_prefers_winner_but_explores(conn):
    random.seed(7)
    for i in range(10):
        add(conn, angle="customer_view", stage="interested" if i < 4 else "contacted")
    for angle in ("fact_first", "quick_fix", "local_helper"):
        for _ in range(10):
            add(conn, angle=angle)
    picks = Counter(steer.pick_angle(conn, "whatsapp", market="india", no_site=False, learning=True)[0]
                    for _ in range(500))
    assert picks.most_common(1)[0][0] == "customer_view"
    assert set(picks) == {"fact_first", "customer_view", "quick_fix", "local_helper"}
    note = steer.pick_angle(conn, "whatsapp", market="india", no_site=False, learning=True)[1]
    assert note.startswith("style: ") and note.endswith("(picked by results)")


def test_immature_sends_do_not_count(conn):
    for _ in range(10):
        add(conn, angle="quick_fix", sent_at=NOW)
    _angle, note = steer.pick_angle(conn, "whatsapp", market="india", no_site=False, learning=True)
    assert note.endswith("(trying styles)")
    add(conn, angle="quick_fix", sent_at=NOW, stage="interested")  # an outcome makes it count
    _angle, note = steer.pick_angle(conn, "whatsapp", market="india", no_site=False, learning=True)
    assert note.endswith("(picked by results)")


def test_no_history_spreads(conn):
    random.seed(3)
    picks = {steer.pick_angle(conn, "whatsapp", market="india", no_site=False, learning=True)[0] for _ in range(20)}
    assert len(picks) >= 3


def test_examples_two_winners_one_gold(conn):
    for i in range(5):
        add(conn, stage="interested", core=f"Winner number {i} for them.")
    ex = steer.pick_examples(conn, "whatsapp", "en", market="india", no_site=False, learning=True)
    assert len(ex) == 3
    assert [e["core_en"] for e in ex[:2]] == ["Winner number 4 for them.", "Winner number 3 for them."] or all(
        e["core_en"].startswith("Winner") for e in ex[:2])
    assert "Winner" not in ex[2]["core_en"] and "core_local" not in ex[2]


def test_examples_market_split_and_filters(conn):
    add(conn, stage="interested", country="US", core="US winner core.")
    add(conn, stage="interested", country="", core="India winner core.")
    add(conn, stage="interested", core="Template text.", source="template")
    add(conn, stage="interested", core="Legacy text.", source="legacy")
    add(conn, stage="interested", core="Test text.", is_test=1)
    add(conn, stage="replied", reply_guess="interested", core="Replied-interested core.")
    add(conn, stage="replied", reply_guess="unclear", core="Replied-unclear core.")
    intl = [e["core_en"] for e in steer.pick_examples(conn, "whatsapp", "en", market="intl", no_site=False,
                                                     learning=True)]
    assert "US winner core." in intl and "India winner core." not in intl
    india_on = [e["core_en"] for e in steer.pick_examples(conn, "whatsapp", "en", market="india", no_site=False,
                                                          learning=True)]
    assert "India winner core." in india_on and "US winner core." not in india_on
    for text in ("Template text.", "Legacy text.", "Test text.", "Replied-unclear core."):
        assert text not in india_on


def test_examples_prefer_core_final_and_mask(conn):
    add(conn, stage="interested", name="Sunrise Preschool Kothrud", core="Hi Sunrise, ai text.",
        core_final="Sunrise Preschool Kothrud is lovely, user text.")
    ex = steer.pick_examples(conn, "whatsapp", "en", market="india", no_site=False, learning=True)
    assert ex[0]["core_en"] == "<BUSINESS> is lovely, user text."


def test_examples_intl_gold_drops_local_helper(conn, monkeypatch):
    gold = ({"channel": "whatsapp", "angle": "local_helper", "core_en": "L", "core_local": "x"},
            {"channel": "whatsapp", "angle": "fact_first", "core_en": "F", "core_local": "y"})
    monkeypatch.setattr(writer, "GOLD_EXAMPLES", gold)
    ex = steer.pick_examples(conn, "whatsapp", "mr", market="intl", no_site=False, learning=False)
    assert [e["core_en"] for e in ex] == ["F"] and ex[0]["core_local"] == "y"


def test_avoid_order_and_limits(conn):
    add(conn, status="rejected", detail="rejected by you", reject_reason="too pushy", core="Rejected one.",
        sent_at=None)
    add(conn, status="rejected", detail="something else", core="Other reject.", sent_at=None)
    add(conn, stage="opted_out", core="Stop one.")
    add(conn, stage="not_interested", core="No thanks one.")
    out = steer.avoid_list(conn, "whatsapp", market="india", no_site=False)
    assert out == [{"why": "you rejected it: too pushy", "core_en": "Rejected one."},
                   {"why": "they asked to stop", "core_en": "Stop one."}]
    add(conn, status="rejected", detail="rejected by you", core="Second reject.", sent_at=None)
    out = steer.avoid_list(conn, "whatsapp", market="india", no_site=False)
    assert [o["core_en"] for o in out] == ["Second reject.", "Rejected one."]
    assert out[0]["why"] == "you rejected it"
    assert steer.avoid_list(conn, "whatsapp", market="intl", no_site=False) == []
    assert steer.avoid_list(conn, "whatsapp", market="india", no_site=True) == []


def test_user_edits(conn):
    add(conn, source="edited", core="AI wrote this.", core_final="User changed this.")
    add(conn, source="edited", core="Same.", core_final="Same.")
    add(conn, source="edited", core="Empty final.", core_final="")
    add(conn, source="edited", core="AI intl.", core_final="User intl.", country="US")
    assert steer.user_edits(conn, "whatsapp", market="india") == [
        {"ai_wrote": "AI wrote this.", "you_changed_to": "User changed this."}]
    assert len(steer.user_edits(conn, "whatsapp", market="intl")) == 1
    assert steer.user_edits(conn, "email", market="india") == []


def test_lessons_for(conn):
    def lesson(market, text, source, status="on"):
        conn.execute("INSERT INTO lessons (market, text, source, status, created_at) VALUES (?,?,?,?,?)",
                     (market, text, source, status, NOW))
    lesson("india", "ai old", "ai")
    lesson("india", "owner note", "user")
    lesson("india", "ai new", "ai")
    lesson("india", "off", "ai", "off")
    lesson("intl", "other market", "ai")
    conn.commit()
    assert steer.lessons_for(conn, "india") == ["owner note", "ai new", "ai old"]
    assert steer.lessons_for(conn, "intl") == ["other market"]


def test_core_final_cases():
    core = "We noticed one small thing on your site."
    body = f"Hi Sunrise team,\n\n{core}\n\nReply STOP to opt out."
    cf = steer.core_final
    assert cf(body, core, body.replace(core, "Totally new middle.")) == "Totally new middle."
    assert cf(body, core, body.replace("Hi Sunrise", "Hello Sunrise").replace(core, "New.")) == ""
    assert cf(body, core, body) == ""
    assert cf(f"{core} and {core}", core, "x") == ""
    assert cf(body, "", body) == ""
    email = f"Dear team,\n\n{core}\n\nRegards,\nAsha"
    assert cf(email, core, email.replace(core, "Edited email core.")) == "Edited email core."
    bi = f"Hi team,\n\n{core}\n\n---\n\nनमस्कार टीम, स्थानिक मजकूर\n\nReply STOP"
    assert cf(bi, core, bi.replace(core, "English edit only.")) == "English edit only."
    assert cf(body, core, body.replace(core, "")) == ""


def test_examples_intl_never_falls_back_to_local_helper(conn, monkeypatch):
    gold = ({"channel": "whatsapp", "angle": "local_helper", "core_en": "L in person", "core_local": "x"},
            {"channel": "email", "angle": "quick_fix", "core_en": "Q", "core_local": "y"})
    monkeypatch.setattr(writer, "GOLD_EXAMPLES", gold)
    ex = steer.pick_examples(conn, "whatsapp", "en", market="intl", no_site=False, learning=False)
    assert [e["core_en"] for e in ex] == ["Q"]  # the other channel's gold, never the in-person one
