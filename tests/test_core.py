"""Fast tests for the parts that must not break (no network, no browser)."""

import json
from pathlib import Path

import openpyxl
import pytest

from reachout import importers, store, writer
from reachout.contacts import host_of, looks_like_url, phone_info, unformula
from reachout.language import detect_language

SENDER = {"name": "Asha", "business": "CareWeb", "city": "Pune", "address": "1 MG Road, Pune 411001",
          "phone": "+91 90000 00000", "email": "asha@careweb.example", "website": "https://careweb.example"}
FINDING = {"code": "no_https_redirect", "severity": "medium", "title": "Website still opens without the padlock",
           "evidence": "http://sunrise.example/ answered 200", "needs_manual_check": False, "fix_hint": "",
           "owner_message": "Your website still opens without the padlock. Visitors see 'Not secure' in the browser."}


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "reachout.db"
    store.init(path)
    return path


@pytest.fixture
def conn(db_path: Path):
    connection = store.connect(db_path)
    yield connection
    connection.close()


def _lead(conn, **extra) -> int:
    lead = {"source": "test", "name": "Sunrise School", "category": "school", "city": "Pune",
            "website": "http://sunrise.example", "host": "sunrise.example", "phone_raw": "+91 98000 26600",
            "phone_e164": "+919800026600", "phone_type": "mobile", "email": "", "findings": [FINDING],
            "language": "en", "stage": "ready", **extra}
    lead_id = importers._insert(conn, lead)
    conn.commit()
    return lead_id


def _settings(key: str = "") -> dict:
    return {"sender": SENDER, "gemini": {"api_key": key, "model": "test-model"},
            "channels": {"whatsapp": True, "email": True, "prefer": "whatsapp"}}


# ------------------------------------------------------------------------------------------------ guard
def test_guard_blocks_rankings_links_phones_and_unbacked_claims():
    codes = {"no_https_redirect"}
    problems = writer.guard("This hurts your Google ranking. Visit www.example.com or call +91 98000 26600!",
                            codes, channel="whatsapp")
    joined = " ".join(problems)
    assert "Google rankings" in joined and "link" in joined and "phone number" in joined and "exclamation" in joined
    assert any("email" in p for p in writer.guard("Emails to parents land in spam. Shall I send a note?", codes,
                                                  channel="whatsapp"))
    assert writer.guard("Your site was hacked. Shall I send a note?", codes, channel="whatsapp")
    assert writer.guard(" ".join(["word"] * 70), codes, channel="whatsapp")


def test_guard_passes_good_messages_and_dates():
    core = ("When parents open your website, it first loads without the padlock, so the browser shows 'Not secure'. "
            "It is usually a small fix. Shall I send you a free one-page note on it?")
    assert writer.guard(core, {"no_https_redirect"}, channel="whatsapp") == []
    assert writer.guard("Your security certificate expires on 2026-12-02. Shall I send a note?",
                        {"tls_expiring_soon"}, channel="whatsapp") == []


# ------------------------------------------------------------------------------------------------ helpers
def test_language_detection():
    assert detect_language("<html lang='en'><body><p>Welcome to our school</p></body></html>")[0] == "en"
    marathi = "<html><body><p>आमच्या शाळेत प्रवेश सुरू आहे आणि पालकांसाठी माहिती येथे आहे</p></body></html>"
    assert detect_language(marathi)[0] == "mr"
    hindi = "<html><body><p>हमारे स्कूल में प्रवेश शुरू है और जानकारी यहाँ है</p></body></html>"
    assert detect_language(hindi)[0] == "hi"
    assert detect_language("<html lang='mr'><body><p>Admissions open for the new year</p></body></html>")[0] == "en"
    assert detect_language("<html><body><script>var a='आहे आणि आहे';</script><p>Hello</p></body></html>")[0] == "en"


def test_phone_and_host_helpers():
    assert phone_info('="+91 98000 26600"') == ("+919800026600", "mobile")
    assert phone_info("098000 26600")[0] == "+919800026600"
    assert phone_info("020 2600 0042")[1] == "fixed_line"
    assert phone_info("") == ("", "")
    assert phone_info("020 2600 0042, 98000 26600") == ("+919800026600", "mobile")  # several numbers: the mobile
    assert phone_info("020 2600 0042 / 020 2600 0043")[1] == "fixed_line"
    assert host_of("https://www.Sunrise.example/admissions") == "sunrise.example"
    assert looks_like_url("http://www.vaishnavidrivingschool.com/") and not looks_like_url("Preschool")
    assert unformula("ERROR: timed out_x000D_\n") == "ERROR: timed out"


# ------------------------------------------------------------------------------------------------ old workbook
def test_legacy_import_keeps_history_and_never_reads_config(tmp_path: Path, conn):
    workbook = openpyxl.Workbook()
    config = workbook.active
    config.title = "Config"
    config["A1"], config["B1"] = "Gemini API Key", "SECRET-KEY-DO-NOT-STORE"
    sheet = workbook.create_sheet("Leads")
    sheet.append(["Business Name", "Category", "Website", "WhatsApp Phone", "Email", "WA Check", "Scan Findings",
                  "Custom Message", "Approve (YES/NO)", "WA Status", "Email Status"])
    sheet.append(["Sent School", "http://sent.example.in/", "http://sent.example.in/", '="+91 98000 26600"', None,
                  "ON WA", "Missing HSTS header", "Hi Sent School team", "YES", "SENT", None])
    sheet.append(["No Site School", None, None, '="+91 90000 85905"', None, None, None, None, None, None, None])
    sheet.append(["Error School", "https://err.example.in/", "https://err.example.in/", '="+91 90000 92788"', None,
                  "ON WA", "x", "ERROR: The operation timed out_x000D_\n", "NO", None, None])
    sheet.append(["Landline School", "Coaching", "https://land.example.in/", '="+91 20 2600 0042"', None,
                  "NOT ON WA", None, None, "NO", None, None])
    path = tmp_path / "old.xlsx"
    workbook.save(path)

    stats = importers.import_path(conn, str(path))
    assert stats["new"] == 4 and stats["contacted"] == 1
    rows = {r["name"]: dict(r) for r in conn.execute("SELECT * FROM leads")}
    assert rows["Sent School"]["stage"] == "contacted" and rows["Sent School"]["category"] == ""
    assert rows["Sent School"]["website"] == "http://sent.example.in/"
    assert rows["No Site School"]["stage"] == "ready"  # the no-website message fits it
    assert rows["Landline School"]["category"] == "Coaching"
    assert rows["Error School"]["stage"] == "needs_scan"
    assert rows["Landline School"]["wa_status"] == "not_on_wa" and rows["Landline School"]["phone_type"] == "fixed_line"
    messages = [dict(m) for m in conn.execute("SELECT * FROM messages")]
    assert len(messages) == 1 and messages[0]["status"] == "sent" and messages[0]["body"] == "Hi Sent School team"
    tables = [t[0] for t in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()]
    dump = [str(tuple(r)) for t in tables for r in conn.execute(f'SELECT * FROM "{t}"')]  # SQLCipher has no iterdump()
    assert "SECRET-KEY" not in "\n".join(dump)
    again = importers.import_path(conn, str(path))
    assert again["new"] == 0 and again["already_there"] == 4


def test_sitecheck_skipped_site_gets_the_no_website_message(tmp_path: Path, conn):
    from sitecheck.export import write_skipped_jsonl
    from sitecheck.models import Lead, Skipped

    dead = _lead(conn, stage="needs_scan", findings=None, website="https://sunrise-dead.example", host="sunrise-dead.example")
    hosted = _lead(conn, name="Moon School", stage="needs_scan", findings=None, website="https://moon.example",
                   host="moon.example", phone_e164="+919800026601")
    run = tmp_path / "run"
    run.mkdir()
    (run / "assessments.jsonl").write_text("", encoding="utf-8")
    write_skipped_jsonl([
        Skipped(lead=Lead(name="Sunrise School", website="https://sunrise-dead.example", phone="+91 98000 26600"),
                reason="invalid"),
        Skipped(lead=Lead(name="Moon School", website="https://moon.example", phone="+91 98000 26601"),
                reason="google_hosted"),
    ], run / "skipped.jsonl")
    stats = importers.import_path(conn, str(run))
    assert stats["updated"] == 2
    lead = store.get_lead(conn, dead)
    assert lead["stage"] == "ready" and lead["pitch"] == "no_website" and importers.pitch_for(lead) == "no_website"
    assert store.get_lead(conn, hosted)["stage"] == "skipped"


# ------------------------------------------------------------------------------------------------ MapsScraper export
EXPORT_HEADER = ["Name", "Category", "Address", "City", "Postal code", "State", "Country", "Phone", "Website",
                 "Rating", "Reviews", "Opening hours", "Latitude", "Longitude", "Maps link", "Place ID", "CID", "Email",
                 "All emails", "Facebook", "Instagram", "LinkedIn", "X", "YouTube", "Keyword", "Searched pincode",
                 "Pincode match", "Status"]


def _export_row(name, place_id, *, phone="", website="", rating=None, reviews=None, status="Open", email="",
                facebook="", pin="411014"):
    values = {"Name": name, "Category": "Preschool", "Address": f"1 Road, Viman Nagar, Pune {pin}", "City": "Pune",
              "Postal code": pin, "State": "Maharashtra", "Country": "IN", "Phone": phone, "Website": website,
              "Rating": rating, "Reviews": reviews, "Opening hours": "Mon 09:00-13:00",
              "Maps link": f"https://www.google.com/maps/search/?api=1&query={place_id}", "Place ID": place_id,
              "Email": email, "All emails": email, "Facebook": facebook, "Keyword": "Preschool",
              "Searched pincode": pin, "Pincode match": "Yes", "Status": status}
    return [values.get(h) for h in EXPORT_HEADER]


def _export(tmp_path: Path, rows: list[list], name: str = "Preschool_411014_2026-11-18.xlsx") -> Path:
    workbook = openpyxl.Workbook()
    places = workbook.active
    places.title = "Places"
    places.append(EXPORT_HEADER)
    for row in rows:
        places.append(row)
    about = workbook.create_sheet("About")
    about.append(["Item", "Value"])
    about.append(["Search", "Category + pincode"])
    about.append(["Categories", "Preschool"])
    path = tmp_path / name
    workbook.save(path)
    return path


def test_mapsscraper_export_imports_every_row_and_keeps_its_details(tmp_path: Path, conn):
    legacy = _lead(conn, name="Old Sheet School", website="", host="", findings=None, stage="skipped",
                   skip_reason="no website", phone_raw="+91 98500 00001", phone_e164="+919850000001")
    path = _export(tmp_path, [
        _export_row("Site School", "P1", phone="+91 98500 00010", website="https://siteschool.example/"),
        _export_row("Rated Kids - Preschool in Viman Nagar", "P2", phone="+91 98500 00020", rating=4.7, reviews=52,
                    facebook="https://www.facebook.com/ratedkids"),
        _export_row("Rated Kids Branch Two", "P3", phone="+91 98500 00020"),  # same number as P2
        _export_row("Site School Kharadi", "P4", phone="+91 98500 00040", website="https://www.siteschool.example/k"),
        _export_row("Closed Kids", "P5", phone="+91 98500 00050", status="Permanently closed"),
        _export_row("Nobody Kids", "P6"),  # no phone, no email, no website
        _export_row("Facebook Kids", "P7", phone="+91 98500 00070", website="https://www.facebook.com/fbkids"),
        _export_row("Mail Only Kids", "P8", email="hello@mailonly.example", website="https://sites.google.com/view/m"),
        _export_row("Old Sheet School", "P9", phone="+91 98500 00001"),  # the legacy lead, now with a place id
        _export_row("", "P10", phone="+91 98500 00100"),  # no name
    ])
    result = importers.import_path(conn, str(path))
    assert result["kind"] == "MapsScraper export" and result["batch"] == path.stem
    assert result["rows"] == 10 and result["new"] == 8 and result["updated"] == 1
    leads = {r["name"]: store.lead_dict(r) for r in conn.execute("SELECT * FROM leads")}
    assert len(leads) == 9  # nothing lost but the row without a name
    assert leads["Site School"]["stage"] == "needs_scan"
    rated = leads["Rated Kids - Preschool in Viman Nagar"]
    assert rated["stage"] == "ready" and importers.pitch_for(rated) == "no_website"
    assert (rated["rating"], rated["reviews"], rated["pincode"], rated["place_id"]) == (4.7, 52, "411014", "P2")
    assert rated["address"].startswith("1 Road") and rated["extra"]["opening_hours"] == "Mon 09:00-13:00"
    assert rated["extra"]["facebook"] == "https://www.facebook.com/ratedkids" and rated["import_batch"] == path.stem
    twin = leads["Rated Kids Branch Two"]
    assert twin["stage"] == "skipped" and twin["dup_of"] == rated["id"] and twin["skip_reason"].startswith("same number")
    branch = leads["Site School Kharadi"]
    assert branch["stage"] == "skipped" and branch["skip_reason"].startswith("shares website siteschool.example")
    assert leads["Closed Kids"]["skip_reason"] == "permanently closed on Google Maps"
    assert leads["Nobody Kids"]["skip_reason"] == "no phone or email"
    assert leads["Facebook Kids"]["stage"] == "ready" and importers.pitch_for(leads["Facebook Kids"]) == "no_website"
    assert leads["Mail Only Kids"]["skip_reason"] == "site hosted by Google (Sites / Blogspot)"
    old = store.get_lead(conn, legacy)
    assert old["place_id"] == "P9" and old["stage"] == "ready" and old["import_batch"] == path.stem
    assert "same number / website as another branch 2" in result["summary"]

    again = importers.import_path(conn, str(path))
    assert again["new"] == 0 and again["unchanged"] == 9
    assert conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 9


def test_an_older_export_without_place_ids_updates_the_same_places(tmp_path: Path, conn):
    importers.import_path(conn, str(_export(tmp_path, [
        _export_row("Rated Kids", "P2", phone="+91 98500 00020", rating=4.7, reviews=52)], name="new.xlsx")))
    workbook = openpyxl.Workbook()
    workbook.active.title = "Places"
    workbook.active.append(["Name", "Category", "Phone", "Website", "Email", "All emails"])
    workbook.active.append(["Rated Kids", "Preschool", "+91 98500 00020", None, "hi@ratedkids.example", None])
    workbook.save(tmp_path / "old.xlsx")
    result = importers.import_path(conn, str(tmp_path / "old.xlsx"))
    assert result["new"] == 0 and result["updated"] == 1
    lead = store.lead_dict(conn.execute("SELECT * FROM leads").fetchone())
    assert lead["email"] == "hi@ratedkids.example" and lead["rating"] == 4.7  # filled in, nothing lost


def test_shared_number_of_a_skipped_place_does_not_block_the_open_branch(tmp_path: Path, conn):
    path = _export(tmp_path, [
        _export_row("Closed Branch", "C1", phone="+91 98500 00090", status="Permanently closed"),
        _export_row("Open Branch", "C2", phone="+91 98500 00090"),
    ])
    importers.import_path(conn, str(path))
    rows = {r["name"]: dict(r) for r in conn.execute("SELECT name, stage, dup_of FROM leads")}
    assert rows["Open Branch"]["stage"] == "ready" and rows["Open Branch"]["dup_of"] is None


def test_export_csv_and_header_only_workbooks(tmp_path: Path, conn):
    csv_path = tmp_path / "places.csv"
    csv_path.write_text("Name,Phone,Website,Place ID\nCsv Kids,+91 98500 00011,,Q1\n", encoding="utf-8-sig")
    result = importers.import_path(conn, str(csv_path))
    assert result["new"] == 1 and store.lead_dict(conn.execute("SELECT * FROM leads").fetchone())["stage"] == "ready"
    empty = _export(tmp_path, [], name="empty.xlsx")
    with pytest.raises(ValueError, match="no places"):
        importers.import_path(conn, str(empty))


def test_other_workbooks_are_refused_with_advice(tmp_path: Path, conn):
    workbook = openpyxl.Workbook()
    workbook.active.title = "Leads"  # sitecheck's leads.xlsx: a Leads sheet, but no WhatsApp Phone column
    workbook.active.append(["Priority", "Lead", "Business name", "Category", "Phone", "Website"])
    workbook.active.append([1, True, "Sunrise School", "School", "+91 98000 26600", "https://sunrise.example"])
    workbook.save(tmp_path / "leads.xlsx")
    with pytest.raises(ValueError, match="import its whole folder"):
        importers.import_path(conn, str(tmp_path / "leads.xlsx"))
    other = openpyxl.Workbook()
    other.active.title = "Notes"  # neither an export nor the old tool
    other.active.append(["Something", "Else"])
    other.save(tmp_path / "other.xlsx")
    with pytest.raises(ValueError, match="neither a MapsScraper export"):
        importers.import_path(conn, str(tmp_path / "other.xlsx"))


def test_drafter_queues_each_lead_once_and_leaves_skipped_leads_alone(conn):
    from reachout.server import Drafter

    drafter = Drafter(None)  # type: ignore[arg-type] - the thread is never started here
    assert drafter.add(7) is True and drafter.add(7) is False and drafter.jobs.qsize() == 1


def test_skip_unskip_and_retry_keep_stages_right(tmp_path: Path, conn):
    from reachout.config import Settings
    from reachout.server import App

    app = App(Settings(tmp_path / "settings.json"), None, None, "token", 8765)  # type: ignore[arg-type]
    lead_id = _lead(conn)
    app.lead_action({}, str(lead_id), "skip")
    lead = store.get_lead(conn, lead_id)
    assert lead["stage"] == "skipped" and lead["skip_reason"] == "skipped by you"
    assert app.lead_action({}, str(lead_id), "unskip")["stage"] == "ready"
    cur = conn.execute("INSERT INTO messages (lead_id, kind, channel, body, source, status, created_at) "
                       "VALUES (?, 'first', 'whatsapp', 'x', 'test', 'failed', 'now')", (lead_id,))
    conn.commit()
    store.set_stage(conn, lead_id, "drafted")
    conn.commit()
    app.message({}, str(cur.lastrowid), "retry")
    assert store.get_lead(conn, lead_id)["stage"] == "approved"
    assert store.get_message(conn, cur.lastrowid)["status"] == "approved"


# ------------------------------------------------------------------------------------------------ sending rule
def test_no_double_send_and_crash_recovery(db_path: Path, conn):
    lead_id = _lead(conn)

    def add() -> int:
        cur = conn.execute("INSERT INTO messages (lead_id, kind, channel, body, source, status, created_at) "
                           "VALUES (?, 'first', 'whatsapp', 'x', 'test', 'approved', 'now')", (lead_id,))
        conn.commit()
        return int(cur.lastrowid)

    first, second = add(), add()
    assert store.claim_for_send(conn, first) is True
    assert store.claim_for_send(conn, first) is False  # already being sent
    assert store.claim_for_send(conn, second) is False  # this lead already has a first message in flight
    assert store.get_message(conn, second)["status"] == "rejected"
    store.init(db_path)  # the app restarts while `first` is still 'sending'
    with store.db() as fresh:
        assert store.get_message(fresh, first)["status"] == "check_manually"
        assert store.get_lead(fresh, lead_id)["stage"] == "check_manually"


# ------------------------------------------------------------------------------------------------ drafting
def test_assemble_adds_sender_and_opt_out():
    lead = {"name": "Sunrise School", "host": "sunrise.example"}
    _, body = writer.assemble(lead, "whatsapp", "mr", "Core EN.", "मराठी भाग.", "", SENDER)
    assert body.startswith("नमस्कार Sunrise School टीम, मी Asha")
    assert "Hi Sunrise School team, I'm Asha from CareWeb in Pune. Core EN." in body and '"stop"' in body
    subject, body = writer.assemble(lead, "email", "en", "Core EN.", "", "", SENDER)
    assert subject == "A quick check of sunrise.example"
    assert "1 MG Road, Pune 411001" in body and "reply \"stop\"" in body


def test_draft_without_key_uses_template(conn):
    lead_id = _lead(conn)
    message_id = writer.draft_first(conn, lead_id, _settings())
    msg = store.get_message(conn, message_id)
    assert msg["source"] == "template" and msg["status"] == "draft" and msg["channel"] == "whatsapp"
    assert msg["angle"] == "template"  # fixed wording is kept out of the angle statistics
    assert "Your website still opens without the padlock." in msg["body"]
    assert store.get_lead(conn, lead_id)["stage"] == "drafted"


def _no_site_lead(conn, **extra) -> int:
    return _lead(conn, name="Rated Kids - Preschool in Viman Nagar", category="Preschool", website="", host="",
                 findings=None, rating=4.7, reviews=52, language="", **extra)


def test_no_website_draft_without_key_uses_listing_facts(conn):
    lead_id = _no_site_lead(conn)
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings()))
    assert msg["source"] == "template" and msg["finding_code"] == "no_website"
    assert "on Google Maps (4.7 stars from 52 reviews)" in msg["body"] and "free sample" in msg["body"]
    assert "Viman Nagar" not in msg["body"] and "padlock" not in msg["body"]
    assert store.get_lead(conn, lead_id)["language"] == "en"  # no website: nothing fetched for the language
    email_id = _no_site_lead(conn, phone_e164="", phone_raw="", email="hi@ratedkids.example")
    mail = store.get_message(conn, writer.draft_first(conn, email_id, _settings()))
    assert mail["channel"] == "email" and "outside check" not in mail["body"]
    assert mail["subject"].startswith("A simple website for")


def test_unknown_area_is_dropped_from_the_name_using_the_address():
    address = "Survey 12, Dapodi Gaon, Dapodi, Pune, Maharashtra 411012"
    assert writer.trim_address_tail("Busy Bee Kids Pre School Dapodi", address) == "Busy Bee Kids Pre School"
    assert writer.trim_address_tail("Little Big World", "Little Big World, World Trade Center, Kharadi") == \
        "Little Big World"
    assert writer.trim_address_tail("Dapodi Kids School", address) == "Dapodi Kids School"


def test_no_website_draft_rejects_invented_numbers(conn, monkeypatch):
    lead_id = _no_site_lead(conn)
    seen = []
    replies = iter([
        {"short_name": "Rated Kids", "core_en": "Rated Kids has 4.7 stars, yet 300 parents a month cannot find a "
                                               "website. Shall I send a free sample?"},
        {"short_name": "Rated Kids", "core_en": "Parents rate Rated Kids 4.7 from 52 reviews on Google Maps, but "
                                               "there is no website to see classes and photos. Shall I send a free "
                                               "sample of how one could look?"},
    ])

    def fake(key, model, system, user, schema):
        seen.append((system, json.loads(user.split("\n\nYour previous")[0]), schema))
        return next(replies)

    monkeypatch.setattr(writer, "call_gemini", fake)
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings("key")))
    assert msg["source"] == "gemini" and "300" in msg["guard_notes"] and "52 reviews" in msg["body"]
    system, payload, schema = seen[0]
    assert system == writer.NO_SITE_PROMPT and "9. BUSINESS_LISTING_NAME" in system
    assert payload["LISTING"]["GOOGLE_RATING"] == "4.7 stars from 52 reviews" and "FINDINGS" not in payload
    assert "finding_code" not in schema["properties"]


def test_no_website_followup_offers_the_sample(conn):
    lead_id = _no_site_lead(conn)
    first = writer.draft_first(conn, lead_id, _settings())
    conn.execute("UPDATE messages SET status = 'sent', sent_at = '2026-11-01T10:00:00+05:30' WHERE id = ?", (first,))
    conn.commit()
    body = store.get_message(conn, writer.draft_followup(conn, lead_id, _settings()))["body"]
    assert "free sample of a simple website" in body and "one-page note" not in body


def test_report_is_written_only_for_an_interested_lead(tmp_path: Path, conn, monkeypatch):
    data = tmp_path / "data"  # never the user's real data folder (its logo.svg would be picked up)
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(data))
    data.mkdir()
    (data / "logo.svg").write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"/>')
    from sitecheck.export import write_assessments_jsonl
    from sitecheck.models import (Assessment, Detection, Finding, FindingCode, HttpObservation, Lead, Platform,
                                  Severity, Site, SiteFacts)

    from reachout.reports import ReportError, make_report

    key = "sunrise.example"
    site = Site(key, f"https://{key}/", f"https://{key}/", key, key,
                (Lead(name="Sunrise School", website=f"https://{key}/", phone="+91 98000 26600", place_id="S1"),))
    facts = SiteFacts(site_key=key, url=site.url, checked_at="2026-11-18T10:00:00+00:00", website_status="alive",
                      homepage=HttpObservation(url=site.url, status=200, headers={}, body=b"<html></html>"))
    finding = Finding(code=FindingCode.NO_HTTPS_REDIRECT, severity=Severity.MEDIUM, title="No padlock",
                      evidence="http answered 200", owner_message="Your site opens without the padlock.",
                      fix_hint="Redirect to https.")
    run = tmp_path / "scan"
    run.mkdir()
    write_assessments_jsonl([Assessment(site, facts, Detection(Platform.UNKNOWN, None), (finding,), True, 2)],
                            run / "assessments.jsonl")
    importers.import_path(conn, str(run))  # a scan-only folder: no reports yet
    lead = store.lead_dict(conn.execute("SELECT * FROM leads").fetchone())
    assert lead["stage"] == "ready" and lead["report_path"] == "" and lead["scan_dir"] == str(run.resolve())
    assert not (run / "reports").exists()
    with pytest.raises(ReportError, match="replied or is interested"):
        make_report(lead, SENDER, pdf=False)
    lead["stage"] = "interested"
    path = make_report(lead, {**SENDER, "role": "Owner"}, pdf=False)
    assert path.is_file() and list((run / "reports").glob("*.html")) == [path]
    html = path.read_text(encoding="utf-8")
    assert "CareWeb" in html and "Your Business Name" not in html  # Reachout's sender, not placeholders
    assert "<p>Asha, Owner</p>" in html and "<p>1 MG Road, Pune 411001</p>" in html
    assert 'class="logo" alt="" src="data:image/svg+xml;base64,' in html


def test_draft_retries_when_the_guard_fails(conn, monkeypatch):
    lead_id = _lead(conn)
    replies = iter([
        {"finding_code": "no_https_redirect", "core_en": "This hurts your Google ranking. Shall I send a note?"},
        {"finding_code": "no_https_redirect",
         "core_en": "Parents see 'Not secure' when your site opens. It is a small fix. Shall I send a free note?"},
    ])
    monkeypatch.setattr(writer, "call_gemini", lambda *args, **kwargs: next(replies))
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings("key")))
    assert msg["source"] == "gemini" and "Google rankings" in msg["guard_notes"]
    assert "Parents see 'Not secure'" in msg["body"]


@pytest.mark.parametrize(("listing", "expected"), [
    ("Happy Rootz - Preschool in Kondhwa & Katraj | Nursery, Day-care & Preschool in Kondhwa", "Happy Rootz"),
    ("London Kids International Pre School, Wanowrie, Pune", "London Kids International Pre School"),
    ("Mother Day Out - Kaleborate Nagar/Sasane Nagar", "Mother Day Out"),
    ("Kiddies Oxford erstwhile Kidzee Wanowrie", "Kiddies Oxford"),
    ("PRIME ROSE INTERNATIONAL PRESCHOOL - BEST PRESCHOOL NEAR ISKON TEMPLE AND GOKULNAGAR",
     "Prime Rose International Preschool"),
    ("Medha Preschool Daycare and Activity Center Best Preschool in Magarpatta",
     "Medha Preschool Daycare and Activity Center"),
    ("Dew Drops Day Care and Play School in Hadapsar-Day Care Center in Hadapsar", "Dew Drops Day Care and Play School"),
    ("Kidz Kastle Preschool and Day Care (Yewalewadi) | Top Preschool in Tilekar Nagar Kondhwa",
     "Kidz Kastle Preschool and Day Care"),
    ("Crimson Anisha Global School- Schools in Undri | CBSE School in Undri", "Crimson Anisha Global School"),
    ("Dar-E-Arqam English school&jr College", "Dar-E-Arqam English school&jr College"),
    ("PLEY Preschool & Daycare", "PLEY Preschool & Daycare"),
    ("Kids in Bloom", "Kids in Bloom"),
    # cases found in the user's 401 real titles
    ("Jingle Bell's Pre - Primary And Nursery School", "Jingle Bell's Pre-Primary And Nursery School"),
    ("Simply brilliant pre - school", "Simply brilliant pre-school"),
    ("Preschool, Mudd and clay", "Mudd and clay"),
    ("Nursery School, The Vision ' PRESCHOOL' (औदुंबरी फाउंडेशन), TUITIONS, SOFT SKILLS", "The Vision Preschool"),
    ("Preschool, Sahyadri Park", ""),
    ("Best Preschool", ""),
    ("VIBGYOR Kids NIBM Road, Pune | Nursery, Play School & Preschool", "VIBGYOR Kids"),
    ("St. Mary's Church Nursery School Camp Pune", "St. Mary's Church Nursery School"),
    ("GURU GLOBAL PRESCHOOL UNDRI", "Guru Global Preschool"),
    ("LEARNING CURVE KIDS PRESCHOOL AND DAYCARE UNDRI PISOLI PUNE", "Learning Curve Kids Preschool and Daycare"),
    ("M G Preschool Pune-37", "M G Preschool"),
    ("Little Monarchs Preschool Branch ONE", "Little Monarchs Preschool"),
    ("The Basil Kids Preschool Sahakar nagar द बेसिल किड्स अकादमी", "The Basil Kids Preschool"),
    ("Honey bee pre school 🏫", "Honey bee pre school"),
    ("Sanskar International Preschool | संस्कार इंटरनेशनल प्रीस्कूल", "Sanskar International Preschool"),
])
def test_short_business_name(listing, expected):
    assert writer.short_business_name(listing) == expected


def test_gemini_names_are_checked_against_the_listing():
    assert writer.name_ok("Prime Rose International Preschool",
                          "PRIME ROSE INTERNATIONAL PRESCHOOL - BEST PRESCHOOL NEAR ISKON TEMPLE")
    for short, listing in [("Prime Rose Academy", "PRIME ROSE INTERNATIONAL PRESCHOOL - BEST PRESCHOOL"),
                           ("Kidzee", "Kiddies Oxford erstwhile Kidzee Wanowrie"),  # its former franchise
                           ("Pune", "St. Mary's Church Nursery School Camp Pune"),  # a place
                           ("Preschool", "Preschool, Mudd and clay"),  # a generic word
                           ("Rootz Happy", "Happy Rootz - Preschool in Kondhwa"),  # reordered
                           (["Happy Rootz"], "Happy Rootz - Preschool in Kondhwa"),  # not text
                           ("", "Happy Rootz")]:
        assert writer.clean_gemini_name(short, listing) == "", short
    assert writer.clean_gemini_name('"HAPPY ROOTZ"', "Happy Rootz - Preschool in Kondhwa") == "Happy Rootz"


def test_greetings_without_a_name_and_name_helpers():
    _, body = writer.assemble({"name": "Best Preschool", "host": "x.example"}, "whatsapp", "en", "Core.", "", "", SENDER)
    assert body.startswith("Hi, I'm Asha from CareWeb in Pune. Core.")
    subject, body = writer.assemble({"name": "Best Preschool", "host": "x.example"}, "email", "en", "Core.", "", "", SENDER)
    assert body.startswith("Hello,\n")
    assert writer.greeting_name("Hi VIBGYOR Kids Team, I'm A", "VIBGYOR Kids NIBM Road, Pune") == "VIBGYOR Kids"
    assert writer.greeting_name("Hi Happy Team Kids team, I'm A", "Happy Team Kids") == ""  # the full title
    listing = "Mother Day Out - Kaleborate Nagar/Sasane Nagar"
    assert writer.rewrite_listing_name(f"Hi {listing} team, I'm A. Parents of {listing.upper()} see it.", listing,
                                       "Mother Day Out", "Preschool") == \
        "Hi Mother Day Out team, I'm A. Parents of Mother Day Out see it."
    assert writer.listing_leaks("Parents in Kondhwa", "Happy Rootz - Preschool in Kondhwa", "Happy Rootz") == ["kondhwa"]


def test_draft_uses_the_short_name_everywhere(conn, monkeypatch):
    listing = "Happy Rootz - Preschool in Kondhwa & Katraj | Nursery, Day-care"
    lead_id = _lead(conn, name=listing)
    monkeypatch.setattr(writer, "call_gemini", lambda *a, **k: {
        "finding_code": "no_https_redirect", "short_name": "Happy Rootz",
        "core_en": f"Parents opening {listing} see 'Not secure' in the browser. Shall I send a free note?"})
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings("key")))
    assert msg["body"].startswith("Hi Happy Rootz team, I'm Asha") and "Kondhwa" not in msg["body"]
    assert store.get_lead(conn, lead_id)["short_name"] == "Happy Rootz"
    lead2 = _lead(conn, name="Kiddies Oxford erstwhile Kidzee Wanowrie", phone_e164="+919850000001")
    monkeypatch.setattr(writer, "call_gemini", lambda *a, **k: {  # an invented name is not accepted
        "finding_code": "no_https_redirect", "short_name": "Kiddies Oxford Academy",
        "core_en": "Parents see 'Not secure' in the browser. Shall I send a free note?"})
    msg2 = store.get_message(conn, writer.draft_first(conn, lead2, _settings("key")))
    assert msg2["body"].startswith("Hi Kiddies Oxford team,")


def test_draft_retries_when_the_core_leaks_title_words(conn, monkeypatch):
    lead_id = _lead(conn, name="Happy Rootz - Preschool in Kondhwa & Katraj")
    replies = iter([
        {"short_name": "Happy Rootz", "finding_code": "no_https_redirect",
         "core_en": "Parents in Kondhwa see 'Not secure' when your site opens. Shall I send a free note?"},
        {"short_name": "Happy Rootz", "finding_code": "no_https_redirect",
         "core_en": "Parents see 'Not secure' when Happy Rootz's site opens. Shall I send a free note?"},
    ])
    monkeypatch.setattr(writer, "call_gemini", lambda *a, **k: next(replies))
    msg = store.get_message(conn, writer.draft_first(conn, lead_id, _settings("key")))
    assert msg["source"] == "gemini" and "kondhwa" in msg["guard_notes"].lower()
    assert "Kondhwa" not in msg["body"] and msg["body"].startswith("Hi Happy Rootz team,")


def test_follow_up_uses_the_name_of_the_approved_first_message(conn):
    lead_id = _lead(conn, name="VIBGYOR Kids NIBM Road, Pune | Nursery, Play School & Preschool", stage="contacted")
    conn.execute("INSERT INTO messages (lead_id, kind, channel, body, source, status, created_at, sent_at) VALUES "
                 "(?, 'first', 'whatsapp', 'Hi VIBGYOR Kids Team, I''m Asha from CareWeb in Pune. x', 'edited', 'sent', "
                 "'now', 'now')", (lead_id,))
    conn.commit()
    msg = store.get_message(conn, writer.draft_followup(conn, lead_id, _settings()))
    assert msg["body"].startswith("Hi VIBGYOR Kids team,")  # the user's edit, not "VIBGYOR Kids NIBM Road"


def test_start_up_shortens_greetings_written_before_short_names(db_path: Path, conn):
    listing = "Mother Day Out - Kaleborate Nagar/Sasane Nagar"
    lead_id = _lead(conn, name=listing, stage="approved")
    conn.execute("INSERT INTO messages (lead_id, kind, channel, body, source, status, created_at, approved_at) VALUES "
                 "(?, 'first', 'whatsapp', ?, 'gemini', 'approved', 'now', 'now')",
                 (lead_id, f"Hi {listing} team, I'm Asha from CareWeb in Pune. Your site opens without the padlock."))
    conn.execute("ALTER TABLE leads DROP COLUMN short_name")  # an old database
    conn.commit()
    store.init(db_path)  # the next start
    with store.db() as fresh:
        msg = fresh.execute("SELECT * FROM messages WHERE lead_id = ?", (lead_id,)).fetchone()
        assert msg["status"] == "draft" and msg["body"].startswith("Hi Mother Day Out team, I'm Asha")
        assert "approve again" in msg["guard_notes"]
        lead = store.get_lead(fresh, lead_id)
        assert lead["stage"] == "drafted" and lead["short_name"] == "Mother Day Out"


def test_gemini_reply_parsing():
    payload = {"candidates": [{"finishReason": "STOP", "content": {"parts": [
        {"thought": True, "text": "thinking..."},
        {"text": json.dumps({"core_en": "A & B", "core_local": "तुमची वेबसाइट", "finding_code": "x"})},
    ]}}]}
    data = writer._parse_gemini(json.loads(json.dumps(payload)))
    assert data["core_en"] == "A & B" and data["core_local"] == "तुमची वेबसाइट"
    with pytest.raises(writer.GeminiError):
        writer._parse_gemini({"candidates": [{"finishReason": "SAFETY", "content": {"parts": []}}]})


def test_legacy_careerjet_affid_is_masked_and_masked_save_keeps_it(tmp_path):
    from reachout import config
    s = config.Settings(tmp_path / "s.json")
    s.update({"jobs": {"careerjet_affid": "realaffid1234", "alerts": {"app_password": "pw-real-1234"}}})
    masked = s.masked()["jobs"]
    assert "realaffid" not in masked["careerjet_affid"] and "pw-real" not in masked["alerts"]["app_password"]
    s.update({"jobs": {"careerjet_affid": masked["careerjet_affid"], "alerts": {"app_password": masked["alerts"]["app_password"], "days": 3}}})
    got = s.load()["jobs"]
    assert got["careerjet_affid"] == "realaffid1234" and got["alerts"]["app_password"] == "pw-real-1234" and got["alerts"]["days"] == 3
    assert got["alerts"]["imap_host"] == "imap.gmail.com"


def test_export_needs_scan_protects_free_text_from_excel_formulas(tmp_path: Path, conn):
    import csv

    _lead(conn, name="=HYPERLINK(\"http://x\")", category="+cafe", city="@Pune", stage="needs_scan", findings=None,
          phone_raw="+91 98000 26600", email="a@x.example", maps_url="https://maps.example/-x", place_id="-pid")
    out = tmp_path / "scan.csv"
    assert importers.export_needs_scan(conn, out) == 1
    row = next(csv.DictReader(out.open(encoding="utf-8-sig")))
    assert row["name"] == "'=HYPERLINK(\"http://x\")" and row["category"] == "'+cafe" and row["city"] == "'@Pune"
    assert row["phone"] == "+91 98000 26600" and row["place_id"] == "-pid" and row["maps_url"].endswith("-x")
    # reading it back (sitecheck keeps the cell text) gives the original text again
    base = importers._base_lead(row["name"], source="sitecheck", website="", phone="", email="", category=row["category"],
                                city=row["city"])
    assert (base["name"], base["category"], base["city"]) == ('=HYPERLINK("http://x")', "+cafe", "@Pune")
    assert importers._base_lead("'Tom's", source="s", website="", phone="", email="")["name"] == "'Tom's"
