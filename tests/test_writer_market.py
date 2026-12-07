"""Drafting for leads outside India (no city, no 'local'), the learning hooks and strip_place_from_unsent."""

import json
from pathlib import Path

import pytest

from reachout import importers, steer, store, writer

SENDER = {"name": "Asha", "business": "CareWeb", "city": "Pune", "address": "1 MG Road, Pune 411001",
          "phone": "+91 90000 00000", "email": "asha@careweb.example", "website": "https://careweb.example"}
FINDING = {"code": "no_https_redirect", "severity": "medium", "title": "Website still opens without the padlock",
           "evidence": "http://acme.example/ answered 200", "needs_manual_check": False, "fix_hint": "",
           "owner_message": "Your website still opens without the padlock. Visitors see 'Not secure' in the browser."}
GOOD_CORE = ("When visitors open your website it first loads without the padlock, so the browser shows 'Not secure'. "
             "It is a small fix. Shall I send you a free one-page note on it?")
BANNED_WORDS = ("local", "in person", "India", "Pune")


@pytest.fixture
def conn(tmp_path: Path):
    path = tmp_path / "reachout.db"
    store.init(path)
    connection = store.connect(path)
    yield connection
    connection.close()


def _lead(conn, **extra) -> int:
    lead = {"source": "test", "name": "Acme Dental", "category": "clinic", "city": "Henderson",
            "website": "http://acme.example", "host": "acme.example", "phone_raw": "+1 650 555 0123",
            "phone_e164": "+16505550123", "phone_type": "mobile", "email": "", "findings": [FINDING],
            "language": "", "stage": "ready", "country": "US", **extra}
    lead_id = importers._insert(conn, lead)
    conn.commit()
    return lead_id


def _settings(key: str = "", **extra) -> dict:
    return {"sender": dict(SENDER, place_abroad=""), "gemini": {"api_key": key, "model": "m"},
            "channels": {"whatsapp": True, "email": True, "prefer": "whatsapp"}, **extra}


class FakeAi:
    def __init__(self, monkeypatch, *replies):
        self.calls: list[tuple[str, dict, dict]] = []
        self.replies = iter(replies)
        monkeypatch.setattr(writer, "call_gemini", self)

    def __call__(self, key, model, system, user, schema):
        self.calls.append((system, json.loads(user.split("\n\nYour previous")[0]), schema))
        return next(self.replies)


def _ok(core=GOOD_CORE, **extra):
    return {"short_name": "Acme Dental", "finding_code": "no_https_redirect", "core_en": core, **extra}


def _no_banned(text: str) -> None:
    for word in BANNED_WORDS:
        assert word.lower() not in text.lower(), f"{word!r} in {text!r}"


def test_intl_whatsapp_first_message_names_no_place(conn, monkeypatch):
    monkeypatch.setattr("reachout.language.probe_language", lambda *_: pytest.fail("probe_language was called"))
    lead_id = _lead(conn)
    ai = FakeAi(monkeypatch, _ok())
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings("key")))
    assert msg["source"] == "gemini" and msg["language"] == "en"
    assert msg["body"].startswith("Hi Acme Dental team, I'm Asha from CareWeb. ")
    _no_banned(msg["body"])
    lead = store.get_lead(conn, lead_id)
    assert lead["language"] == "en" and lead["language_note"] == "outside India"
    system, payload, schema = ai.calls[0]
    assert system == writer.INTL_SYSTEM_PROMPT and payload["COUNTRY"] == "US"
    assert "core_local" not in schema["properties"]


def test_intl_place_abroad_is_shown_when_set(conn, monkeypatch):
    FakeAi(monkeypatch, _ok())
    settings = _settings("key")
    settings["sender"]["place_abroad"] = "Pune, India"
    msg = store.get_message(conn, writer.draft_first(conn, _lead(conn), settings))
    assert msg["body"].startswith("Hi Acme Dental team, I'm Asha from CareWeb in Pune, India. ")


def test_intl_email_first_message_and_signature(conn):
    lead_id = _lead(conn, phone_e164="", phone_raw="", email="owner@acme.example")
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings()))
    assert msg["channel"] == "email" and "I'm Asha from CareWeb.\n" in msg["body"]
    assert "website-care service" not in msg["body"]
    assert "CareWeb, 1 MG Road, Pune 411001" in msg["body"]  # the signature address stays
    no_site = _lead(conn, name="Zed Cafe", website="", host="", findings=None, phone_e164="", phone_raw="",
                    email="zed@zed.example")
    body = store.get_message(conn, writer.draft_first(conn, no_site, _settings()))["body"]
    assert "I'm Asha from CareWeb.\n" in body and "a website service" not in body


def _sent_first(conn, lead_id, channel, body="Hi Acme Dental team, I'm Asha from CareWeb. x", code="x"):
    conn.execute("INSERT INTO messages (lead_id, kind, channel, body, source, status, created_at, sent_at, "
                 "finding_code) VALUES (?, 'first', ?, ?, 'gemini', 'sent', 'now', 'now', ?)",
                 (lead_id, channel, body, code))
    conn.commit()


def test_intl_followups_have_no_city(conn, monkeypatch):
    monkeypatch.setattr(writer.mailboxes, "outreach_ready", lambda *a, **k: True)
    for first_code in ("no_https_redirect", writer.NO_SITE_CODE):
        lead_id = _lead(conn, email="owner@acme.example", name=f"Acme {first_code}")
        _sent_first(conn, lead_id, "whatsapp", code=first_code)
        mail = store.get_message(conn, writer.draft_followup(conn, lead_id, _settings()))
        assert mail["channel"] == "email" and "I'm Asha from CareWeb." in mail["body"]
        assert "\nAsha, CareWeb\n" in mail["body"]
        _no_banned(mail["body"])
    plain = _lead(conn, name="Plain Co")
    _sent_first(conn, plain, "email")
    mail2 = store.get_message(conn, writer.draft_followup(conn, plain, _settings()))
    assert "\nAsha, CareWeb\n" in mail2["body"] and "Pune" not in mail2["body"]
    wa = _lead(conn, name="Wa Co")
    _sent_first(conn, wa, "whatsapp")
    assert "Pune" not in store.get_message(conn, writer.draft_followup(conn, wa, _settings()))["body"]


def test_followup_uses_place_abroad_and_india_keeps_city(conn, monkeypatch):
    monkeypatch.setattr(writer.mailboxes, "outreach_ready", lambda *a, **k: True)
    settings = _settings()
    settings["sender"]["place_abroad"] = "Pune, India"
    us = _lead(conn, email="o@acme.example")
    _sent_first(conn, us, "whatsapp")
    body = store.get_message(conn, writer.draft_followup(conn, us, settings))["body"]
    assert "from CareWeb in Pune, India." in body and "Asha, CareWeb, Pune, India\n" in body
    india = _lead(conn, name="Sunrise", country="", email="s@sunrise.example")
    _sent_first(conn, india, "whatsapp")
    body = store.get_message(conn, writer.draft_followup(conn, india, _settings()))["body"]
    assert "from CareWeb in Pune." in body and "Asha, CareWeb, Pune\n" in body


def test_intro_where_forms():
    assert writer._intro("en", "X", SENDER) == "Hi X team, I'm Asha from CareWeb in Pune."
    assert writer._intro("en", "X", SENDER, "") == "Hi X team, I'm Asha from CareWeb."
    assert writer._intro("mr", "X", SENDER, "") == "नमस्कार X टीम, मी Asha, CareWeb कडून."
    assert writer._intro("hi", "X", SENDER, "") == "नमस्ते X टीम, मैं Asha, CareWeb से।"
    assert "Pune येथील CareWeb" in writer._intro("mr", "X", SENDER)


def test_intl_prompts_have_no_local_or_india():
    for prompt in (writer.INTL_SYSTEM_PROMPT, writer.INTL_NO_SITE_PROMPT):
        assert "India" not in prompt and "local website" not in prompt and "local person" not in prompt
        assert "core_local" not in prompt and "American spelling" in prompt
        assert "never say you are local" in prompt and "in person" in prompt  # only inside the new rule 10
        assert prompt.count("local") == 1
        assert "9. BUSINESS_LISTING_NAME" in prompt
    assert writer.INTL_SYSTEM_PROMPT != writer.SYSTEM_PROMPT
    assert "Return JSON only, with the keys short_name, finding_code, core_en, and subject" in writer.INTL_SYSTEM_PROMPT


def test_market_problems_flags_each_word():
    for text in ("We are local to you", "I can visit in person", "a nearby team", "someone near you",
                 "from the same city", "from India", "an Indian company", "I'm in Pune"):
        assert writer.market_problems([text], SENDER, "intl"), text
        assert writer.market_problems([text], SENDER, "india") == []
    assert writer.market_problems([GOOD_CORE, "A simple website for Acme"], SENDER, "intl") == []
    assert writer.market_problems(["Punegate"], SENDER, "intl") == []  # whole word only


def test_ai_that_says_local_twice_falls_back_to_a_clean_template(conn, monkeypatch):
    bad = _ok("As a local team we can help in person with the padlock on your website. Shall I send a note?")
    ai = FakeAi(monkeypatch, bad, bad)
    msg = store.get_message(conn, writer.draft_first(conn, _lead(conn), _settings("key")))
    assert len(ai.calls) == 2 and msg["source"] == "template"
    assert "local" in msg["guard_notes"] and writer.market_problems([msg["core"]], SENDER, "intl") == []
    _no_banned(msg["body"])


def test_intl_templates_pass_market_problems(conn):
    finding = store.get_message(conn, writer.draft_first(conn, _lead(conn), _settings()))
    no_site = store.get_message(conn, writer.draft_first(
        conn, _lead(conn, name="Zed Cafe", website="", host="", findings=None, rating=4.8, reviews=40),
        _settings()))
    for msg in (finding, no_site):
        assert msg["source"] == "template" and writer.market_problems([msg["core"]], SENDER, "intl") == []
        _no_banned(msg["body"])


KEYS_TODAY = {"BUSINESS_LISTING_NAME", "CATEGORY", "CHANNEL", "LANGUAGE", "ANGLE", "FINDINGS",
              "EXAMPLES (style reference only, do not copy sentences)"}


def test_india_with_learning_off_is_exactly_today(conn, monkeypatch):
    ai = FakeAi(monkeypatch, {"short_name": "Sunrise School", "finding_code": "no_https_redirect",
                              "core_en": "Core EN."})
    lead_id = _lead(conn, name="Sunrise School", country="", language="en", category="")
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings("key")))
    system, payload, _schema = ai.calls[0]
    assert system is writer.SYSTEM_PROMPT and set(payload) == KEYS_TODAY and payload["CATEGORY"] == "local business"
    assert msg["body"].startswith("Hi Sunrise School team, I'm Asha from CareWeb in Pune. Core EN.\n\n")
    assert msg["learn_note"] == ""
    ai2 = FakeAi(monkeypatch, {"short_name": "Rated Kids", "core_en": "Core EN."})
    nid = _lead(conn, name="Rated Kids", country="", website="", host="", findings=None, language="en")
    writer.draft_first(conn, nid, _settings("key"))
    assert ai2.calls[0][0] is writer.NO_SITE_PROMPT and "COUNTRY" not in ai2.calls[0][1]


def test_learning_extras_add_keys_rule_11_and_note(conn, monkeypatch):
    monkeypatch.setattr(steer, "lessons_for", lambda c, m: ["Keep it short", "Ask one question"])
    monkeypatch.setattr(steer, "user_edits", lambda c, ch, *, market: [{"before": "a", "after": "b"}])
    monkeypatch.setattr(steer, "avoid_list", lambda c, ch, *, market, no_site: [{"core": "bad"}])
    monkeypatch.setattr(steer, "pick_angle", lambda c, ch, *, market, no_site, learning: (
        "customer_view", "customer view (by results)"))
    winner = {"angle": "fact_first", "category": "clinic", "core_en": "A real winner. Shall I send a note?"}
    monkeypatch.setattr(steer, "pick_examples", lambda c, ch, lang, *, market, no_site, learning:
                        [winner, dict(writer.GOLD_EXAMPLES[0])])
    ai = FakeAi(monkeypatch, _ok())
    msg = store.get_message(conn, writer.draft_first(conn, _lead(conn), _settings("key", learning={"on": True})))
    system, payload, _ = ai.calls[0]
    assert payload["LESSONS"] == ["Keep it short", "Ask one question"] and payload["USER_EDITS"] and payload["AVOID"]
    assert writer.RULE_11 in system and system == writer.prompt_for(False, "intl", learned=True)
    assert system.index("11. LESSONS") < system.index("Return JSON")
    assert msg["learn_note"] == ("style: customer view (by results), 2 lessons, 1 of your edits, 1 to avoid, "
                                 "1 real example") and len(msg["learn_note"]) < 120
    assert msg["angle"] == "customer_view"


def test_learning_on_but_nothing_learned_keeps_today_prompt_and_keys(conn, monkeypatch):
    for name in ("lessons_for", "user_edits", "avoid_list"):
        monkeypatch.setattr(steer, name, lambda *a, **k: [])
    ai = FakeAi(monkeypatch, {"short_name": "Sunrise School", "finding_code": "no_https_redirect",
                              "core_en": "Core EN."})
    lead_id = _lead(conn, name="Sunrise School", country="", language="en")
    writer.draft_first(conn, lead_id, _settings("key", learning={"on": True}))
    system, payload, _ = ai.calls[0]
    assert system is writer.SYSTEM_PROMPT and set(payload) == KEYS_TODAY
    assert writer.prompt_for(True, "india", learned=True).count("11. LESSONS") == 1
    assert writer.prompt_for(False, "india") is writer.SYSTEM_PROMPT


def test_ai_body_and_subject_are_saved_on_insert(conn):
    lead_id = _lead(conn, phone_e164="", phone_raw="", email="owner@acme.example")
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings()))
    assert msg["ai_body"] == msg["body"] and msg["ai_subject"] == msg["subject"] != ""


def _unsent(conn, lead_id, channel, status, core=GOOD_CORE):
    lead = store.get_lead(conn, lead_id)
    subject, body = writer.assemble(lead, channel, "en", GOOD_CORE, "", "", SENDER, market="india")
    conn.execute("INSERT INTO messages (lead_id, kind, channel, subject, body, core, source, status, created_at, "
                 "approved_at) VALUES (?, 'first', ?, ?, ?, ?, 'gemini', ?, 'now', ?)",
                 (lead_id, channel, subject, body, core, status, "now" if status == "approved" else None))
    conn.commit()
    return int(conn.execute("SELECT MAX(id) FROM messages").fetchone()[0])


def test_strip_place_from_unsent(conn):
    draft = _unsent(conn, _lead(conn, name="A"), "whatsapp", "draft")
    approved_lead = _lead(conn, name="B", stage="approved")
    approved = _unsent(conn, approved_lead, "whatsapp", "approved")
    email = _unsent(conn, _lead(conn, name="C", phone_e164="", email="c@c.example"), "email", "draft")
    flagged = _unsent(conn, _lead(conn, name="D"), "whatsapp", "draft", core="We are local. " + GOOD_CORE)
    india = _unsent(conn, _lead(conn, name="E", country=""), "whatsapp", "draft")
    sent = _unsent(conn, _lead(conn, name="F"), "whatsapp", "sent")
    manual = _unsent(conn, _lead(conn, name="G"), "whatsapp", "check_manually")
    test_lead = _unsent(conn, _lead(conn, name="H", is_test=1), "whatsapp", "draft")
    before = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM messages")}
    assert "from CareWeb in Pune." in before[draft]["body"]

    assert writer.strip_place_from_unsent(conn, "Pune") == 4
    after = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM messages")}
    for mid in (draft, approved, flagged):
        assert "I'm Asha from CareWeb. " in after[mid]["body"] and "Pune" not in after[mid]["body"]
        assert after[mid]["status"] == "draft" and after[mid]["approved_at"] is None
        assert "place removed: check and approve again" in after[mid]["guard_notes"]
    assert "I'm Asha from CareWeb.\n" in after[email]["body"] and "service in Pune" not in after[email]["body"]
    assert "CareWeb, 1 MG Road, Pune 411001" in after[email]["body"]  # signature address untouched
    assert "mentions local / in person: Re-draft" in after[flagged]["guard_notes"]
    assert "Re-draft" not in after[draft]["guard_notes"]
    assert after[draft]["core"] == GOOD_CORE and after[draft]["ai_body"] == before[draft]["ai_body"]
    assert store.get_lead(conn, approved_lead)["stage"] == "drafted"
    for mid in (india, sent, manual, test_lead):
        assert after[mid] == before[mid]

    snapshot = [dict(r) for r in conn.execute("SELECT * FROM messages ORDER BY id")]
    assert writer.strip_place_from_unsent(conn, "Pune") == 0
    assert [dict(r) for r in conn.execute("SELECT * FROM messages ORDER BY id")] == snapshot
    assert writer.strip_place_from_unsent(conn, "") == 0


def test_learn_note_has_style_prefix_once(conn, monkeypatch):
    # the real steer.pick_angle already words its note "style: ...": the draft note must not say "style: style:"
    FakeAi(monkeypatch, _ok())
    msg = store.get_message(conn, writer.draft_first(conn, _lead(conn), _settings("key", learning={"on": True})))
    assert msg["learn_note"].startswith("style: ") and "style: style:" not in msg["learn_note"]
