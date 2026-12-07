"""E-commerce candidates: schema, scoring import, contact finding (fake finders), import as leads."""
import json
import shutil
from pathlib import Path

import pytest

from reachout import ecomleads, jobleads, store

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "h10_sample.csv"
SKIP = ecomleads.DEFAULT_SKIP


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / "r.db"
    store.init(path)
    c = store.connect(path)
    jobleads.ensure_schema(c)
    ecomleads.ensure_schema(c)
    yield c
    c.close()


class Web:
    def __init__(self, pages):
        self.pages = pages

    def __call__(self, url):
        for key, body in self.pages.items():
            if url.startswith(key):
                return 200, url, body
        return 404, url, ""


HOME = "<html><head><title>Weakco - Official</title></head><body><h1>Weakco</h1><a href='/contact'>Contact</a>" + "x " * 200 + "</body></html>"
MX = lambda d: d == "weakco.in"  # noqa: E731


def _row(conn, brand):
    return conn.execute("SELECT * FROM ecom_candidates WHERE brand=?", (brand,)).fetchone()


def _scored(conn, skip=SKIP):
    return ecomleads.score_file(conn, FIXTURE, skip)


def _schema_dump(conn):
    return conn.execute("SELECT sql FROM sqlite_master WHERE name='ecom_candidates'").fetchone()[0]


def test_schema_twice_changes_nothing(conn):
    before = _schema_dump(conn)
    _scored(conn)
    n = len(ecomleads.list_candidates(conn))
    ecomleads.ensure_schema(conn)
    assert _schema_dump(conn) == before and len(ecomleads.list_candidates(conn)) == n
    cols = {r[1] for r in conn.execute("PRAGMA table_info(ecom_candidates)")}
    assert {"brand_key", "findings", "sample_asin", "website_source", "maps_name", "lead_id", "marketplace"} <= cols


def test_score_file_statuses_and_counts(conn):
    res = _scored(conn)
    assert res["added"] > 0 and res["updated"] == 0 and res["too_small"] == 1 and res["too_big"] == 1
    assert res["skipped_brands"] == 1  # iScale
    assert _row(conn, "iScale") is None
    assert _row(conn, "Weakco")["status"] == "new" and _row(conn, "Weakco")["country"] == "IN"
    assert _row(conn, "Tinyco")["status"] == "skipped" and "too small" in _row(conn, "Tinyco")["reason"]
    assert _row(conn, "Hugeco")["status"] == "skipped"
    assert _row(conn, "Overseas Inc")["status"] == "skipped"
    findings = json.loads(_row(conn, "Weakco")["findings"])
    assert findings[0]["code"] == "few_images"
    again = _scored(conn)  # same file again: nothing added, everything updated
    assert again["added"] == 0 and again["updated"] == res["added"]
    c = ecomleads.counts(conn)
    assert c["new"] >= 1 and c["skipped"] >= 3


def test_skip_list_is_editable(conn):
    res = ecomleads.score_file(conn, FIXTURE, ())
    assert res["skipped_brands"] == 0 and _row(conn, "iScale") is not None


def test_latest_h10_file(tmp_path):
    assert ecomleads.latest_h10_file(tmp_path / "nope") is None
    assert ecomleads.latest_h10_file(tmp_path) is None
    a = tmp_path / "IN_AMAZON_blackBoxProducts_1.csv"
    a.write_text("x")
    (tmp_path / "other.csv").write_text("x")
    b = tmp_path / "x_BlackBox_2.xlsx"
    b.write_text("x")
    import os
    os.utime(a, (1, 1))
    assert ecomleads.latest_h10_file(tmp_path) == b


def _ready_weakco(conn):
    _scored(conn)
    r = _row(conn, "Weakco")
    return int(r["id"])


def test_process_email_found(conn):
    cid = _ready_weakco(conn)
    web = Web({"https://weakco.in/contact": "<html><body>hello@weakco.in</body></html>", "https://weakco.in": HOME})
    res = ecomleads.process(conn, [cid], http_get=web, mx=MX, dns_ok=lambda d: d == "weakco.in")
    r = conn.execute("SELECT * FROM ecom_candidates WHERE id=?", (cid,)).fetchone()
    assert res["ready"] == 1 and r["status"] == "ready" and r["email"] == "hello@weakco.in" and r["website_source"] == "guess"


def test_process_phone_only_becomes_ready(conn):
    cid = _ready_weakco(conn)
    web = Web({"https://weakco.in": HOME})  # site up, no email anywhere
    maps = lambda name, city, country: {"name": "Weakco", "website": "", "phone": "+91 98765 43210", "maps_url": "m", "address": ""}  # noqa: E731
    res = ecomleads.process(conn, [cid], maps=maps, maps_gap=0, http_get=web, mx=MX, dns_ok=lambda d: d == "weakco.in")
    r = conn.execute("SELECT * FROM ecom_candidates WHERE id=?", (cid,)).fetchone()
    assert r["status"] == "ready" and r["reason"] == "phone only (WhatsApp)" and r["email"] == ""
    assert res["phone_only"] == 1 and res["maps_used"] == 1


def test_process_no_contact_and_website_needed(conn):
    cid = _ready_weakco(conn)
    res = ecomleads.process(conn, [cid], http_get=Web({"https://weakco.in": HOME}), mx=MX, dns_ok=lambda d: d == "weakco.in")
    assert _row(conn, "Weakco")["status"] == "no_contact" and res["no_contact"] == 1
    other = int(_row(conn, "Tinyco")["id"])
    conn.execute("UPDATE ecom_candidates SET status='new' WHERE id=?", (other,))
    ecomleads.process(conn, [other], http_get=Web({}), mx=MX, dns_ok=lambda d: False)
    assert _row(conn, "Tinyco")["status"] == "website_needed"


def test_maps_cap_is_shared_with_hiring_brands(conn):
    _scored(conn)
    conn.execute("INSERT INTO job_candidates (company,company_key,country,status,created_at,updated_at,maps_tried_at) "
                 "VALUES ('J','j|IN','IN','new','a','a',?)", (jobleads.iso(),))
    conn.commit()
    calls = []
    res = ecomleads.process(conn, None, maps=lambda *a: calls.append(a), maps_cap=1, maps_gap=0, http_get=Web({}),
                            mx=MX, dns_ok=lambda d: False)
    assert calls == [] and res["maps_used"] == 0


def test_not_fit_and_undo(conn):
    cid = _ready_weakco(conn)
    assert ecomleads.mark_not_fit(conn, cid) is True
    assert _row(conn, "Weakco")["status"] == "not_fit"
    assert ecomleads.mark_not_fit(conn, cid) is False
    assert ecomleads.undo_not_fit(conn, cid) is True and _row(conn, "Weakco")["status"] == "new"
    assert ecomleads.undo_not_fit(conn, cid) is False
    conn.execute("UPDATE ecom_candidates SET status='imported' WHERE id=?", (cid,))
    assert ecomleads.mark_not_fit(conn, cid) is False


def _make_ready(conn, brand, **kw):
    _scored(conn)
    sets = {"status": "ready", "website": "https://weakco.in/", "email": "hello@weakco.in", **kw}
    conn.execute(f"UPDATE ecom_candidates SET {', '.join(k + '=?' for k in sets)} WHERE brand=?", (*sets.values(), brand))
    conn.commit()


def test_import_ready_lead_fields(conn):
    _make_ready(conn, "Weakco")
    res = ecomleads.import_ready(conn)
    assert res["imported"] == 1
    lead = conn.execute("SELECT * FROM leads WHERE source='amazon'").fetchone()
    assert lead["name"] == "Weakco" and lead["pitch"] == "amazon_audit" and lead["stage"] == "ready"
    assert lead["email"] == "hello@weakco.in" and lead["host"] == "weakco.in" and lead["country"] == "IN"
    assert lead["import_batch"].startswith("amazon-")
    extra = json.loads(lead["extra"])
    assert extra["source_key"] == "amazon" and extra["marketplace"] == "amazon" and extra["sample_asin"]
    assert extra["findings"] and extra["fit_band"] == "good" and extra["score"] >= 2
    assert extra["sample_title"] not in lead["name"]
    assert _row(conn, "Weakco")["status"] == "imported" and _row(conn, "Weakco")["lead_id"] == lead["id"]


def test_import_phone_only_sets_phone_and_blocks_duplicates(conn):
    _make_ready(conn, "Weakco", email="", website="", phone="+91 98765 43210", maps_name="Weakco")
    ecomleads.import_ready(conn)
    lead = conn.execute("SELECT * FROM leads WHERE source='amazon'").fetchone()
    assert lead["phone_e164"] == "+919876543210" and lead["email"] == ""
    # a second candidate with the same phone is a duplicate
    _make_ready(conn, "Goodco", email="", website="", phone="+91 98765 43210", maps_name="Goodco")
    res = ecomleads.import_ready(conn)
    assert res["imported"] == 0 and res["already"] == 1
    assert conn.execute("SELECT COUNT(*) FROM leads WHERE source='amazon'").fetchone()[0] == 1
    assert ecomleads.import_ready(conn)["imported"] == 0


def test_import_blocks_existing_lead_host(conn):
    _make_ready(conn, "Weakco")
    conn.execute("INSERT INTO leads (source,name,host,stage,created_at,updated_at) VALUES ('maps','Old','weakco.in','ready','a','a')")
    conn.commit()
    res = ecomleads.import_ready(conn)
    assert res["imported"] == 0 and res["already"] == 1 and _row(conn, "Weakco")["reason"] == "already a lead"


def test_import_skips_do_not_contact(conn):
    _make_ready(conn, "Weakco")
    store.add_dnc(conn, {"email": "hello@weakco.in"}, "asked to stop")
    conn.commit()
    res = ecomleads.import_ready(conn)
    assert res["imported"] == 0 and res.get("dnc") == 1 and "Do-Not-Contact" in res["text"]
    assert conn.execute("SELECT COUNT(*) FROM leads WHERE source='amazon'").fetchone()[0] == 0
    row = _row(conn, "Weakco")
    assert row["status"] == "skipped" and row["reason"] == "on the Do-Not-Contact list" and row["lead_id"] is None


# ================================================================================================ upgrade: products, contacts
def _products(conn, brand):
    return conn.execute("SELECT * FROM ecom_products WHERE candidate_id=? ORDER BY score DESC, revenue DESC",
                        (_row(conn, brand)["id"],)).fetchall()


def test_score_file_stores_products_and_replaces_on_rescore(conn):
    _scored(conn)
    prods = _products(conn, "Weakco")
    assert len(prods) == 2 and prods[0]["asin"] == "B0WEAK0001" and prods[0]["score"] >= prods[1]["score"]
    assert json.loads(prods[0]["findings"])[0]["code"] == "few_images"
    r = _row(conn, "Weakco")
    assert r["asins"] == 2 and r["seller"] == "Weak Traders" and r["category"] == "Home & Kitchen" and r["added_by"] == "h10"
    _scored(conn)
    assert len(_products(conn, "Weakco")) == 2  # replaced, not doubled


def test_old_database_migrates_and_rescores(tmp_path):
    path = tmp_path / "old.db"
    store.init(path)
    c = store.connect(path)
    c.execute("""CREATE TABLE ecom_candidates (id INTEGER PRIMARY KEY, marketplace TEXT NOT NULL DEFAULT 'amazon',
        brand TEXT NOT NULL, brand_key TEXT NOT NULL UNIQUE, country TEXT NOT NULL DEFAULT '', score INTEGER NOT NULL DEFAULT 0,
        fit_band TEXT NOT NULL DEFAULT '', findings TEXT NOT NULL DEFAULT '[]', sample_asin TEXT NOT NULL DEFAULT '',
        sample_title TEXT NOT NULL DEFAULT '', product_url TEXT NOT NULL DEFAULT '', monthly_revenue REAL NOT NULL DEFAULT 0,
        website TEXT NOT NULL DEFAULT '', website_source TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL DEFAULT '', maps_name TEXT NOT NULL DEFAULT '', maps_url TEXT NOT NULL DEFAULT '',
        maps_tried_at TEXT, status TEXT NOT NULL DEFAULT 'new', reason TEXT NOT NULL DEFAULT '', lead_id INTEGER,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
    c.execute("INSERT INTO ecom_candidates (brand, brand_key, email, phone, status, created_at, updated_at) "
              "VALUES ('Weakco','weakco|amazon','a@weakco.in','+919876543210','ready','a','a')")
    c.commit()
    ecomleads.ensure_schema(c)
    ecomleads.ensure_schema(c)  # twice: nothing breaks
    cols = {r[1] for r in c.execute("PRAGMA table_info(ecom_candidates)")}
    assert {"asins", "category", "seller", "added_by", "email_source", "phone_source", "contact_name", "found_via",
            "note", "check_log"} <= cols
    row = c.execute("SELECT * FROM ecom_candidates").fetchone()
    assert row["added_by"] == "h10" and row["email_source"] == "site" and row["phone_source"] == "maps"
    d = ecomleads.brand_detail(c, row["id"])
    assert d["products"] == [] and d["log"] == []
    ecomleads.score_file(c, FIXTURE, SKIP)  # re-scoring fills the products
    assert len(ecomleads.brand_detail(c, row["id"])["products"]) == 2
    assert c.execute("SELECT status, email FROM ecom_candidates WHERE brand='Weakco'").fetchone()["email"] == "a@weakco.in"
    c.close()


def test_process_progress_events_steps_and_log(conn):
    cid = _ready_weakco(conn)
    web = Web({"https://weakco.in/contact": "<html><body>hello@weakco.in</body></html>", "https://weakco.in": HOME})
    events = []
    ecomleads.process(conn, [cid], http_get=web, mx=MX, dns_ok=lambda d: d == "weakco.in", events=events.append)
    steps = [e["step"] for e in events]
    assert events[0]["total"] == 1 and events[0]["done"] == 0
    assert "Guessing the website" in steps and "Checking the email can receive mail" in steps
    assert any(s.startswith("Reading weakco.in") for s in steps)
    last = events[-1]
    assert last["done"] == 1 and last["brand"] == "" and last["tally"]["ready"] == 1
    assert last["recent"][0]["brand"] == "Weakco" and last["recent"][0]["outcome"] == "ready"
    log = ecomleads.brand_detail(conn, cid)["log"]
    assert any("weakco.in" in e["text"] and "uess" in e["text"] for e in log)  # the website guess note is kept
    assert any("Email found" in e["text"] for e in log)
    assert _row(conn, "Weakco")["email_source"] == "site" and _row(conn, "Weakco")["reason"] == ""


def test_process_maps_steps_wait_and_phone_only(conn):
    cid = _ready_weakco(conn)
    conn.execute("UPDATE ecom_candidates SET status='new' WHERE brand IN ('Weakco','Goodco','Tinyco')")
    conn.commit()
    web = Web({"https://weakco.in": HOME})
    maps = lambda name, city, country: {"name": "Weakco", "website": "", "phone": "+91 98765 43210", "maps_url": "m", "address": ""}  # noqa: E731
    events = []
    t = [0.0]
    ecomleads.process(conn, None, maps=maps, maps_gap=20, http_get=web, mx=MX, dns_ok=lambda d: False,
                      clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s), events=events.append, limit=3)
    steps = [e["step"] for e in events]
    assert "Looking up on Google Maps" in steps
    assert any(s.startswith("Waiting ") and s.endswith("s before the next Google Maps search") for s in steps)
    assert events[-1]["done"] == 3 and events[-1]["total"] == 3
    assert len(events[-1]["recent"]) == 3 and len({e["brand"] for e in events[-1]["recent"]}) == 3
    assert _row(conn, "Weakco")["phone_source"] in ("maps", "")


def test_process_stop_midway(conn):
    _scored(conn)
    flag = {"stop": False}
    events = []

    def on(ev):
        events.append(ev)
        if ev["done"] >= 1:
            flag["stop"] = True

    res = ecomleads.process(conn, None, http_get=Web({}), mx=MX, dns_ok=lambda d: False, should_stop=lambda: flag["stop"],
                            events=on)
    assert res["done"] == 1 and events[-1]["done"] == 1 < events[-1]["total"] or events[-1]["total"] == 1


# ------------------------------------------------------------------------------------------------ typed contacts
GOOD_MX = lambda d: d in ("weakco.in", "brandx.in")  # noqa: E731


def test_set_contact_email_makes_ready_and_records_source(conn):
    cid = _ready_weakco(conn)
    out = ecomleads.set_contact(conn, cid, {"email": "Owner@Weakco.in", "contact_name": "Asha", "found_via": "linkedin",
                                            "note": "met at expo"}, mx=GOOD_MX)
    assert out["status"] == "ready" and out["lead_updated"] is False
    r = _row(conn, "Weakco")
    assert r["email"].lower() == "owner@weakco.in" and r["email_source"] == "manual" and r["found_via"] == "LinkedIn"
    assert r["contact_name"] == "Asha" and r["note"] == "met at expo" and r["status"] == "ready"
    d = ecomleads.brand_detail(conn, cid)
    assert d["contact"]["email"]["source_text"] == "Typed by you (found on LinkedIn)"
    assert d["reachout"]["method"] == "email" and d["reachout"]["method_text"].startswith("Email - typed by you")
    assert any("You saved" in e["text"] for e in d["log"])


def test_set_contact_refusals(conn):
    cid = _ready_weakco(conn)
    for fields, word in (({"email": "not-an-email"}, "email"), ({"email": "a@nomail.example"}, "cannot receive mail"),
                         ({"phone": "12"}, "phone"), ({"website": "https://instagram.com/x"}, "website"),
                         ({"found_via": "Pigeon"}, "Found via"), ({}, "at least one")):
        with pytest.raises(ValueError) as ei:
            ecomleads.set_contact(conn, cid, fields, mx=GOOD_MX)
        assert word.lower() in str(ei.value).lower()
    store.add_dnc(conn, {"email": "stop@weakco.in"}, "asked")
    conn.commit()
    with pytest.raises(ValueError) as ei:
        ecomleads.set_contact(conn, cid, {"email": "stop@weakco.in"}, mx=GOOD_MX)
    assert "Do-Not-Contact" in str(ei.value)
    with pytest.raises(LookupError):
        ecomleads.set_contact(conn, 9999, {"email": "a@weakco.in"}, mx=GOOD_MX)
    assert _row(conn, "Weakco")["email"] == "" and _row(conn, "Weakco")["status"] == "new"


def test_manual_phone_is_usable_without_maps_name_match(conn):
    cid = _ready_weakco(conn)
    out = ecomleads.set_contact(conn, cid, {"phone": "98765 43210"})
    assert out["status"] == "ready"
    r = _row(conn, "Weakco")
    assert r["phone"] == "+919876543210" and r["phone_source"] == "manual" and r["maps_name"] == ""
    assert ecomleads.usable_phone_of(r) == "+919876543210"
    d = ecomleads.brand_detail(conn, cid)
    assert d["reachout"]["method"] == "whatsapp" and d["reachout"]["method_text"].startswith("WhatsApp - phone only")
    res = ecomleads.import_ready(conn, [cid])
    assert res["imported"] == 1
    lead = conn.execute("SELECT * FROM leads WHERE source='amazon'").fetchone()
    assert lead["phone_e164"] == "+919876543210"


def test_maps_phone_never_overwrites_a_typed_phone(conn):
    cid = _ready_weakco(conn)
    ecomleads.set_contact(conn, cid, {"phone": "+91 98765 43210"})
    conn.execute("UPDATE ecom_candidates SET status='new' WHERE id=?", (cid,))
    conn.commit()
    maps = lambda *a: {"name": "Weakco", "website": "", "phone": "+91 11111 22222", "maps_url": "m", "address": ""}  # noqa: E731
    ecomleads.process(conn, [cid], maps=maps, maps_gap=0, http_get=Web({}), mx=MX, dns_ok=lambda d: False)
    assert _row(conn, "Weakco")["phone"] == "+919876543210"


def test_clearing_contact_returns_to_new_and_website_unlocks_check(conn):
    cid = _ready_weakco(conn)
    ecomleads.set_contact(conn, cid, {"email": "a@weakco.in"}, mx=GOOD_MX)
    out = ecomleads.set_contact(conn, cid, {"email": ""})
    assert out["status"] == "new" and _row(conn, "Weakco")["email_source"] == ""
    conn.execute("UPDATE ecom_candidates SET status='website_needed' WHERE id=?", (cid,))
    out = ecomleads.set_contact(conn, cid, {"website": "weakco.in"})
    assert out["status"] == "new" and _row(conn, "Weakco")["website"] == "https://weakco.in/"
    assert _row(conn, "Weakco")["website_source"] == "manual"


def test_set_contact_on_imported_brand_updates_lead_unless_messaged(conn):
    _make_ready(conn, "Weakco")
    ecomleads.import_ready(conn)
    cid = int(_row(conn, "Weakco")["id"])
    lead_id = _row(conn, "Weakco")["lead_id"]
    out = ecomleads.set_contact(conn, cid, {"email": "boss@weakco.in", "contact_name": "Boss"}, mx=GOOD_MX)
    assert out["lead_updated"] is True and out["status"] == "imported"
    lead = conn.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()
    assert lead["email"] == "boss@weakco.in" and json.loads(lead["extra"])["contact_name"] == "Boss"
    conn.execute("INSERT INTO messages (lead_id, kind, channel, body, source, status, created_at) "
                 "VALUES (?, 'first', 'email', 'hi', 'template', 'sent', 'a')", (lead_id,))
    conn.commit()
    out = ecomleads.set_contact(conn, cid, {"email": "other@weakco.in"}, mx=GOOD_MX)
    assert out["lead_updated"] is False and "already contacted" in out["message"]
    assert conn.execute("SELECT email FROM leads WHERE id=?", (lead_id,)).fetchone()["email"] == "boss@weakco.in"
    assert _row(conn, "Weakco")["email"] == "other@weakco.in"
    d = ecomleads.brand_detail(conn, cid)
    assert d["lead"]["id"] == lead_id and d["lead"]["last_message"]["status"] == "sent"


def test_import_copies_contact_extras(conn):
    _make_ready(conn, "Weakco")
    ecomleads.set_contact(conn, int(_row(conn, "Weakco")["id"]), {"contact_name": "Asha", "found_via": "Call", "note": "n"})
    ecomleads.import_ready(conn)
    extra = json.loads(conn.execute("SELECT extra FROM leads WHERE source='amazon'").fetchone()["extra"])
    assert extra["contact_name"] == "Asha" and extra["found_via"] == "Call" and extra["note"] == "n"


# ------------------------------------------------------------------------------------------------ manual brands
def test_add_manual_brand_scores_with_same_rules(conn):
    out = ecomleads.add_manual_brand(conn, {"brand": "BrandX", "asin": "b0abcdefgh", "images": 3, "rating": "3.4",
                                            "reviews": 20, "fulfillment": "fbm", "trend": -30, "email": "hi@brandx.in"},
                                     mx=GOOD_MX)
    assert out["status"] == "ready" and out["score"] == 3 + 2 + 2 + 1
    assert [f["code"] for f in out["findings"]] == ["few_images", "low_rating", "falling_sales", "fbm"]
    r = _row(conn, "BrandX")
    assert r["added_by"] == "manual" and r["country"] == "IN" and r["sample_asin"] == "B0ABCDEFGH"
    assert r["product_url"].endswith("/dp/B0ABCDEFGH") and r["email_source"] == "manual"
    d = ecomleads.brand_detail(conn, r["id"])
    assert len(d["products"]) == 1 and d["products"][0]["score"] == out["score"]
    assert d["reachout"]["reason_lines"][0].startswith("Only 3 photos")
    assert ecomleads.import_ready(conn, [r["id"]])["imported"] == 1


def test_add_manual_brand_refusals(conn):
    _scored(conn)
    cases = ({"brand": ""}, {"brand": "Weakco", "images": 2}, {"brand": "Fine", "images": 9, "rating": 4.5},
             {"brand": "Fine", "images": 2, "country": "India"}, {"brand": "Fine", "images": 2, "fulfillment": "XX"},
             {"brand": "Fine", "images": "lots"}, {"brand": "Fine", "images": 2, "amazon_url": "https://evil.example/x"},
             {"brand": "Fine", "images": 2, "email": "a@nomail.example"})
    for fields in cases:
        with pytest.raises(ValueError):
            ecomleads.add_manual_brand(conn, fields, mx=GOOD_MX)
    with pytest.raises(ValueError) as ei:
        ecomleads.add_manual_brand(conn, {"brand": "weakco", "images": 2})
    assert "already in the list" in str(ei.value) and "Edit contact" in str(ei.value)
    with pytest.raises(ValueError) as ei:
        ecomleads.add_manual_brand(conn, {"brand": "Fine", "images": 9, "rating": 4.5})
    assert "at least one problem" in str(ei.value)
    assert _row(conn, "Fine") is None


# ------------------------------------------------------------------------------------------------ detail
def test_brand_detail_shape_for_h10_brand(conn):
    cid = _ready_weakco(conn)
    d = ecomleads.brand_detail(conn, cid)
    assert d["ok"] and d["brand"]["brand"] == "Weakco" and d["brand"]["findings"][0]["code"] == "few_images"
    assert [p["asin"] for p in d["products"]][0] == "B0WEAK0001" and d["lead"] is None
    assert d["reachout"]["method"] == "none" and d["reachout"]["method_text"] == "No contact yet"
    assert d["reachout"]["offer"] == "Free 1-page listing audit" and d["reachout"]["reason_lines"]
    assert set(d["contact"]) == {"website", "email", "phone", "contact_name", "found_via", "note"}
    assert ecomleads.brand_detail(conn, 99999) is None
    assert "check_log" not in ecomleads.list_candidates(conn)[0]
