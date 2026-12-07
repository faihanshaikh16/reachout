"""Hiring brands: pitch / stage rules, email-only channel, US address gate, hiring prompt + template, follow-up,
the server endpoints (jobleads / maps_lookup stubbed) and the settings whitelist. No network, no real sends."""

import json
import queue
import sys
import threading
import time
import types
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from reachout import config, importers, mailboxes, sender, server, steer, store, writer
from reachout.config import Settings

SENDER = {"name": "Asha", "business": "YAE Digital", "city": "Pune", "address": "1 MG Road, Pune 411001",
          "phone": "+91 90000 00000", "email": "asha@yae.example", "website": "https://yae.example"}
TODAY = config.now_ist().date()
OLD_START = (TODAY - timedelta(days=40)).isoformat()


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


def _job_lead(conn, *, country: str = "US", email: str = "hello@acme-brand.example", phone: str = "",
              role: str = "Shopify Developer", **extra) -> int:
    lead = {"source": "jobs", "name": "Acme Brand Inc", "category": "", "city": "Austin",
            "website": "https://acme-brand.example", "host": "acme-brand.example", "phone_raw": phone,
            "phone_e164": phone, "phone_type": "mobile" if phone else "", "email": email, "findings": None,
            "language": "", "stage": "ready", "pitch": "hiring", "country": country,
            "extra": {"job_title": role, "job_url": "https://jobs.example/1", "location": "Austin, TX"}, **extra}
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


GOOD = ("I saw your opening for a Shopify Developer. Instead of adding a full-time hire, YAE Digital can run your "
        "Shopify store as an outsourced team from day one, for less than one full-time hire. Would you like a short "
        "free audit of your store?")


def _ok(core: str = GOOD, **extra) -> dict[str, str]:
    return {"short_name": "Acme Brand", "core_en": core, "subject": "Your Shopify Developer opening", **extra}


# ------------------------------------------------------------------------------------------------ pitch / stage
def test_pitch_and_stage_for_jobs():
    lead = {"source": "jobs", "email": "a@b.example", "website": "https://b.example", "findings": None}
    assert importers.pitch_for(lead) == "hiring"
    assert importers.stage_for(lead) == ("ready", "")
    assert importers.stage_for({**lead, "email": "", "phone_e164": "+14155550100"}) == ("ready", "")  # WhatsApp
    assert importers.stage_for({**lead, "email": "", "phone_e164": ""}) == ("skipped", "no email or phone")
    assert importers.pitch_for({"source": "jobs", "website": ""}) == "hiring"  # never no_website / needs_scan
    assert importers.pitch_for({"source": "x", "website": ""}) == "no_website"


def test_unskip_style_restage_keeps_jobs_leads_ready(conn):
    lead_id = _job_lead(conn, stage="skipped", skip_reason="skipped by you")
    assert importers.stage_for(store.get_lead(conn, lead_id)) == ("ready", "")


# ------------------------------------------------------------------------------------------------ channel
def test_pick_channel_is_email_first_for_jobs(conn):
    lead = store.get_lead(conn, _job_lead(conn, phone="+14155550100"))
    assert writer.pick_channel(lead, _settings()) == "email"  # WhatsApp is preferred and a phone is stored
    assert writer.pick_channel(lead, _settings(prefer="whatsapp", email=False)) == "whatsapp"  # no email: the phone
    assert writer.pick_channel({**lead, "email_status": "bounced"}, _settings()) == "whatsapp"
    no_phone = {**lead, "phone_e164": ""}
    assert writer.pick_channel(no_phone, _settings(prefer="whatsapp", email=False)) is None
    assert writer.pick_channel({**no_phone, "email_status": "bounced"}, _settings()) is None
    other = {**lead, "source": "test"}
    assert writer.pick_channel(other, _settings()) == "whatsapp"


def test_personal_only_exempts_only_jobs_leads(conn):
    lead = store.get_lead(conn, _job_lead(conn))  # business-domain address
    settings = _settings(email_personal_only=True)
    assert writer.email_usable(lead, settings) and writer.pick_channel(lead, settings) == "email"
    assert not writer.email_usable({**lead, "source": "test"}, settings)


# ------------------------------------------------------------------------------------------------ US address gate
def test_us_hiring_lead_needs_the_postal_address(conn, monkeypatch):
    lead_id = _job_lead(conn, country="US")
    FakeAi(monkeypatch, _ok())
    no_address = _settings("key")
    no_address["sender"] = dict(SENDER, address="", place_abroad="")
    with pytest.raises(writer.DraftError, match="postal address"):
        writer.draft_first(conn, lead_id, no_address)
    assert writer.draft_first(conn, lead_id, _settings("key"))
    indian = _job_lead(conn, country="IN", email="team@indian-brand.example")
    FakeAi(monkeypatch, _ok())
    assert writer.draft_first(conn, indian, no_address)  # India: no address needed


def test_sender_refuses_us_without_address_and_whatsapp(conn, tmp_path, monkeypatch):
    snd = sender.Sender(Settings(tmp_path / "settings.json"))
    calls: list[str] = []
    monkeypatch.setattr(sender, "send_mail", lambda *a, **k: calls.append(a[2]) or "<ref@x>")
    mailboxes.save(conn, {"label": "M1", "from_email": "m1@example.com", "smtp_host": "smtp.example.com",
                          "smtp_password": "pw", "warmup_start": OLD_START})
    lead_id = _job_lead(conn, country="US", phone="+14155550100")
    cfg = {**config.DEFAULTS, "test_mode": False, "sending_enabled": True,
           "channels": {**config.DEFAULTS["channels"], "email_personal_only": True},
           "sender": dict(SENDER, address="")}

    def approved(channel: str) -> dict:
        cur = conn.execute(
            "INSERT INTO messages (lead_id, kind, channel, language, angle, finding_code, subject, body, source, "
            "status, created_at, approved_at) VALUES (?, 'first', ?, 'en', 'hiring_offer', 'hiring', 's', 'b', "
            "'template', 'approved', ?, ?)", (lead_id, channel, config.iso(), config.iso()))
        conn.commit()
        return dict(conn.execute("SELECT * FROM messages WHERE id = ?", (cur.lastrowid,)).fetchone())

    row = approved("email")
    snd._send_one(row, "email", cfg)
    got = conn.execute("SELECT status, detail FROM messages WHERE id = ?", (row["id"],)).fetchone()
    assert got["status"] == "failed" and "postal address" in got["detail"] and calls == []
    row = approved("whatsapp")  # WhatsApp is allowed for e-commerce leads that have a phone (no postal-address rule)
    snd._send_one(row, "whatsapp", {**cfg, "sender": SENDER})
    got = conn.execute("SELECT detail FROM messages WHERE id = ?", (row["id"],)).fetchone()
    assert "never WhatsApp" not in got["detail"] and "postal address" not in got["detail"]
    # with the address filled the business-domain address still goes out (personal-only is on, jobs exempt)
    row = approved("email")
    snd._send_one(row, "email", {**cfg, "sender": SENDER})
    assert conn.execute("SELECT status FROM messages WHERE id = ?", (row["id"],)).fetchone()["status"] == "sent"
    assert calls == ["hello@acme-brand.example"]


# ------------------------------------------------------------------------------------------------ writing
def test_hiring_draft_uses_hiring_prompt_and_email_envelope(conn, monkeypatch):
    lead_id = _job_lead(conn, country="US", phone="+14155550100")
    ai = FakeAi(monkeypatch, _ok())
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings("key")))
    system, payload, schema = ai.calls[0]
    assert system == writer.INTL_HIRING_PROMPT and "India" not in system
    assert payload["HIRING"]["job_title"] == "Shopify Developer" and payload["HIRING"]["country"] == "US"
    assert set(schema["properties"]) == {"short_name", "core_en", "subject"}
    assert msg["channel"] == "email" and msg["finding_code"] == writer.HIRING_CODE and msg["source"] == "gemini"
    assert msg["subject"] == "Your Shopify Developer opening"
    assert GOOD in msg["body"] and "1 MG Road, Pune 411001" in msg["body"]
    assert "reply \"stop\"" in msg["body"]
    assert "Pune." not in msg["body"].split("Regards")[0]  # no place named abroad
    assert "adzuna" not in msg["body"].lower()
    assert store.get_lead(conn, lead_id)["language"] == "en"


def test_hiring_india_prompt_for_indian_company(conn, monkeypatch):
    lead_id = _job_lead(conn, country="IN", email="hr@desi-brand.example")
    ai = FakeAi(monkeypatch, _ok())
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings("key")))
    assert ai.calls[0][0] == writer.HIRING_PROMPT
    assert "an e-commerce and Shopify agency in Pune" in msg["body"]


def test_guard_rejects_invented_numbers_job_site_names_and_long_text(conn, monkeypatch):
    lead_id = _job_lead(conn)
    bad_numbers = _ok("I saw your opening for a Shopify Developer. We cut costs by 40% for brands like yours. "
                      "Want a short free audit?")
    names_site = _ok("I saw your opening for a Shopify Developer on LinkedIn. YAE Digital can run your store as an "
                     "outsourced team. Would you like a short free audit?")
    too_long = _ok(" ".join(["word"] * 95) + "?")
    for bad, note in ((bad_numbers, "not in HIRING"), (names_site, "never name the website"), (too_long, "too long")):
        ai = FakeAi(monkeypatch, bad, _ok())
        msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings("key")))
        assert msg["source"] == "gemini" and len(ai.calls) == 2 and note in msg["guard_notes"]


def test_hiring_template_fallback_without_ai_key(conn):
    lead_id = _job_lead(conn, role="Amazon Seller Central Executive")
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings("")))
    assert msg["source"] == "template" and msg["finding_code"] == "hiring" and msg["channel"] == "email"
    assert "Amazon Seller Central Executive" in msg["body"] and "marketplace listings and operations" in msg["body"]
    assert msg["subject"] == "Your Amazon Seller Central Executive opening"
    assert len(msg["core"].split()) <= writer.HIRING_MAX_WORDS
    for banned in ("adzuna", "linkedin", "indeed", "salary"):
        assert banned not in msg["body"].lower()


def test_hiring_prompt_text_rules():
    for prompt in (writer.HIRING_PROMPT, writer.INTL_HIRING_PROMPT):
        assert "Adzuna" not in prompt and "outsourced team" in prompt and "less than one full-time hire" in prompt
        assert "Never name the website or app where you saw it" in prompt
        assert "40-90 words" in prompt
    assert "India" in writer.HIRING_PROMPT and "India" not in writer.INTL_HIRING_PROMPT
    assert "in person" in writer.INTL_HIRING_PROMPT  # the "never offer to meet in person" rule


def test_followup_for_a_hiring_email_goes_by_email(conn):
    lead_id = _job_lead(conn, stage="contacted")
    now = config.iso()
    conn.execute(
        "INSERT INTO messages (lead_id, kind, channel, language, angle, finding_code, subject, body, source, status, "
        "created_at, sent_at) VALUES (?, 'first', 'email', 'en', 'hiring_offer', 'hiring', 'Your Shopify Developer "
        "opening', 'Hello Acme Brand team,', 'template', 'sent', ?, ?)", (lead_id, now, now))
    conn.commit()
    msg = store.get_message(conn, writer.draft_followup(conn, lead_id, _settings()))
    assert msg["channel"] == "email" and msg["subject"] == "Re: Your Shopify Developer opening"
    assert "opening" in msg["body"] and "1 MG Road, Pune 411001" in msg["body"] and "stop" in msg["body"]
    # a US lead without an address is refused for the follow-up too
    other = _job_lead(conn, stage="contacted", email="x@other-brand.example")
    conn.execute(
        "INSERT INTO messages (lead_id, kind, channel, language, angle, finding_code, subject, body, source, status, "
        "created_at, sent_at) VALUES (?, 'first', 'email', 'en', 'hiring_offer', 'hiring', 's', 'b', 'template', "
        "'sent', ?, ?)", (other, now, now))
    conn.commit()
    no_address = _settings()
    no_address["sender"] = dict(SENDER, address="")
    with pytest.raises(writer.DraftError, match="postal address"):
        writer.draft_followup(conn, other, no_address)


def test_steer_and_examples_keep_hiring_apart(conn):
    now = config.iso()
    hid = _job_lead(conn, stage="interested")
    conn.execute(
        "INSERT INTO messages (lead_id, kind, channel, language, angle, finding_code, subject, body, core, source, "
        "status, created_at, sent_at) VALUES (?, 'first', 'email', 'en', 'hiring_offer', 'hiring', 's', 'b', "
        "'HIRING CORE TEXT', 'gemini', 'sent', ?, ?)", (hid, now, now))
    conn.commit()
    for no_site in (False, True):
        out = writer.pick_examples(conn, "email", "en", no_site=no_site)
        assert "HIRING CORE TEXT" not in json.dumps(out)
        out = steer.pick_examples(conn, "email", "en", market="intl", no_site=no_site, learning=True)
        assert "HIRING CORE TEXT" not in json.dumps(out)
        assert steer.avoid_list(conn, "email", market="intl", no_site=no_site) == []
    from reachout import learning

    assert [r["pitch"] for r in learning.stats(conn, "intl", "ecom")] == ["hiring"]
    assert learning.stats(conn, "intl") == []  # the local results never include e-commerce brands


# ------------------------------------------------------------------------------------------------ server
class FakeSender:
    def snapshot(self) -> dict:
        return {"mb_next_due": {}}


class FakeJobleads(types.ModuleType):
    def __init__(self) -> None:
        super().__init__("reachout.jobleads")
        self.calls: list[tuple] = []
        self.release = threading.Event()
        self.release.set()

    class MapsUnavailable(Exception):
        pass

    SOURCE_KEYS = ("adzuna", "jooble", "careerjet", "linkedin", "indeed", "naukri", "alert_other")

    def ensure_schema(self, conn):
        self.calls.append(("schema",))
        conn.execute("CREATE TABLE IF NOT EXISTS job_candidates (id INTEGER PRIMARY KEY, found_via TEXT DEFAULT '', "
                     "found_platform TEXT DEFAULT '', found_gmail TEXT DEFAULT '', country TEXT DEFAULT '')")

    def source_key(self, found_via, platform=""):
        return (platform if platform in ("linkedin", "indeed", "naukri") else "alert_other") if found_via == "alerts" else found_via

    def source_group(self, key): return "api" if key in ("adzuna", "jooble", "careerjet") else "email"
    def sightings_for(self, conn, ids): return {}
    def set_aside_many(self, conn, ids): self.calls.append(("set_aside_many", ids)); return len(ids)
    def mark_not_brand(self, conn, cid): self.calls.append(("not_brand", cid)); return True
    def undo_not_brand(self, conn, cid): self.calls.append(("undo", cid)); return True

    class AdzunaRefused(RuntimeError):
        pass

    def search(self, conn, settings, *, should_stop=None, progress=None):
        self.calls.append(("search", settings["jobs"]["adzuna_app_key"]))
        progress("searching")
        self.release.wait(5)
        return {"found": 40, "new": 12, "agencies": 5, "recruiters": 3, "off_topic": 8, "text": "found 3 companies"}

    def process(self, conn, settings, *, maps=None, limit=None, should_stop=None, progress=None, ids=None):
        self.calls.append(("process", maps) if ids is None else ("process_ids", ids))
        return {"text": "checked 3"}

    def set_website(self, conn, cid, url): self.calls.append(("website", cid, url))
    def restore(self, conn, cid): self.calls.append(("restore", cid))
    def skip(self, conn, cid): self.calls.append(("skip", cid))
    def list_candidates(self, conn, status=None):
        return [{"id": 1, "company": "Acme", "status": status or "ready", "found_via": "adzuna", "found_platform": ""}]
    def counts(self, conn): return {"ready": 1}
    def maps_used_today(self, conn): return 5

    def flagged_leads(self, conn):
        return [{"lead_id": 7, "name": "Pixel Digital", "job_title": "Shopify Dev", "stage": "ready", "why": "agency"}]

    def set_aside(self, conn, ids):
        self.calls.append(("set_aside", ids))
        return {"skipped": len(ids), "ignored": 0}

    def import_ready(self, conn, ids=None):
        self.calls.append(("import", ids))
        return {"imported": 1, "already": 0, "text": "1 added as leads."}


class FakeSources(types.ModuleType):
    class SourceRefused(Exception):
        pass

    def __init__(self, calls: list) -> None:
        super().__init__("reachout.jobsources")
        self.calls = calls
        self.refuse: set[str] = set()
        self.crash: set[str] = set()

    def ensure_schema(self, conn): pass
    def calls_today(self, conn, source): return {"jooble": 7, "careerjet": 11}.get(source, 0)

    def _go(self, name, label, settings, should_stop, progress):
        self.calls.append((name, settings["jobs"][name + "_key"], callable(should_stop), callable(progress)))
        if name in self.refuse:
            raise self.SourceRefused(f"{label} refused the key - check it in Settings")
        if name in self.crash:
            raise RuntimeError(f"boom with {settings['jobs'][name + '_key']}")
        return {"found": 10, "new": 4, "recruiters": 1, "agencies": 0, "off_topic": 0, "text": "ignored"}

    def search_jooble(self, conn, settings, *, should_stop=None, progress=None, **kw):
        return self._go("jooble", "Jooble", settings, should_stop, progress)

    def search_careerjet(self, conn, settings, *, should_stop=None, progress=None, **kw):
        return self._go("careerjet", "Careerjet", settings, should_stop, progress)


class FakeAlerts(types.ModuleType):
    def __init__(self, calls: list) -> None:
        super().__init__("reachout.jobalerts")
        self.calls = calls

    def ensure_schema(self, conn): pass

    def read_alerts(self, conn, settings, *, should_stop=None, progress=None, **kw):
        self.calls.append(("alerts", settings["jobs"]["alerts"]["app_password"], callable(should_stop)))
        return {"messages": 6, "jobs": 9, "new": 3, "recruiters": 1, "agencies": 2, "errors": [], "text": "x"}


@pytest.fixture
def app(tmp_path: Path, monkeypatch, db_path):
    fake = FakeJobleads()
    monkeypatch.setitem(sys.modules, "reachout.jobleads", fake)
    import reachout

    monkeypatch.setattr(reachout, "jobleads", fake, raising=False)
    sources = FakeSources(fake.calls)
    alerts = FakeAlerts(fake.calls)
    for name, mod in (("jobsources", sources), ("jobalerts", alerts)):
        monkeypatch.setitem(sys.modules, f"reachout.{name}", mod)
        monkeypatch.setattr(reachout, name, mod, raising=False)
    a = server.App(Settings(tmp_path / "settings.json"), FakeSender(),
                   types.SimpleNamespace(jobs=queue.Queue(), current=""), "tok", 1, None)
    a.fake = fake  # type: ignore[attr-defined]
    a.sources = sources  # type: ignore[attr-defined]
    a.alerts = alerts  # type: ignore[attr-defined]
    return a


def _wait(a) -> None:
    for _ in range(100):
        if not a.jobs_runner.snapshot()["running"]:
            return
        time.sleep(0.05)
    pytest.fail("jobs run did not finish")


def test_jobs_get_shape(app):
    out = app.jobs_get({})
    assert out["counts"] == {"ready": 1} and out["maps_used_today"] == 5 and out["maps_cap"] == 40
    assert out["key_set"] is False and out["running"]["running"] is False
    assert app.jobs_get({"status": "skipped"})["candidates"][0]["status"] == "skipped"


NO_SOURCE = "Add at least one job-site key (Adzuna, Jooble or Careerjet) or set up job alerts in Search settings"


def test_search_needs_a_source_then_runs_search_and_process(app):
    with pytest.raises(server.ApiError) as err:
        app.jobs_action({}, "search")
    assert err.value.status == 400 and str(err.value) == NO_SOURCE
    app.settings.update({"jobs": {"adzuna_app_id": "id1", "adzuna_app_key": "secret-key-9999"}})
    app.fake.release.clear()
    assert app.jobs_action({}, "search") == {"ok": True, "started": "search"}
    with pytest.raises(server.ApiError) as busy:  # one at a time
        app.jobs_action({}, "process")
    assert busy.value.status == 409
    with pytest.raises(server.ApiError):  # candidate edits wait for the run
        app.jobs_candidate({"url": "acme.com"}, "1", "website")
    assert app.jobs_get({})["running"]["running"] is True
    app.fake.release.set()
    _wait(app)
    snap = app.jobs_get({})["running"]
    assert snap["last"] == "Adzuna: 40 found, 12 new (5 agencies, 3 recruiters, 8 off-topic jobs) \u00b7 checked 3"
    assert snap["error"] == ""
    names = [c[0] for c in app.fake.calls]
    assert names.index("search") < names.index("process")
    assert "jooble" not in names and "careerjet" not in names  # only what is configured
    assert ("search", "secret-key-9999") in app.fake.calls  # the real key reaches jobleads
    assert "secret" not in json.dumps(snap)  # but never the status the page polls


def test_search_with_only_jooble_needs_no_adzuna(app):
    app.settings.update({"jobs": {"jooble_key": "jk-1234567"}})
    assert app.jobs_action({}, "search") == {"ok": True, "started": "search"}
    _wait(app)
    names = [c[0] for c in app.fake.calls]
    assert "search" not in names and names.index("jooble") < names.index("process")
    assert app.jobs_get({})["running"]["last"].startswith("Jooble: 10 found, 4 new (1 recruiter)")


def test_all_sources_in_order_and_one_refusal_does_not_stop_the_rest(app):
    app.settings.update({"jobs": {"adzuna_app_id": "id1", "adzuna_app_key": "secret-key-9999",
                                  "jooble_key": "joo-secret-1", "careerjet_key": "cj-secret-2"}})
    app.sources.refuse.add("careerjet")
    app.jobs_action({}, "search")
    _wait(app)
    names = [c[0] for c in app.fake.calls]
    assert names.index("search") < names.index("jooble") < names.index("careerjet") < names.index("process")
    jooble = next(c for c in app.fake.calls if c[0] == "jooble")
    assert jooble[2] and jooble[3]  # should_stop and progress are passed on
    snap = app.jobs_get({})["running"]
    assert snap["last"] == ("Adzuna: 40 found, 12 new (5 agencies, 3 recruiters, 8 off-topic jobs) \u00b7 "
                            "Jooble: 10 found, 4 new (1 recruiter) \u00b7 Careerjet: refused the key - check it in Settings"
                            " \u00b7 checked 3")
    assert snap["error"] == ""


def test_a_crashing_source_is_recorded_and_the_key_is_scrubbed(app):
    app.settings.update({"jobs": {"jooble_key": "joo-secret-1", "careerjet_key": "cj-secret-2"}})
    app.sources.crash.add("jooble")
    app.jobs_action({}, "search")
    _wait(app)
    snap = app.jobs_get({})["running"]
    assert snap["last"].startswith("Jooble: failed (boom with ...) \u00b7 Careerjet: 10 found")
    assert "joo-secret" not in json.dumps(snap) and "cj-secret" not in json.dumps(snap)


def test_adzuna_refusal_and_value_error_are_per_source_lines(app):
    app.settings.update({"jobs": {"adzuna_app_id": "id1", "adzuna_app_key": "secret-key-9999",
                                  "jooble_key": "joo-secret-1"}})

    def refuse(conn, settings, **kw):
        raise app.fake.AdzunaRefused("Adzuna refused the key - check it in Settings")

    app.fake.search = refuse
    app.jobs_action({}, "search")
    _wait(app)
    last = app.jobs_get({})["running"]["last"]
    assert last.startswith("Adzuna: refused the key - check it in Settings \u00b7 Jooble: 10 found")

    def bad(conn, settings, **kw):
        raise ValueError("Add your Adzuna app_id and app_key")

    app.fake.search = bad
    app.jobs_action({}, "search")
    _wait(app)
    assert app.jobs_get({})["running"]["last"].startswith("Adzuna: Add your Adzuna app_id and app_key \u00b7 Jooble")


def test_stop_skips_the_remaining_sources(app):
    app.settings.update({"jobs": {"adzuna_app_id": "id1", "adzuna_app_key": "secret-key-9999",
                                  "jooble_key": "joo-secret-1"}})
    app.fake.release.clear()
    app.jobs_action({}, "search")
    for _ in range(100):
        if ("search", "secret-key-9999") in app.fake.calls:
            break
        time.sleep(0.02)
    assert app.jobs_action({}, "stop") == {"ok": True, "stopping": True}
    app.fake.release.set()
    _wait(app)
    names = [c[0] for c in app.fake.calls]
    assert "jooble" not in names and "process" not in names
    assert app.jobs_get({})["running"]["last"].startswith("Stopped. Adzuna:")


def test_alerts_endpoint_400_409_and_runs(app):
    def err(status):
        with pytest.raises(server.ApiError) as e:
            app.jobs_action({}, "alerts")
        assert e.value.status == status
        return str(e.value)

    err(400)  # off
    app.settings.update({"jobs": {"alerts": {"on": True}}})
    err(400)  # no user / app password
    app.settings.update({"jobs": {"alerts": {"imap_user": "me@gmail.example", "app_password": "abcd efgh ijkl mnop"}}})
    app.fake.release.clear()
    app.sources.refuse.clear()
    app.fake.search = lambda conn, s, **kw: (app.fake.release.wait(5), {"found": 0})[1]
    assert app.jobs_action({}, "alerts") == {"ok": True, "started": "alerts"}
    # the run is going: a second start is a 409 (hold it open through process)
    app.fake.release.set()
    _wait(app)
    snap = app.jobs_get({})["running"]
    assert snap["last"] == "Job alerts: 6 emails read, 9 jobs, 3 new (2 agencies, 1 recruiter) \u00b7 checked 3"
    names = [c[0] for c in app.fake.calls]
    assert names.index("alerts") < names.index("process") and "search" not in names
    assert "abcd" not in json.dumps(snap)
    # 409 while running
    hold = threading.Event()
    real = app.alerts.read_alerts

    def slow(conn, settings, **kw):
        hold.wait(5)
        return real(conn, settings, **kw)

    app.alerts.read_alerts = slow
    app.jobs_action({}, "alerts")
    assert err(409)
    hold.set()
    _wait(app)


def test_jobs_get_has_sources_and_found_via_and_no_secrets(app):
    out = app.jobs_get({})
    assert out["sources"]["jooble"] == {"configured": False, "calls_today": 7, "cap": 90}
    assert out["sources"]["careerjet"] == {"configured": False, "calls_today": 11, "cap": 200}
    assert out["sources"]["adzuna"]["configured"] is False and out["sources"]["alerts"]["configured"] is False
    assert isinstance(out["found_via"], dict) and out["counts"] == {"ready": 1}  # old keys stay
    app.settings.update({"jobs": {"adzuna_app_id": "id1", "adzuna_app_key": "secret-key-9999",
                                  "jooble_key": "joo-secret-1", "careerjet_key": "cj-secret-2",
                                  "alerts": {"on": True, "imap_user": "me@gmail.example",
                                             "app_password": "pw-secret-3"}}})
    out = app.jobs_get({})
    assert all(out["sources"][k]["configured"] for k in ("adzuna", "jooble", "careerjet", "alerts"))
    text = json.dumps(out) + json.dumps(app.save_settings({}))
    for secret in ("secret-key-9999", "joo-secret-1", "cj-secret-2", "pw-secret-3"):
        assert secret not in text
    assert json.dumps(app.jobs_runner.snapshot()).count("secret") == 0


def test_found_via_counts(app, conn):
    conn.execute("CREATE TABLE IF NOT EXISTS job_candidates (id INTEGER PRIMARY KEY, found_via TEXT, found_platform TEXT, "
                     "found_gmail TEXT, country TEXT)")
    conn.executemany("INSERT INTO job_candidates (found_via) VALUES (?)", [("adzuna",), ("adzuna",), ("alerts",)])
    conn.commit()
    assert app.jobs_get({})["found_via"] == {"adzuna": 2, "alerts": 1}


def test_maps_callable_is_passed_and_errors_become_unavailable(app, monkeypatch):
    class MapsLookupError(Exception):
        pass

    def lookup(company, city, country, *, mapsscraper_dir, timeout=240, should_stop=None):
        assert mapsscraper_dir == "C:\\MapsScraper"
        raise MapsLookupError("MapsScraper is not installed")

    import reachout

    fake = types.SimpleNamespace(lookup=lookup, MapsLookupError=MapsLookupError)
    monkeypatch.setitem(sys.modules, "reachout.maps_lookup", fake)
    monkeypatch.setattr(reachout, "maps_lookup", fake, raising=False)
    maps = app.jobs_runner._maps(app.settings.load())
    with pytest.raises(app.fake.MapsUnavailable, match="MapsScraper is not installed"):
        maps("Acme", "Austin", "US")  # not about the company: jobleads.process pauses Maps for the run
    app.settings.update({"jobs": {"maps_fallback": False}})
    assert app.jobs_runner._maps(app.settings.load()) is None


def test_process_and_stop_and_errors(app):
    assert app.jobs_action({}, "process") == {"ok": True, "started": "process"}
    _wait(app)
    assert app.fake.calls[-1][0] == "process" and callable(app.fake.calls[-1][1])  # maps fallback on by default
    assert app.jobs_action({}, "stop") == {"ok": True, "stopping": False}  # nothing running

    def boom(conn, settings, **kw):
        raise ValueError("Add your Adzuna key")

    app.fake.process = boom
    app.jobs_action({}, "process")
    _wait(app)
    assert app.jobs_get({})["running"]["error"] == "Add your Adzuna key"


def test_candidate_actions_and_import(app):
    assert app.jobs_candidate({"url": "acme.com"}, "7", "website") == {"ok": True}
    app.jobs_candidate({}, "7", "restore")
    app.jobs_candidate({}, "7", "skip")
    assert [c for c in app.fake.calls if c[0] in ("website", "restore", "skip")] == [
        ("website", 7, "acme.com"), ("restore", 7), ("skip", 7)]
    for bad in ({}, {"url": ""}, {"url": "two words"}):
        with pytest.raises(server.ApiError):
            app.jobs_candidate(bad, "7", "website")
    out = app.jobs_action({"ids": [1, 2]}, "import")
    assert out["ok"] and out["imported"] == 1 and out["batch"] == f"jobs-{config.now_ist().date().isoformat()}"
    assert ("import", [1, 2]) in app.fake.calls
    app.jobs_action({}, "import")
    assert ("import", None) in app.fake.calls
    with pytest.raises(server.ApiError):
        app.jobs_action({"ids": ["x"]}, "import")


def test_routes_are_registered(app):
    def match(method, path):
        return [h.__name__ for m, pat, h in app.routes if m == method and pat.fullmatch(path)]

    assert match("GET", "/api/jobs") == ["jobs_get"]
    for action in ("search", "process", "stop", "import", "alerts", "set_aside"):
        assert match("POST", f"/api/jobs/{action}") == ["jobs_action"]
    for action in ("website", "restore", "skip"):
        assert match("POST", f"/api/jobs/12/{action}") == ["jobs_candidate"]


# ------------------------------------------------------------------------------------------------ settings
def test_jobs_settings_whitelist_validation_and_masking(app):
    out = app.save_settings({"jobs": {"adzuna_app_id": "id1", "adzuna_app_key": "secret-key-9999",
                                      "countries": ["US"], "keywords": ["shopify", "d2c growth"], "days": 7,
                                      "maps_daily_cap": 10}})
    assert out["jobs"]["countries"] == ["US"] and out["jobs"]["days"] == 7 and out["jobs"]["adzuna_app_id"] == "id1"
    assert "secret-key" not in json.dumps(out) and out["jobs"]["adzuna_app_key"].endswith("9999")
    assert app.settings.load()["jobs"]["adzuna_app_key"] == "secret-key-9999"
    app.save_settings({"jobs": {"adzuna_app_key": out["jobs"]["adzuna_app_key"]}})  # the masked value is ignored
    assert app.settings.load()["jobs"]["adzuna_app_key"] == "secret-key-9999"
    assert config.DEFAULTS["jobs"]["mapsscraper_dir"] == "C:\\MapsScraper" and config.DEFAULTS["jobs"]["pages"] == 2
    for bad in ({"countries": ["FR"]}, {"keywords": "shopify"}, {"days": 0}, {"pages": 9}, {"maps_daily_cap": -1},
                {"maps_fallback": "yes"}, {"adzuna_app_id": 5}):
        with pytest.raises(server.ApiError):
            app.save_settings({"jobs": bad})
    with pytest.raises(server.ApiError):
        app.save_settings({"jobs": "x"})


def test_import_with_empty_ids_imports_nothing(app):
    app.jobs_action({"ids": []}, "import")
    assert app.fake.calls[-1] == ("import", [])  # [] must not turn into "every ready one"


def test_jobs_source_labels_match_jobleads_values():
    js = (Path(__file__).resolve().parent.parent / "reachout" / "static" / "app.js").read_text(encoding="utf-8")
    line = next(ln for ln in js.splitlines() if ln.startswith("const JOB_SRC"))
    for key in ("guess", "maps", "user"):
        assert f"{key}:" in line


def test_new_secrets_are_masked_and_a_masked_save_keeps_them(app):
    out = app.save_settings({"jobs": {"jooble_key": "joo-secret-1234", "careerjet_key": "cj-secret-5678",
                                      "jooble_daily_cap": 50, "careerjet_daily_cap": 100,
                                      "alerts": {"on": True, "imap_user": "me@gmail.example",
                                                 "app_password": "abcd efgh ijkl wxyz", "days": 3,
                                                 "senders": ["a@linkedin.example", "b@indeed.example"]}}})
    jobs = out["jobs"]
    assert jobs["jooble_key"].endswith("1234") and jobs["careerjet_key"].endswith("5678")
    assert jobs["alerts"]["app_password"].endswith("wxyz") and "abcd" not in json.dumps(out)
    assert jobs["alerts"]["senders"] == ["a@linkedin.example", "b@indeed.example"] and jobs["jooble_daily_cap"] == 50
    stored = app.settings.load()["jobs"]
    assert stored["jooble_key"] == "joo-secret-1234" and stored["alerts"]["app_password"] == "abcd efgh ijkl wxyz"
    # a masked value, an empty one, or nothing keeps the stored secret
    for value in (jobs["jooble_key"], "", "  "):
        app.save_settings({"jobs": {"jooble_key": value, "careerjet_key": value,
                                    "alerts": {"app_password": value if value else jobs["alerts"]["app_password"]}}})
        stored = app.settings.load()["jobs"]
        assert stored["jooble_key"] == "joo-secret-1234" and stored["careerjet_key"] == "cj-secret-5678"
        assert stored["alerts"]["app_password"] == "abcd efgh ijkl wxyz"
    app.save_settings({"jobs": {"alerts": {"folder": "Jobs"}}})  # other alert fields merge in
    assert app.settings.load()["jobs"]["alerts"]["imap_user"] == "me@gmail.example"
    # a new secret replaces the old one
    app.save_settings({"jobs": {"alerts": {"app_password": "new-pass-0000"}}})
    assert app.settings.load()["jobs"]["alerts"]["app_password"] == "new-pass-0000"


def test_new_job_settings_defaults_and_validation(app):
    d = config.DEFAULTS["jobs"]
    assert d["jooble_daily_cap"] == 90 and d["careerjet_daily_cap"] == 200 and d["jooble_key"] == ""
    assert d["alerts"]["on"] is False and d["alerts"]["imap_host"] == "imap.gmail.com" and d["alerts"]["days"] == 7
    assert ("jobs", "alerts", "app_password") in config.SECRETS
    for bad in ({"jooble_key": 5}, {"careerjet_key": []}, {"jooble_daily_cap": -1}, {"jooble_daily_cap": "9"},
                {"careerjet_daily_cap": 99999}, {"careerjet_daily_cap": True}, {"alerts": "x"},
                {"alerts": {"on": "yes"}}, {"alerts": {"imap_user": 4}}, {"alerts": {"app_password": 4}},
                {"alerts": {"days": 0}}, {"alerts": {"imap_port": 0}}, {"alerts": {"senders": "a@b.c"}},
                {"alerts": {"senders": [""]}}, {"alerts": {"senders": [1]}}, {"alerts": {"ai_cap": -1}}):
        with pytest.raises(server.ApiError):
            app.save_settings({"jobs": bad})
    app.save_settings({"jobs": {"alerts": {"on": False, "senders": []}}})
    assert app.settings.load()["jobs"]["alerts"]["senders"] == []


def test_startup_creates_the_new_tables(db_path):
    from reachout import jobalerts, jobsources

    with store.db() as c:
        jobsources.ensure_schema(c)
        jobalerts.ensure_schema(c)
        assert jobsources.calls_today(c, "jooble") == 0


def test_page_script_parses_and_shows_the_new_controls():
    import shutil
    import subprocess

    root = Path(__file__).resolve().parent.parent / "reachout" / "static"
    js = (root / "app.js").read_text(encoding="utf-8")
    for text in ("Read job alerts", "Find hiring brands", "Agency or IT firm", "Job alerts (Gmail)",
                 "Jooble calls today", "not the partner link code", "never marks, moves or deletes anything"):
        assert text in js
    node = shutil.which("node")
    if node:
        done = subprocess.run([node, "--check", str(root / "app.js")], capture_output=True, text=True)
        assert done.returncode == 0, done.stderr


# ------------------------------------------------------------------------------------------------ set aside
def test_jobs_get_includes_set_aside(app):
    out = app.jobs_get({})
    assert out["set_aside"]["count"] == 1 and out["set_aside"]["items"][0]["why"] == "agency"


def test_set_aside_endpoint_validates_and_works(app):
    for bad in ({}, {"lead_ids": "all"}, {"lead_ids": ["1"]}, {"lead_ids": [True]}, None):
        with pytest.raises(server.ApiError) as exc:
            app.jobs_action(bad, "set_aside")
        assert exc.value.status == 400
    assert app.jobs_action({"lead_ids": [7, 8]}, "set_aside") == {"ok": True, "skipped": 2, "ignored": 0}
    assert ("set_aside", [7, 8]) in app.fake.calls


def test_skip_action_unchanged_and_unskip_of_set_aside_lead(app, conn):
    lead = _job_lead(conn)
    msg = conn.execute("INSERT INTO messages (lead_id, kind, channel, body, source, status, created_at) "
                       "VALUES (?, 'first', 'email', 'b', 'template', 'draft', ?)", (lead, config.iso())).lastrowid
    conn.commit()
    app.lead_action({}, str(lead), "skip")
    assert store.get_lead(conn, lead)["skip_reason"] == "skipped by you"
    row = conn.execute("SELECT status, detail FROM messages WHERE id = ?", (msg,)).fetchone()
    assert (row["status"], row["detail"]) == ("rejected", "lead skipped by you")
    assert app.lead_action({}, str(lead), "unskip")["stage"] == "ready"


def test_unskip_returns_a_set_aside_jobs_lead_to_ready(app, conn):
    lead = _job_lead(conn)
    with conn:
        store.skip_lead(conn, store.get_lead(conn, lead), "set aside: looks like an agency", "lead set aside (agency)")
    assert store.get_lead(conn, lead)["stage"] == "skipped"
    assert app.lead_action({}, str(lead), "unskip")["stage"] == "ready"


# ------------------------------------------------------------------------------------------------ sources / scorecard / bulk
@pytest.fixture
def real_app(tmp_path: Path, monkeypatch, db_path):
    from reachout import jobleads

    a = server.App(Settings(tmp_path / "settings.json"), FakeSender(),
                   types.SimpleNamespace(jobs=queue.Queue(), current=""), "tok", 1, None)
    with store.connect(db_path) as c:
        jobleads.ensure_schema(c)
    a.db_path = db_path  # type: ignore[attr-defined]
    return a


def _cand(conn, company, *, via="adzuna", platform="", gmail="", country="US", status="ready", email="", lead_id=None) -> int:
    from reachout import jobleads

    cur = conn.execute(
        "INSERT INTO job_candidates (company, company_key, country, found_via, found_platform, found_gmail, status, email, "
        "lead_id, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)", (company, jobleads.company_key(company, country), country, via, platform,
                                                 gmail, status, email, lead_id, "2026-12-01T00:00:00", "2026-12-01T00:00:00"))
    conn.commit()
    return int(cur.lastrowid)


def _seed(db_path):
    with store.connect(db_path) as c:
        a = _cand(c, "Alpha Co", via="adzuna", email="a@alpha.example")
        b = _cand(c, "Beta Co", via="alerts", platform="linkedin", gmail="g1@gmail.com", country="IN", status="new")
        d = _cand(c, "Gamma Co", via="alerts", platform="", gmail="", country="IN", status="skipped")
        lead = _job_lead(c, email="x@alpha.example")
        c.execute("UPDATE job_candidates SET lead_id = ?, status = 'imported' WHERE id = ?", (lead, a))
        c.execute("UPDATE leads SET stage = 'interested' WHERE id = ?", (lead,))
        c.execute("INSERT INTO messages (lead_id, kind, channel, status) VALUES (?, 'first', 'email', 'sent')", (lead,)) \
            if False else None
        c.commit()
    return a, b, d, lead


def test_jobs_get_new_fields(real_app, db_path):
    a, b, d, _ = _seed(db_path)
    out = real_app.jobs_get({"status": "new"})
    assert [c["id"] for c in out["candidates"]] == [b]
    cand = out["candidates"][0]
    assert cand["source_key"] == "linkedin" and cand["source_group"] == "email"
    assert cand["seen_by"] >= 1 and "linkedin" in cand["seen_list"]
    # counts ignore the status filter and include every key (zeros too)
    assert out["counts_by_source"] == {"adzuna": 1, "jooble": 0, "careerjet": 0, "linkedin": 1, "indeed": 0,
                                       "naukri": 0, "alert_other": 1}
    assert out["counts_by_country"] == {"IN": 2, "US": 1}
    assert out["gmails"] == {"g1@gmail.com": 1, "": 1}
    assert out["found_via"] == {"adzuna": 1, "alerts": 2}


def test_scorecard_numbers(real_app, db_path):
    from reachout import jobstats

    _seed(db_path)
    with store.connect(db_path) as c:
        rows = jobstats.scorecard(c)
        assert [r["key"] for r in rows] == ["adzuna", "jooble", "careerjet", "linkedin", "indeed", "naukri", "alert_other"]
        by = {r["key"]: r for r in rows}
        assert by["adzuna"] == {"key": "adzuna", "found": 1, "email_found": 1, "imported": 1, "sent": 0, "replied": 1}
        assert by["linkedin"]["found"] == 1 and by["linkedin"]["email_found"] == 0 and by["linkedin"]["imported"] == 0
        assert by["jooble"] == {"key": "jooble", "found": 0, "email_found": 0, "imported": 0, "sent": 0, "replied": 0}
        assert sum(r["found"] for r in rows) == 3
        lead = c.execute("SELECT lead_id FROM job_candidates WHERE company = 'Alpha Co'").fetchone()[0]
        c.execute("INSERT INTO messages (lead_id, kind, channel, body, source, status, created_at) "
                  "VALUES (?, 'first', 'email', 'hi', 'ai', 'sent', '2026-12-01T00:00:00')",
                  (lead,))
        c.commit()
        assert {r["key"]: r for r in jobstats.scorecard(c)}["adzuna"]["sent"] == 1
    assert [r["key"] for r in real_app.jobs_scorecard({})["rows"]][0] == "adzuna"


def test_bulk_touches_only_given_ids_and_validates(real_app, db_path):
    with store.connect(db_path) as c:
        ids = [_cand(c, f"Brand {n}", status="ready") for n in range(3)]
    out = real_app.jobs_bulk({"ids": ids[:2], "action": "set_aside"})
    assert out["ok"] and out["changed"] == 2 and "2" in out["message"]
    with store.connect(db_path) as c:
        st = {r["id"]: r["status"] for r in c.execute("SELECT id, status FROM job_candidates")}
    assert st[ids[0]] == st[ids[1]] == "skipped" and st[ids[2]] == "ready"
    out = real_app.jobs_bulk({"ids": [ids[2]], "action": "not_brand"})
    assert out["changed"] == 1
    for bad in ({"ids": [1], "action": "delete"}, {"ids": ["1"], "action": "set_aside"}, {"ids": [True], "action": "set_aside"},
                {"ids": [], "action": "set_aside"}, {"ids": list(range(501)), "action": "set_aside"},
                {"ids": 5, "action": "set_aside"}, None):
        with pytest.raises(server.ApiError) as exc:
            real_app.jobs_bulk(bad)
        assert exc.value.status == 400


def test_bulk_find_email_uses_runner_and_refuses_when_running(real_app, db_path, monkeypatch):
    from reachout import jobleads

    seen: list = []
    monkeypatch.setattr(jobleads, "process", lambda conn, cfg, **kw: seen.append(kw["ids"]) or {"text": "checked 2"})
    out = real_app.jobs_bulk({"ids": [3, 1, 3], "action": "find_email"})
    assert out["ok"] and out["message"]
    _wait(real_app)
    assert seen == [[1, 3]] and real_app.jobs_get({})["running"]["last"] == "checked 2"
    real_app.jobs_runner.state["running"] = True
    for action in ("find_email", "set_aside", "not_brand"):
        with pytest.raises(server.ApiError) as exc:
            real_app.jobs_bulk({"ids": [1], "action": action})
        assert exc.value.status == 409


def test_not_brand_and_undo_routes(real_app, db_path):
    with store.connect(db_path) as c:
        cid = _cand(c, "Delta Co", status="website_needed")
    assert real_app.jobs_not_brand({}, str(cid), "not_brand")["changed"] == 1
    with store.connect(db_path) as c:
        assert c.execute("SELECT status FROM job_candidates WHERE id = ?", (cid,)).fetchone()[0] == "not_brand"
    assert real_app.jobs_not_brand({}, str(cid), "not_brand_undo")["changed"] == 1
    with store.connect(db_path) as c:
        assert c.execute("SELECT status FROM job_candidates WHERE id = ?", (cid,)).fetchone()[0] == "website_needed"
    out = real_app.jobs_not_brand({}, str(cid), "not_brand_undo")
    assert out["changed"] == 0 and out["message"]


def test_new_routes_registered(app):
    def match(method, path):
        return [h.__name__ for m, pat, h in app.routes if m == method and pat.fullmatch(path)]

    assert match("GET", "/api/jobs/scorecard") == ["jobs_scorecard"]
    assert match("POST", "/api/jobs/bulk") == ["jobs_bulk"]
    assert match("POST", "/api/jobs/5/not_brand") == ["jobs_not_brand"]
    assert match("POST", "/api/jobs/5/not_brand_undo") == ["jobs_not_brand"]
    assert match("GET", "/api/jobs") == ["jobs_get"]


def test_leads_job_source(real_app, db_path):
    with store.connect(db_path) as c:
        j = _job_lead(c)
        c.execute("UPDATE leads SET extra = ? WHERE id = ?", (json.dumps({"job_title": "x", "source_key": "jooble"}), j))
        other = importers._insert(c, {"source": "maps", "name": "Shop", "category": "", "city": "Pune", "website": "",
                                      "host": "", "phone_raw": "", "phone_e164": "", "phone_type": "", "email": "",
                                      "findings": None, "language": "", "stage": "ready", "country": "IN",
                                      "extra": {"source_key": "adzuna"}})
        c.commit()
    leads = {l["id"]: l for l in real_app.leads({})["leads"]}
    assert leads[j]["job_source"] == "jooble" and leads[other]["job_source"] == ""
    assert "source_key" not in leads[j]["extra"]


def test_bulk_refuses_ids_outside_the_database_range(real_app):
    # review fix: a huge id used to reach SQLite and come back as a 500 (OverflowError)
    for bad in (0, -1, 2**63, 10**30):
        with pytest.raises(server.ApiError) as exc:
            real_app.jobs_bulk({"ids": [bad], "action": "set_aside"})
        assert exc.value.status == 400
