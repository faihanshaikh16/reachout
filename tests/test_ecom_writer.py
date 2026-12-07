"""Marketplace-seller pitch (amazon_audit): findings words, prompt, template, channel rules, follow-up, learning split,
the Listing mini-audit report. No network, no real sends."""

import json
from pathlib import Path
from typing import Any

import pytest

from reachout import config, importers, learning, reports, steer, store, writer

SENDER = {"name": "Faihan", "business": "YAE Digital", "city": "Pune", "address": "1 MG Road, Pune 411001",
          "phone": "84529 04511", "email": "f@yae.example", "website": "https://yae.example"}
FINDINGS = [{"code": "few_images", "value": 3, "extra": None},
            {"code": "low_rating", "value": 3.8, "extra": {"reviews": 41}},
            {"code": "short_title", "value": 58, "extra": None},
            {"code": "fbm", "value": 1, "extra": None}]
PRODUCT = "ULTRA SOFT Cotton Kurti Combo Pack of 3 For Women Long Sleeve Floral Print"


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    path = tmp_path / "reachout.db"
    store.init(path)
    return path


@pytest.fixture
def conn(db_path: Path):
    connection = store.connect(db_path)
    yield connection
    connection.close()


def _amz(conn, *, email="info@brandco.example", phone="", country="IN", findings=None, **kw) -> int:
    lead = {"source": "amazon", "name": "Brandco", "category": "", "city": "", "website": "https://brandco.example",
            "host": "brandco.example", "phone_raw": phone, "phone_e164": phone, "email": email, "findings": None,
            "language": "", "stage": "ready", "pitch": "amazon_audit", "country": country,
            "extra": {"findings": findings or FINDINGS, "sample_asin": "B0TEST", "sample_title": PRODUCT,
                      "product_url": "https://www.amazon.in/dp/B0TEST", "marketplace": "amazon"}, **kw}
    lead_id = importers._insert(conn, lead)
    conn.commit()
    return lead_id


def _settings(key: str = "", **channels: Any) -> dict[str, Any]:
    return {"sender": dict(SENDER, place_abroad=""), "gemini": {"api_key": key, "model": "m"},
            "channels": {"whatsapp": True, "email": True, "prefer": "whatsapp", **channels},
            "learning": {"on": True}}


class FakeAi:
    def __init__(self, monkeypatch, *replies):
        self.calls: list[tuple[str, dict, dict]] = []
        self.replies = iter(replies)
        monkeypatch.setattr(writer, "call_gemini", self)

    def __call__(self, key, model, system, user, schema):
        self.calls.append((system, json.loads(user.split("\n\nYour previous")[0]), schema))
        return next(self.replies)


GOOD = ("I looked at your Amazon listing and saw it has only 3 photos and a rating of 3.8 from 41 reviews. Both are "
        "usually quick to improve. I can send a free 1-page listing audit with what I would fix first. Would that "
        "be useful?")


def _ok(core=GOOD, **extra):
    return {"short_name": "Brandco", "core_en": core, "subject": "A few quick fixes for Brandco", **extra}


# ----------------------------------------------------------------------------------------------- finding_words
def test_finding_words():
    assert writer.finding_words(FINDINGS) == ["only 3 photos", "rating 3.8 from 41 reviews",
                                              "the title could say more (58 characters)"]
    assert writer.finding_words(FINDINGS, 4)[-1] == "shipped by the seller, so no Prime badge"
    assert writer.finding_words([{"code": "few_images", "value": 1}]) == ["only 1 photo"]
    assert writer.finding_words([{"code": "few_reviews", "value": 12}, {"code": "falling_sales", "value": 0}]) == [
        "not many reviews yet for the sales it gets", "sales dipping over the last few months"]
    # the value is sales per review (H10 "Sales to Reviews"), never a review count: only extra.reviews is a count
    assert writer.finding_words([{"code": "few_reviews", "value": 2.5, "extra": {"reviews": 41}}]) == [
        "only 41 reviews so far for the sales it gets"]
    both = [{"code": "low_rating", "value": 3.5, "extra": {"reviews": 8}}, {"code": "few_reviews", "value": 1.8, "extra": {"reviews": 8}}]
    assert writer.finding_words(both) == ["rating 3.5 from 8 reviews", "not many reviews yet for the sales it gets"]
    assert writer.finding_words([{"code": "low_rating", "value": 3.8}]) == ["rating 3.8"]
    assert writer.finding_words([{"code": "nope"}, "x", {"code": "few_images"}, None]) == []
    assert writer.finding_words(None) == []


# ----------------------------------------------------------------------------------------------- prompt / template
def test_prompts_by_channel_and_market():
    wa, em = writer.amazon_prompt("india", "whatsapp"), writer.amazon_prompt("india", "email")
    assert "WhatsApp message" in wa and "25-50 words" in wa and "keys short_name and core_en." in wa
    assert "EMAIL" in em and "40-90 words" in em
    intl = writer.amazon_prompt("intl", "email")
    assert "India" not in intl and "core_local" not in intl and "never say you are local" in intl
    assert "11. LESSONS" in writer.amazon_prompt("india", "email", learned=True)
    hwa = writer.hiring_prompt("india", "whatsapp")
    assert "WhatsApp message" in hwa and "keys short_name and core_en." in hwa
    assert writer.hiring_prompt("india") == writer.HIRING_PROMPT and writer.hiring_prompt("intl") == writer.INTL_HIRING_PROMPT


def test_template_uses_brand_not_product_title(conn):
    lead = store.get_lead(conn, _amz(conn))
    for channel in ("whatsapp", "email"):
        core = writer.amazon_template(lead, channel)
        assert "Brandco" in core and "only 3 photos" in core
        assert PRODUCT.split()[0].lower() not in core.lower() and "kurti" not in core.lower()


def test_draft_prompt_inputs_have_brand_not_product(conn, monkeypatch):
    lead_id = _amz(conn)
    ai = FakeAi(monkeypatch, _ok())
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings("key", prefer="email")))
    system, payload, schema = ai.calls[0]
    assert system == writer.amazon_prompt("india", "email")
    assert payload["BUSINESS_LISTING_NAME"] == "Brandco" and payload["FINDINGS"][0] == "only 3 photos"
    assert "kurti" not in json.dumps(payload).lower() and "B0TEST" not in json.dumps(payload)
    assert "website" not in system.lower().split("rules:")[0]
    assert msg["finding_code"] == "amazon_audit" and msg["channel"] == "email" and msg["source"] == "gemini"
    assert "Brandco" in msg["subject"] and "reply \"stop\"" in msg["body"] and "1 MG Road" in msg["body"]
    assert store.get_lead(conn, lead_id)["stage"] == "drafted"
    assert set(schema["properties"]) == {"short_name", "core_en", "subject"}


def test_draft_guard_rejects_invented_number_and_tool_name(conn, monkeypatch):
    lead_id = _amz(conn)
    bad = _ok("I looked at your Amazon listing: only 7 photos. A free 1-page audit helps. Would that be useful?")
    tool = _ok("Using Helium 10 I saw only 3 photos on your listing. Shall I send a free 1-page audit?")
    for b, note in ((bad, "not in FINDINGS"), (tool, "tool or data source")):
        ai = FakeAi(monkeypatch, b, _ok())
        msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings("key", prefer="email")))
        assert len(ai.calls) == 2 and note in msg["guard_notes"]


def test_no_ai_key_uses_template_no_website_prompt(conn):
    lead_id = _amz(conn, email="")
    lead_id = _amz(conn, email="", phone="+919876543210")
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings()))
    assert msg["channel"] == "whatsapp" and msg["source"] == "template" and msg["finding_code"] == "amazon_audit"
    assert "website" not in msg["body"].lower() and "Brandco" in msg["body"]


def test_international_amazon_lead_names_no_place(conn, monkeypatch):
    lead_id = _amz(conn, country="US", email="hi@brandco.example")
    ai = FakeAi(monkeypatch, _ok())
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings("key")))
    assert ai.calls[0][0] == writer.amazon_prompt("intl", "email") and "Pune." not in msg["body"].split("Regards")[0]


# ----------------------------------------------------------------------------------------------- channel
def test_ecom_exempt_from_personal_only_local_still_obeys(conn):
    ecom = store.get_lead(conn, _amz(conn))  # business-domain email
    local = dict(ecom, source="maps")
    st = _settings(email_personal_only=True, whatsapp=False)
    assert writer.pick_channel(ecom, st) == "email" and writer.email_usable(ecom, st)
    assert writer.pick_channel(local, st) is None and not writer.email_usable(local, st)


def test_phone_only_ecom_picks_whatsapp_and_email_first(conn):
    phone_only = store.get_lead(conn, _amz(conn, email="", phone="+919876543210"))
    assert writer.pick_channel(phone_only, _settings()) == "whatsapp"
    both = dict(phone_only, email="x@brandco.example")
    assert writer.pick_channel(both, _settings(prefer="whatsapp")) == "email"
    assert writer.pick_channel(dict(both, email_status="bounced"), _settings()) == "whatsapp"
    assert writer.pick_channel(dict(phone_only, wa_status="not_on_wa"), _settings()) is None
    assert writer.pick_channel(dict(phone_only, phone_e164=""), _settings()) is None


# ----------------------------------------------------------------------------------------------- follow-up
def _sent_first(conn, lead_id, channel, subject=""):
    now = config.iso()
    conn.execute("INSERT INTO messages (lead_id, kind, channel, language, angle, finding_code, subject, body, "
                 "source, status, created_at, sent_at) VALUES (?, 'first', ?, 'en', 'audit_offer', 'amazon_audit', "
                 "?, 'Hi Brandco team, hello', 'template', 'sent', ?, ?)", (lead_id, channel, subject, now, now))
    conn.execute("UPDATE leads SET stage = 'contacted' WHERE id = ?", (lead_id,))
    conn.commit()


def test_followup_for_amazon_email_and_whatsapp(conn):
    a = _amz(conn)
    _sent_first(conn, a, "email", "A few quick fixes for Brandco on Amazon")
    msg = store.get_message(conn, writer.draft_followup(conn, a, _settings()))
    assert msg["channel"] == "email" and msg["subject"].startswith("Re: ") and "listing audit" in msg["body"]
    assert "website" not in msg["body"].lower() and "1 MG Road" in msg["body"]
    b = _amz(conn, email="", phone="+919876543210")
    _sent_first(conn, b, "whatsapp")
    msg = store.get_message(conn, writer.draft_followup(conn, b, _settings(email=False)))
    assert msg["channel"] == "whatsapp" and "listing audit" in msg["body"] and "website" not in msg["body"].lower()
    with pytest.raises(writer.DraftError, match="already has"):
        writer.draft_followup(conn, a, _settings())


def test_followup_whatsapp_then_email_for_amazon_is_not_a_website_note(conn):
    c = _amz(conn, phone="+919876543210")
    _sent_first(conn, c, "whatsapp")
    st = _settings()
    st["channels"]["followup_other"] = True
    import reachout.mailboxes as mb
    orig = mb.outreach_ready
    mb.outreach_ready = lambda *a, **k: True
    try:
        msg = store.get_message(conn, writer.draft_followup(conn, c, st))
    finally:
        mb.outreach_ready = orig
    assert msg["channel"] == "email" and "your Amazon listing" in msg["body"] and "website" not in msg["body"].lower()


# ----------------------------------------------------------------------------------------------- learning split
def _lesson(conn, market, segment, text):
    conn.execute("INSERT INTO lessons (market, text, source, status, created_at, segment) "
                 "VALUES (?, ?, 'user', 'on', ?, ?)", (market, text, config.iso(), segment))
    conn.commit()


def test_lessons_split_by_segment(conn):
    _lesson(conn, "india", "local", "LOCAL RULE")
    _lesson(conn, "india", "ecom", "ECOM RULE")
    assert steer.lessons_for(conn, "india") == ["LOCAL RULE"]
    assert steer.lessons_for(conn, "india", "ecom") == ["ECOM RULE"]
    assert [x["text"] for x in learning._lessons(conn, "india")] == ["LOCAL RULE"]
    assert [x["text"] for x in learning._lessons(conn, "india", "ecom")] == ["ECOM RULE"]
    assert learning.summary(conn, None, segment="ecom")["markets"]["india"]["lessons"][0]["text"] == "ECOM RULE"
    assert learning.summary(conn)["segment"] == "local"
    lid = learning.add_lesson(conn, "india", "ecom note", "ecom")
    assert conn.execute("SELECT segment FROM lessons WHERE id = ?", (lid,)).fetchone()[0] == "ecom"
    assert learning.add_lesson(conn, "india", "plain") and steer.lessons_for(conn, "india")[0] == "plain"


def test_ecom_drafts_read_only_ecom_lessons(conn, monkeypatch):
    _lesson(conn, "india", "local", "LOCAL RULE")
    _lesson(conn, "india", "ecom", "ECOM RULE")
    lead_id = _amz(conn)
    ai = FakeAi(monkeypatch, _ok())
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings("key", prefer="email")))
    system, payload, _ = ai.calls[0]
    assert payload["LESSONS"] == ["ECOM RULE"] and "11. LESSONS" in system
    assert "1 lesson" in msg["learn_note"]


def test_ecom_examples_only_from_ecom_winners(conn):
    now = config.iso()
    win = _amz(conn)
    conn.execute("INSERT INTO messages (lead_id, kind, channel, language, angle, finding_code, subject, body, core, "
                 "source, status, created_at, sent_at) VALUES (?, 'first', 'email', 'en', 'audit_offer', "
                 "'amazon_audit', 's', 'b', 'WINNER CORE', 'gemini', 'sent', ?, ?)", (win, now, now))
    conn.execute("UPDATE leads SET stage = 'interested' WHERE id = ?", (win,))
    conn.commit()
    ecom = steer.pick_examples(conn, "email", "en", market="india", no_site=False, learning=True,
                               segment="ecom", code="amazon_audit")
    assert "WINNER CORE" in json.dumps(ecom)
    local = steer.pick_examples(conn, "email", "en", market="india", no_site=False, learning=True)
    assert "WINNER CORE" not in json.dumps(local)
    assert "WINNER CORE" not in json.dumps(writer.pick_examples(conn, "email", "en"))
    assert [r["pitch"] for r in learning.stats(conn, "india", "ecom")] == ["amazon_audit"]
    assert learning.stats(conn, "india") == []


# ----------------------------------------------------------------------------------------------- report
def test_audit_report_builds_from_fixture_findings(conn, tmp_path):
    lead_id = _amz(conn)
    conn.execute("UPDATE leads SET stage = 'interested' WHERE id = ?", (lead_id,))
    conn.commit()
    lead = store.get_lead(conn, lead_id)
    rows = reports.audit_rows(lead)
    assert 3 <= len(rows) <= 5 and all(fix for _, fix in rows)
    path = reports.make_report(lead, SENDER, pdf=False)
    html = path.read_text(encoding="utf-8")
    assert path.suffix == ".html" and "Listing mini-audit" in html and "Brandco" in html
    assert "Only 3 photos" in html and "84529 04511" in html
    assert "https://www.amazon.in/dp/B0TEST" in html and "<script" not in html.lower()
    default = reports.render_audit_html(lead, {})
    assert "Faihan" in default and "84529 04511" in default
    with pytest.raises(reports.ReportError):
        reports.make_report(dict(lead, stage="ready"), SENDER, pdf=False)


def test_audit_report_escapes_values(conn):
    lead_id = _amz(conn, name="<b>Evil</b> & Co")
    lead = store.get_lead(conn, lead_id)
    lead["stage"] = "interested"
    html = reports.render_audit_html(lead, SENDER)
    assert "<b>Evil</b>" not in html and "&lt;b&gt;Evil" in html


# ------------------------------------------------------------------------------------------------ review fixes (E)
def test_us_amazon_lead_needs_the_postal_address_like_hiring(conn):
    lead_id = _amz(conn, country="US")
    no_address = _settings()
    no_address["sender"] = dict(SENDER, address="", place_abroad="")
    with pytest.raises(writer.DraftError, match="postal address"):
        writer.draft_first(conn, lead_id, no_address)
    assert writer.draft_first(conn, lead_id, _settings())  # with the address: the template draft is made
    indian = _amz(conn, country="IN", email="team@indian.example", name="Indco", host="indian.example")
    assert writer.draft_first(conn, indian, no_address)  # India: no address needed
    local = {"source": "maps", "country": "US", "is_test": 0}
    assert writer.hiring_us_blocked(local, no_address) == ""  # local leads keep their old rules


def test_sender_refuses_us_amazon_email_without_address(conn, tmp_path, monkeypatch):
    from reachout import sender
    from reachout.config import Settings

    snd = sender.Sender(Settings(tmp_path / "settings.json"))
    calls: list = []
    monkeypatch.setattr(sender, "send_mail", lambda *a, **k: calls.append(a) or "<ref@x>")
    lead_id = _amz(conn, country="US")
    cur = conn.execute(
        "INSERT INTO messages (lead_id, kind, channel, language, angle, finding_code, subject, body, source, status, "
        "created_at, approved_at) VALUES (?, 'first', 'email', 'en', 'audit_offer', 'amazon_audit', 's', 'b', "
        "'template', 'approved', ?, ?)", (lead_id, config.iso(), config.iso()))
    conn.commit()
    row = dict(conn.execute("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,)).fetchone())
    cfg = {**config.DEFAULTS, "test_mode": False, "sending_enabled": True, "sender": dict(SENDER, address="")}
    snd._send_one(row, "email", cfg)
    got = conn.execute("SELECT status, detail FROM messages WHERE id = ?", (row["id"],)).fetchone()
    assert got["status"] == "failed" and "postal address" in got["detail"] and calls == []


def test_phone_name_match_strict_for_one_word_brands():
    from reachout import jobleads
    m = jobleads._phone_name_match
    assert not m("Spark", "Spark Hair Salon")
    assert m("Vissco", "Vissco Pvt Ltd")
    assert m("Vissco", "Vissco India Official Store")
    assert m("Vissco", "The Vissco Brand")
    assert m("Acme Foods", "Acme Foods Pune")  # 2+ words: today's rule
