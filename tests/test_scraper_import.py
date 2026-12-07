"""The scraper's full export, its job list and result files, and the server route (no network, no real scraper)."""

import csv
import io
import json
import os
import queue
import threading
import time
import types
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from reachout import importers, scraper_exports, server, store
from reachout.config import Settings

FULL_HEADER = ("input_id,link,title,category,address,open_hours,popular_times,website,phone,plus_code,review_count,"
               "review_rating,reviews_per_rating,latitude,longitude,cid,status,descriptions,reviews_link,thumbnail,"
               "timezone,price_range,data_id,street_view_url,place_id,images,reservations,order_online,menu,owner,"
               "complete_address,credit_cards_accepted,about,user_reviews,user_reviews_extended,emails,"
               "review_collection").split(",")
LEADS_HEADER = ("name,category,address,city,postal_code,country,phone,website,rating,reviews_count,emails,maps_url,"
                "place_id,cid,business_status,latitude,longitude,keyword").split(",")
JOB = "11111111-2222-3333-4444-555555555555"
JOB2 = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
JOB3 = "99999999-2222-3333-4444-555555555555"
JOB4 = "bbbbbbbb-2222-3333-4444-555555555555"


def _write(path: Path, header, rows) -> Path:
    buf = io.StringIO(newline="")
    w = csv.writer(buf)
    w.writerow(header)
    w.writerows(rows)
    path.write_text(buf.getvalue(), encoding="utf-8-sig", newline="")
    return path


def _leads_row(name: str, phone: str = "+919800026600", place_id: str = "PX") -> list[str]:
    d = dict.fromkeys(LEADS_HEADER, "")
    d.update(name=name, phone=phone, place_id=place_id, country="IN", city="Pune")
    return [d[h] for h in LEADS_HEADER]


def _full_rows():
    def row(**kw):
        d = dict.fromkeys(FULL_HEADER, "")
        d.update(kw)
        return [d[h] for h in FULL_HEADER]

    ia = json.dumps({"borough": "Police Colony", "street": "186/9, Dimtimkar Rd", "city": "Mumbai",
                     "postal_code": "400008", "state": "Maharashtra", "country": "IN"})
    us = json.dumps({"city": "Las Vegas", "postal_code": "89101", "state": "NV", "country": "US"})
    return [
        row(link="https://maps.google.com/?cid=1", title="Little Stars Preschool", category="Preschool",
            address="186/9, Dimtimkar Rd,\nNagpada", phone="077388 58998", website="", review_count="12",
            review_rating="4.500000", cid="1", place_id="P1", status="CLOSED", complete_address=ia,
            emails="a@clinic.in, b@gmail.com", user_reviews="x" * 300_000, images="[1,2]"),
        row(link="https://maps.google.com/?cid=2", title="Vegas Kids", category="Daycare", address="1 Main St",
            phone="(702) 564-1234", website="https://vegaskids.example", review_count="3", review_rating="5.000000",
            cid="2", place_id="P2", complete_address=us),
    ]


@pytest.fixture
def conn(tmp_path: Path, monkeypatch):
    (tmp_path / "data").mkdir()
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path / "data"))
    store.init(tmp_path / "reachout.db")
    connection = store.connect(tmp_path / "reachout.db")
    yield connection
    connection.close()


def _leads(conn):
    return [store.lead_dict(r) for r in conn.execute("SELECT * FROM leads ORDER BY id")]


def test_full_export_import(tmp_path: Path, conn):
    path = _write(tmp_path / "preschool in mumbai.csv", FULL_HEADER, _full_rows())
    result = importers.import_path(conn, str(path))
    assert result["new"] == 2 and result["batch"] == "preschool in mumbai"
    a, b = _leads(conn)
    assert (a["name"], a["phone_e164"], a["email"], a["pincode"], a["city"]) == (
        "Little Stars Preschool", "+917738858998", "a@clinic.in", "400008", "Mumbai")
    assert a["maps_url"] == "https://maps.google.com/?cid=1" and a["rating"] == 4.5 and a["reviews"] == 12
    assert "Nagpada" in a["address"] and a["listing_status"] == "CLOSED"
    assert b["phone_e164"] == "+17025641234" and b["pincode"] == "89101"
    heavy = {"user_reviews", "user_reviews_extended", "images", "popular_times", "about", "reviews_per_rating",
             "menu", "owner", "descriptions", "thumbnail", "open_hours"}
    for lead in (a, b):
        assert not heavy & set(lead["extra"] or {})
    assert "x" * 1000 not in json.dumps(a["extra"])


def test_leads_file_import_unchanged(tmp_path: Path, conn):
    d = dict.fromkeys(LEADS_HEADER, "")
    d.update(name="Sunrise Kids", category="Preschool", address="1 Road", city="Pune", postal_code="411001",
             country="IN", phone="+919800026600", rating="4.2", reviews_count="9", emails="a@b.co",
             maps_url="https://maps/1", place_id="PX", cid="77")
    path = _write(tmp_path / "x-leads.csv", LEADS_HEADER, [[d[h] for h in LEADS_HEADER]])
    result = importers.import_path(conn, str(path))
    assert result["new"] == 1 and result["batch"] == "x-leads"
    (lead,) = _leads(conn)
    assert (lead["phone_e164"], lead["email"], lead["pincode"], lead["place_id"], lead["rating"]) == (
        "+919800026600", "a@b.co", "411001", "PX", 4.2)


def test_header_only_file(tmp_path: Path, conn):
    for header in (FULL_HEADER, LEADS_HEADER):
        path = _write(tmp_path / "empty.csv", header, [])
        with pytest.raises(ValueError, match="no places"):
            importers.import_path(conn, str(path))
    with pytest.raises(ValueError, match="not found"):
        importers.import_path(conn, str(tmp_path / "missing.csv"))


def test_batch_name(tmp_path: Path, conn, monkeypatch):
    folder = tmp_path / "scraper"
    folder.mkdir()
    Settings(tmp_path / "data" / "settings.json").update({"scraper": {"folder": str(folder)}})
    monkeypatch.setattr(scraper_exports, "fetch_jobs",
                        lambda url, timeout=2.0: [{"ID": JOB, "Name": "mumbai preschool", "Status": "ok"}])
    path = _write(folder / f"{JOB}-leads.csv", LEADS_HEADER, [_leads_row("Sunrise Kids")])
    assert importers.import_path(conn, str(path))["batch"] == "mumbai preschool"
    other = _write(tmp_path / "plain.csv", LEADS_HEADER, [_leads_row("Other Kids", "+919800026611", "PY")])
    assert importers.import_path(conn, str(other), batch="  my batch ")["batch"] == "my batch"
    assert importers.import_path(conn, str(path), batch="forced")["batch"] == "forced"


def test_list_exports(tmp_path: Path):
    folder = tmp_path
    now = time.time()
    ok = _write(folder / f"{JOB}-leads.csv", LEADS_HEADER, [_leads_row("A"), _leads_row("B")])
    working = _write(folder / f"{JOB2}-leads.csv", LEADS_HEADER, [_leads_row("C")])
    _write(folder / f"{JOB3}-leads.csv", LEADS_HEADER, [])  # header only
    jobs = [{"ID": JOB, "Name": "mumbai preschool", "Date": "2026-11-23T06:15:27Z", "Status": "ok"},
            {"ID": JOB2, "Name": "later", "Date": "2026-11-23T07:00:00Z", "Status": "working"}]
    got = scraper_exports.list_exports(folder, jobs, {"mumbai preschool"}, now)
    assert len(got) == 1 and got[0]["name"] == "mumbai preschool" and got[0]["places"] == 2
    assert got[0]["imported"] is True and got[0]["batch"] == "mumbai preschool" and got[0]["path"] == str(ok)
    assert got[0]["date"].startswith("2026-11-23T06:15:27")
    assert scraper_exports.list_exports(folder, jobs, set(), now)[0]["imported"] is False
    # scraper offline: only files nobody touched for 2 minutes
    assert scraper_exports.list_exports(folder, None, set(), now) == []
    old = now - 600
    os.utime(ok, (old, old))
    got = scraper_exports.list_exports(folder, None, set(), now)
    assert [g["job_id"] for g in got] == [JOB] and got[0]["name"] == ok.stem
    os.utime(working, (old, old))
    assert {g["job_id"] for g in scraper_exports.list_exports(folder, None, set(), now)} == {JOB, JOB2}
    (folder / f"{JOB4}-leads.csv").write_bytes(b"\xff\xfe\x00\x00broken")
    os.utime(folder / f"{JOB4}-leads.csv", (old, old))
    assert len(scraper_exports.list_exports(folder, None, set(), now)) == 2  # the broken file adds nothing, no error
    assert scraper_exports.list_exports(tmp_path / "nope", None, set(), now) == []


def test_list_exports_same_job_name(tmp_path: Path):
    _write(tmp_path / f"{JOB}-leads.csv", LEADS_HEADER, [_leads_row("A")])
    _write(tmp_path / f"{JOB2}-leads.csv", LEADS_HEADER, [_leads_row("B")])
    jobs = [{"ID": JOB, "Name": "mumbai preschool", "Date": "2026-11-23T06:15:27Z", "Status": "ok"},
            {"ID": JOB2, "Name": "mumbai preschool", "Date": "2026-11-23T07:14:36Z", "Status": "ok"}]
    first = scraper_exports.list_exports(tmp_path, jobs, set(), time.time())
    batches = [g["batch"] for g in first]
    assert len(set(batches)) == 2 and all(b.startswith("mumbai preschool (") for b in batches)
    marked = scraper_exports.list_exports(tmp_path, jobs, {batches[0]}, time.time())
    assert [g["imported"] for g in marked] == [True, False]


def test_fetch_jobs_refuses_non_local():
    assert scraper_exports.fetch_jobs("http://example.com:8080") is None
    assert scraper_exports.fetch_jobs("http://127.0.0.1.evil.example:8080") is None
    assert scraper_exports.fetch_jobs("file:///etc/passwd") is None


class FakeSender:
    def snapshot(self) -> dict:
        return {"mb_next_due": {}}


def test_server_route(tmp_path: Path, conn, monkeypatch):
    folder = tmp_path / "scraper"
    folder.mkdir()
    _write(folder / f"{JOB}-leads.csv", LEADS_HEADER, [_leads_row("A")])
    settings = Settings(tmp_path / "data" / "settings.json")
    settings.update({"scraper": {"folder": str(folder)}})
    monkeypatch.setattr(scraper_exports, "fetch_jobs",
                        lambda url, timeout=2.0: [{"ID": JOB, "Name": "j", "Status": "ok"}])
    app = server.App(settings, FakeSender(), types.SimpleNamespace(jobs=queue.Queue(), current=""), "tok", 1, None)
    route = next(h for m, p, h in app.routes if m == "GET" and p.fullmatch("/api/scraper_exports"))
    out = route({})
    assert out["scraper_running"] is True and out["folder"] == str(folder)
    assert [e["name"] for e in out["exports"]] == ["j"]
    # through the real HTTP handler on a free port: same Host + token checks as every /api route
    server.Handler.app = app
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    app.port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        def get(headers):
            c = HTTPConnection("127.0.0.1", app.port, timeout=5)
            c.request("GET", "/api/scraper_exports", headers=headers)
            r = c.getresponse()
            return r.status, json.loads(r.read())

        host = {"Host": f"127.0.0.1:{app.port}"}
        assert get(host)[0] == 403
        assert get({**host, "X-Reachout-Token": "wrong"})[0] == 403
        status, data = get({**host, "X-Reachout-Token": "tok"})
        assert status == 200 and data["exports"][0]["name"] == "j"
        assert get({"Host": "evil.example", "X-Reachout-Token": "tok"})[0] == 403
    finally:
        httpd.shutdown()
        httpd.server_close()
