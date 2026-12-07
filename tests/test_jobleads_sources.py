"""Job sources: platform/gmail, sightings, blocklist, lead source backfill (no network)."""

import json
from pathlib import Path

import pytest

from reachout import jobleads, store
from reachout.jobleads import add_candidates, import_ready, process


@pytest.fixture
def conn(tmp_path: Path):
    path = tmp_path / "r.db"
    store.init(path)
    c = store.connect(path)
    jobleads.ensure_schema(c)
    yield c
    c.close()


def _row(name, **kw):
    r = {"company": name, "job_title": "Shopify Developer", "location": "Pune, Maharashtra", "country": "IN",
         "job_url": "https://x.example/j/1", "posted": "", "source_id": "1", "category": ""}
    r.update(kw)
    return r


def _cand(conn, name):
    return conn.execute("SELECT * FROM job_candidates WHERE company = ?", (name,)).fetchone()


def test_source_helpers():
    assert jobleads.SOURCE_KEYS == ("adzuna", "jooble", "careerjet", "linkedin", "indeed", "naukri", "alert_other")
    assert jobleads.source_key("alerts", "linkedin") == "linkedin"
    assert jobleads.source_key("alerts", "other") == "alert_other"
    assert jobleads.source_key("alerts", "") == "alert_other"
    assert jobleads.source_key("jooble", "") == "jooble"
    assert jobleads.source_group("adzuna") == "api" and jobleads.source_group("naukri") == "email"
    assert jobleads.source_group("alert_other") == "email"


def test_new_row_stores_platform_gmail_and_sighting(conn):
    add_candidates(conn, [_row("Alpha Foods", platform="indeed", gmail="g1@gmail.com")], "alerts")
    c = _cand(conn, "Alpha Foods")
    assert (c["found_platform"], c["found_gmail"]) == ("indeed", "g1@gmail.com")
    s = conn.execute("SELECT * FROM job_sightings WHERE candidate_id = ?", (c["id"],)).fetchall()
    assert len(s) == 1 and s[0]["platform"] == "indeed" and s[0]["gmail"] == "g1@gmail.com"


def test_duplicate_adds_sighting_not_row(conn):
    add_candidates(conn, [_row("Alpha Foods", platform="indeed", gmail="g1@gmail.com")], "alerts")
    add_candidates(conn, [_row("Alpha Foods", platform="linkedin", gmail="g2@gmail.com")], "alerts")
    add_candidates(conn, [_row("Alpha Foods")], "jooble")
    add_candidates(conn, [_row("Alpha Foods")], "jooble")  # same source again: nothing new
    assert conn.execute("SELECT COUNT(*) FROM job_candidates").fetchone()[0] == 1
    cid = _cand(conn, "Alpha Foods")["id"]
    assert jobleads.sightings_for(conn, [cid]) == {cid: ["jooble", "linkedin", "indeed"]}
    assert conn.execute("SELECT COUNT(*) FROM job_sightings").fetchone()[0] == 3


def test_blocklist_skips_and_counts(conn):
    add_candidates(conn, [_row("Beta Wear")], "adzuna")
    cid = _cand(conn, "Beta Wear")["id"]
    assert jobleads.mark_not_brand(conn, cid) is True
    assert jobleads.mark_not_brand(conn, cid) is False  # idempotent
    assert conn.execute("SELECT prev_status FROM job_blocklist").fetchone()[0] == "new"
    c = _cand(conn, "Beta Wear")
    assert c["status"] == "not_brand" and c["reason"] == "Marked not a brand"
    out = add_candidates(conn, [_row("Beta Wear Pvt Ltd")], "jooble")
    assert out["not_brand"] == 1 and out["new"] == 0 and out["duplicates"] == 0
    assert jobleads.counts(conn)["not_brand"] == 1
    assert conn.execute("SELECT COUNT(*) FROM job_sightings").fetchone()[0] == 1


def test_undo_restores_status(conn):
    add_candidates(conn, [_row("Gamma Home")], "adzuna")
    cid = _cand(conn, "Gamma Home")["id"]
    conn.execute("UPDATE job_candidates SET status = 'no_email' WHERE id = ?", (cid,))
    jobleads.mark_not_brand(conn, cid)
    assert jobleads.undo_not_brand(conn, cid) is True
    assert _cand(conn, "Gamma Home")["status"] == "no_email"
    assert conn.execute("SELECT COUNT(*) FROM job_blocklist").fetchone()[0] == 0
    assert jobleads.undo_not_brand(conn, cid) is False


def test_not_brand_not_imported(conn):
    add_candidates(conn, [_row("Delta Shoes")], "adzuna")
    cid = _cand(conn, "Delta Shoes")["id"]
    conn.execute("UPDATE job_candidates SET status='ready', email='a@delta.example', website='https://delta.example' WHERE id=?", (cid,))
    jobleads.mark_not_brand(conn, cid)
    assert import_ready(conn)["imported"] == 0


def test_migration_twice_and_backfill(tmp_path):
    path = tmp_path / "old.db"
    store.init(path)
    c = store.connect(path)
    c.executescript("""CREATE TABLE job_candidates (id INTEGER PRIMARY KEY, company TEXT NOT NULL,
        company_key TEXT NOT NULL UNIQUE, country TEXT NOT NULL DEFAULT '', job_title TEXT NOT NULL DEFAULT '',
        job_url TEXT NOT NULL DEFAULT '', location TEXT NOT NULL DEFAULT '', posted TEXT NOT NULL DEFAULT '',
        category TEXT NOT NULL DEFAULT '', adzuna_id TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'new',
        reason TEXT NOT NULL DEFAULT '', website TEXT NOT NULL DEFAULT '', website_source TEXT NOT NULL DEFAULT '',
        maps_name TEXT NOT NULL DEFAULT '', maps_url TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
        email TEXT NOT NULL DEFAULT '', lead_id INTEGER, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        maps_tried_at TEXT, found_via TEXT NOT NULL DEFAULT '');""")
    urls = {"a": "https://www.linkedin.com/jobs/view/1", "b": "https://in.indeed.com/viewjob?jk=1",
            "c": "https://www.naukri.com/job-listings-1", "d": "https://other.example/1", "e": ""}
    for k, u in urls.items():
        c.execute("INSERT INTO job_candidates (company, company_key, job_url, created_at, updated_at, found_via)"
                  " VALUES (?,?,?,?,?, 'alerts')", (k, k, u, "t", "t"))
    c.execute("INSERT INTO job_candidates (company, company_key, created_at, updated_at, found_via) VALUES ('z','z','t','t','jooble')")
    c.commit()
    jobleads.ensure_schema(c)
    got = {r["company"]: r["found_platform"] for r in c.execute("SELECT company, found_platform FROM job_candidates")}
    assert got == {"a": "linkedin", "b": "indeed", "c": "naukri", "d": "other", "e": "other", "z": ""}
    before = [tuple(r) for r in c.execute("SELECT * FROM job_sightings ORDER BY candidate_id")]
    assert len(before) == 6
    jobleads.ensure_schema(c)
    jobleads.ensure_schema(c)
    assert [tuple(r) for r in c.execute("SELECT * FROM job_sightings ORDER BY candidate_id")] == before
    c.close()


def test_import_ready_extra_and_lead_backfill(conn):
    add_candidates(conn, [_row("Eps Brands", platform="naukri", gmail="g@gmail.com")], "alerts")
    cid = _cand(conn, "Eps Brands")["id"]
    conn.execute("UPDATE job_candidates SET status='ready', email='hi@epsbrands.example', website='https://epsbrands.example' WHERE id=?", (cid,))
    assert import_ready(conn)["imported"] == 1
    lid = _cand(conn, "Eps Brands")["lead_id"]
    extra = json.loads(conn.execute("SELECT extra FROM leads WHERE id=?", (lid,)).fetchone()[0])
    assert (extra["found_via"], extra["found_platform"], extra["source_key"]) == ("alerts", "naukri", "naukri")
    # an old lead without the keys
    conn.execute("UPDATE leads SET extra = ? WHERE id = ?", (json.dumps({"job_title": "x"}), lid))
    conn.commit()
    assert jobleads.backfill_lead_sources(conn) == 1
    extra = json.loads(conn.execute("SELECT extra FROM leads WHERE id=?", (lid,)).fetchone()[0])
    assert extra["source_key"] == "naukri" and extra["job_title"] == "x"
    assert jobleads.backfill_lead_sources(conn) == 0


def test_set_aside_many_and_process_ids(conn):
    add_candidates(conn, [_row("Zeta A"), _row("Zeta B", source_id="2")], "adzuna")
    a, b = _cand(conn, "Zeta A")["id"], _cand(conn, "Zeta B")["id"]
    assert jobleads.set_aside_many(conn, [a]) == 1
    assert _cand(conn, "Zeta A")["status"] == "skipped" and _cand(conn, "Zeta B")["status"] == "new"
    conn.execute("UPDATE job_candidates SET status = 'no_email' WHERE id = ?", (b,))
    seen = []
    out = process(conn, {"jobs": {"maps_fallback": False}}, ids=[a, b], http_get=lambda u: seen.append(u) or (0, u, ""),
                  dns_ok=lambda d: False, mx=lambda d: False)
    assert out["website_needed"] == 1  # only B was looked at (A is skipped)


def test_skip_leaves_a_not_brand_row_alone_so_undo_still_works(conn):
    # review fix: "Skip" on a not-a-brand row used to orphan its blocklist row (Undo refused, company dropped forever)
    add_candidates(conn, [_row("Kilo Kitchen")], "adzuna")
    cid = _cand(conn, "Kilo Kitchen")["id"]
    jobleads.mark_not_brand(conn, cid)
    jobleads.skip(conn, cid)
    assert _cand(conn, "Kilo Kitchen")["status"] == "not_brand"
    assert jobleads.undo_not_brand(conn, cid) is True
    assert _cand(conn, "Kilo Kitchen")["status"] == "new"
    assert conn.execute("SELECT COUNT(*) FROM job_blocklist").fetchone()[0] == 0
