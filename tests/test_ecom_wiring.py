"""E-commerce section wiring: /api/ecom* endpoints, ?segment= on leads / follow-ups / learning, the overview numbers
and the skip-list setting. Lookups and file scoring are stubbed; no network, no real sends."""

import json
import queue
import time
import types
from pathlib import Path

import pytest

from reachout import ecomleads, importers, jobstats, server, store
from reachout.config import Settings, iso, now_ist


class FakeSender:
    commands: "queue.Queue" = queue.Queue()

    def snapshot(self):
        return {"paused": {}, "replies": {}}


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    path = tmp_path / "reachout.db"
    store.init(path)
    return path


@pytest.fixture
def app(tmp_path: Path, db_path, monkeypatch):
    from reachout import jobleads

    a = server.App(Settings(tmp_path / "settings.json"), FakeSender(),
                   types.SimpleNamespace(jobs=queue.Queue(), current=""), "tok", 1, None)
    monkeypatch.setattr(server.App, "_downloads_dir", staticmethod(lambda: tmp_path / "Downloads"))
    with store.connect(db_path) as c:
        jobleads.ensure_schema(c)
        ecomleads.ensure_schema(c)
    a.db_path = db_path  # type: ignore[attr-defined]
    return a


def _wait(a) -> None:
    for _ in range(100):
        if not a.jobs_runner.snapshot()["running"]:
            return
        time.sleep(0.05)
    pytest.fail("run did not finish")


def _lead(conn, source: str, name: str, **kw) -> int:
    lead = {"source": source, "name": name, "category": "", "city": "Pune", "website": "https://x.example",
            "host": "x.example", "phone_raw": "", "phone_e164": "", "phone_type": "", "email": f"{name[:3].lower()}@x.example",
            "findings": None, "language": "", "stage": "ready", "country": "IN", "extra": {}, **kw}
    lead_id = importers._insert(conn, lead)
    conn.commit()
    return lead_id


def _ecom(conn, brand: str, *, status="new", email="", phone="", lead_id=None, marketplace="amazon", findings=None) -> int:
    now = iso()
    cur = conn.execute(
        "INSERT INTO ecom_candidates (marketplace, brand, brand_key, country, score, fit_band, findings, sample_asin, "
        "sample_title, product_url, website, website_source, email, phone, maps_name, maps_url, status, reason, lead_id, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (marketplace, brand, brand.lower() + "|" + marketplace, "IN", 70, "good",
         json.dumps(findings if findings is not None else [{"code": "few_images", "n": 3}]), "B0TEST", "A title",
         "https://amazon.in/dp/B0TEST", "", "", email, phone, "", "", status, "", lead_id, now, now))
    conn.commit()
    return int(cur.lastrowid)


# ------------------------------------------------------------------------------------------------ routes / GET
def test_routes_registered(app):
    def match(method, path):
        return [h.__name__ for m, pat, h in app.routes if m == method and pat.fullmatch(path)]

    assert match("GET", "/api/ecom") == ["ecom_get"]
    assert match("GET", "/api/ecom/overview") == ["ecom_overview"]
    assert match("POST", "/api/ecom/run") == ["ecom_run"]
    assert match("POST", "/api/ecom/bulk") == ["ecom_bulk"]
    assert match("POST", "/api/ecom/skip_list") == ["ecom_skip_list"]
    assert match("POST", "/api/ecom/7/not_fit") == ["ecom_not_fit"]
    assert match("POST", "/api/ecom/7/not_fit_undo") == ["ecom_not_fit"]


def test_ecom_get_shape(app, db_path, tmp_path):
    with store.connect(db_path) as c:
        _ecom(c, "Acme", findings=[{"code": "few_images", "n": 3}])
    out = app.ecom_get({})
    assert set(out) >= {"running", "counts", "candidates", "latest_file", "skip_list", "maps_used_today", "maps_cap", "maps_on"}
    assert out["latest_file"] is None and out["running"]["running"] is False
    assert out["skip_list"] == ["Pesco", "iScale", "Tynor"]
    assert out["candidates"][0]["brand"] == "Acme"
    assert out["candidates"][0]["findings"] == [{"code": "few_images", "n": 3}]  # parsed, not a JSON string
    assert isinstance(out["maps_cap"], int) and isinstance(out["maps_on"], bool)
    assert app.ecom_get({"status": "ready"})["candidates"] == []


# ------------------------------------------------------------------------------------------------ run
def test_run_rejects_bad_paths(app, tmp_path):
    folder = tmp_path / "Downloads"
    folder.mkdir()
    (tmp_path / "notes.txt").write_text("x")
    folder_named = tmp_path / "fake.xlsx"
    folder_named.mkdir()
    bad = [None, 5, "", "   ", "relative.xlsx", str(folder), str(folder_named), str(tmp_path / "notes.txt"),
           str(tmp_path / "missing.xlsx"), r"\\server\share\export.xlsx", "//server/share/export.csv",
           "C:\\x\x00.xlsx", "x" * 600]
    for path in bad:
        with pytest.raises(server.ApiError) as exc:
            app.ecom_run({"path": path})
        assert exc.value.status == 400, path
    with pytest.raises(server.ApiError) as exc:
        app.ecom_run(None)
    assert exc.value.status == 400


def test_run_scores_file_through_the_shared_runner(app, tmp_path, monkeypatch):
    f = tmp_path / "export.csv"
    f.write_text("Brand\n")
    seen: list = []
    monkeypatch.setattr(ecomleads, "score_file",
                        lambda conn, path, skip, **kw: seen.append((Path(path), list(skip))) or {"text": "scored 4 brands"})
    out = app.ecom_run({"path": str(f)})
    assert out["ok"] and out["started"] == "ecom_score"
    _wait(app)
    assert seen == [(f.resolve(), ["Pesco", "iScale", "Tynor"])]
    assert app.ecom_get({})["running"]["last"] == "scored 4 brands"


def test_run_409_while_anything_runs(app, tmp_path):
    f = tmp_path / "export.xlsx"
    f.write_text("x")
    app.jobs_runner.state["running"] = True  # e.g. a hiring-brands search
    with pytest.raises(server.ApiError) as exc:
        app.ecom_run({"path": str(f)})
    assert exc.value.status == 409
    with pytest.raises(server.ApiError) as exc:
        app.ecom_bulk({"ids": [1], "action": "find_contacts"})
    assert exc.value.status == 409
    # and the other way round: a running ecom job blocks a hiring-brands search
    with pytest.raises(server.ApiError) as exc:
        app.jobs_action({}, "process")
    assert exc.value.status == 409


def test_run_error_shown_not_raised(app, tmp_path, monkeypatch):
    f = tmp_path / "export.csv"
    f.write_text("x")

    def boom(conn, path, skip, **kw):
        raise ValueError("this file has no Brand column")

    monkeypatch.setattr(ecomleads, "score_file", boom)
    app.ecom_run({"path": str(f)})
    _wait(app)
    assert app.ecom_get({})["running"]["error"] == "this file has no Brand column"


# ------------------------------------------------------------------------------------------------ bulk / not fit
def test_bulk_validation(app):
    for bad in ({"ids": [1], "action": "delete"}, {"ids": [1]}, {"ids": ["1"], "action": "not_fit"},
                {"ids": [True], "action": "not_fit"}, {"ids": [], "action": "import"},
                {"ids": list(range(1, 502)), "action": "find_contacts"}, {"ids": 5, "action": "import"},
                {"ids": [0], "action": "not_fit"}, {"ids": [-3], "action": "not_fit"}, {"ids": [2**63], "action": "not_fit"},
                {"ids": [10**30], "action": "import"}, None):
        with pytest.raises(server.ApiError) as exc:
            app.ecom_bulk(bad)
        assert exc.value.status == 400, bad


def test_bulk_find_contacts_uses_runner(app, monkeypatch, db_path):
    seen: list = []

    def process(conn, ids=None, **kw):
        seen.append(ids)
        return {"text": "checked 2"}

    monkeypatch.setattr(ecomleads, "process", process)
    out = app.ecom_bulk({"ids": [3, 1, 3], "action": "find_contacts"})
    assert out["ok"] and out["message"]
    _wait(app)
    assert seen == [[1, 3]] and app.ecom_get({})["running"]["last"] == "checked 2"


def test_bulk_not_fit_and_import_409_while_running(app, db_path):
    app.jobs_runner.state["running"] = True
    for action in ("not_fit", "import"):
        with pytest.raises(server.ApiError) as exc:
            app.ecom_bulk({"ids": [1], "action": action})
        assert exc.value.status == 409


def test_bulk_not_fit_touches_only_given_ids(app, db_path):
    with store.connect(db_path) as c:
        ids = [_ecom(c, f"Brand{n}", status="new") for n in range(3)]
    out = app.ecom_bulk({"ids": ids[:2], "action": "not_fit"})
    assert out["ok"] and out["changed"] == 2 and "2" in out["message"]
    with store.connect(db_path) as c:
        st = {r["id"]: r["status"] for r in c.execute("SELECT id, status FROM ecom_candidates")}
    assert st[ids[0]] == st[ids[1]] == "not_fit" and st[ids[2]] == "new"


def test_not_fit_and_undo_routes(app, db_path):
    with store.connect(db_path) as c:
        cid = _ecom(c, "Delta", status="website_needed")
    out = app.ecom_not_fit({}, str(cid), "not_fit")
    assert out["ok"] and out["changed"] == 1 and out["message"]
    with store.connect(db_path) as c:
        assert c.execute("SELECT status FROM ecom_candidates WHERE id = ?", (cid,)).fetchone()[0] == "not_fit"
    assert app.ecom_not_fit({}, str(cid), "not_fit_undo")["changed"] == 1
    out = app.ecom_not_fit({}, str(cid), "not_fit_undo")
    assert out["ok"] and out["changed"] == 0 and out["message"]
    app.jobs_runner.state["running"] = True
    with pytest.raises(server.ApiError) as exc:
        app.ecom_not_fit({}, str(cid), "not_fit")
    assert exc.value.status == 409


def test_bulk_import_ready_creates_amazon_leads(app, db_path):
    with store.connect(db_path) as c:
        ok = _ecom(c, "Readyco", status="ready", email="hi@readyco.example")
        other = _ecom(c, "Newco", status="new")
    out = app.ecom_bulk({"ids": [ok, other], "action": "import"})
    assert out["ok"] and out["changed"] == 1
    with store.connect(db_path) as c:
        row = c.execute("SELECT source, pitch FROM leads").fetchone()
        assert (row["source"], row["pitch"]) == ("amazon", "amazon_audit")
        assert c.execute("SELECT status FROM ecom_candidates WHERE id = ?", (other,)).fetchone()[0] == "new"


# ------------------------------------------------------------------------------------------------ skip list / settings
def test_skip_list_save_and_validation(app):
    out = app.ecom_skip_list({"brands": ["  Pesco ", "Acme  Co", "acme co", "Tynor"]})
    assert out["ok"] and out["skip_list"] == ["Pesco", "Acme Co", "Tynor"]
    assert app.ecom_get({})["skip_list"] == ["Pesco", "Acme Co", "Tynor"]
    assert app.ecom_skip_list({"brands": []})["skip_list"] == []
    assert app.settings.load()["ecom"]["skip_brands"] == []
    for bad in (None, {}, {"brands": "Pesco"}, {"brands": [5]}, {"brands": [""]}, {"brands": ["   "]},
                {"brands": ["x" * 81]}, {"brands": ["a"] * 201}):
        with pytest.raises(server.ApiError) as exc:
            app.ecom_skip_list(bad)
        assert exc.value.status == 400, bad


def test_skip_list_via_settings_endpoint(app):
    assert app.settings.load()["ecom"]["skip_brands"] == ["Pesco", "iScale", "Tynor"]  # default
    out = app.save_settings({"ecom": {"skip_brands": [" Boat ", "Noise"]}})
    assert out["ecom"]["skip_brands"] == ["Boat", "Noise"]
    for bad in ({"ecom": "x"}, {"ecom": {"skip_brands": "Boat"}}, {"ecom": {"skip_brands": [1]}},
                {"ecom": {"skip_brands": ["a"] * 201}}, {"ecom": {"skip_brands": [""]}}):
        with pytest.raises(server.ApiError) as exc:
            app.save_settings(bad)
        assert exc.value.status == 400


# ------------------------------------------------------------------------------------------------ segment filtering
def _three_leads(db_path):
    with store.connect(db_path) as c:
        j = _lead(c, "jobs", "Jobby Brand", pitch="hiring")
        a = _lead(c, "amazon", "Amzy Brand", pitch="amazon_audit")
        m = _lead(c, "maps", "Pune Dental", stage="drafted")
    return j, a, m


def test_leads_segment_filter_and_counts(app, db_path):
    j, a, m = _three_leads(db_path)
    everything = app.leads({})
    assert {l["id"] for l in everything["leads"]} == {j, a, m}
    assert {l["id"]: l["segment"] for l in everything["leads"]} == {j: "ecom", a: "ecom", m: "local"}
    assert app.leads({"segment": "all"})["counts"] == everything["counts"]
    ecom = app.leads({"segment": "ecom"})
    assert {l["id"] for l in ecom["leads"]} == {j, a} and ecom["counts"] == {"ready": 2}
    local = app.leads({"segment": "local"})
    assert [l["id"] for l in local["leads"]] == [m] and local["counts"] == {"drafted": 1}
    assert everything["counts"] == {"ready": 2, "drafted": 1}


def test_bad_segment_is_400(app):
    for fn in (app.leads, app.followups, app.learning_get):
        for bad in ("bogus", "", "ECOM", "local;drop", None):
            with pytest.raises(server.ApiError) as exc:
                fn({"segment": bad})
            assert exc.value.status == 400


def test_followups_segment_filter(app, db_path):
    j, a, m = _three_leads(db_path)
    old = (now_ist() - __import__("datetime").timedelta(days=30)).isoformat()
    with store.connect(db_path) as c:
        for lid in (j, a, m):
            c.execute("UPDATE leads SET stage = 'contacted' WHERE id = ?", (lid,))
            c.execute("INSERT INTO messages (lead_id, kind, channel, status, sent_at, source, angle, body, created_at) "
                      "VALUES (?, 'first', 'email', 'sent', ?, 'ai', 'x', 'hi', ?)", (lid, old, old))
        c.commit()
    assert {r["id"] for r in app.followups({})["due"]} == {j, a, m}
    assert {r["id"] for r in app.followups({"segment": "ecom"})["due"]} == {j, a}
    local = app.followups({"segment": "local"})
    assert [r["id"] for r in local["due"]] == [m] and local["due"][0]["segment"] == "local"
    assert sum(s["sent"] for s in app.followups({"segment": "ecom"})["stats"]) == 2
    assert sum(s["sent"] for s in app.followups({"segment": "local"})["stats"]) == 1
    assert sum(s["sent"] for s in app.followups({})["stats"]) == 3


def test_learning_segment_passed_through(app, monkeypatch):
    from reachout import learning

    seen: list = []
    real = learning.summary

    def spy(conn, settings=None, running=False, segment="local"):
        seen.append(segment)
        return real(conn, settings, running=running, segment=segment)

    monkeypatch.setattr(learning, "summary", spy)
    app.learning_get({"segment": "ecom"})
    app.learning_get({"segment": "local"})
    app.learning_get({})
    assert seen == ["ecom", "local", "local"]


# ------------------------------------------------------------------------------------------------ overview
def test_overview_numbers(app, db_path):
    from reachout import jobleads

    with store.connect(db_path) as c:
        # hiring brands: two candidates, one with an email and an imported + sent lead that replied
        lead = _lead(c, "jobs", "Jobby", stage="replied")
        c.execute("INSERT INTO messages (lead_id, kind, channel, status, sent_at, source, angle, body, created_at) "
                  "VALUES (?, 'first', 'email', 'sent', ?, 'ai', 'x', 'hi', ?)", (lead, iso(), iso()))
        for company, email, lead_id in (("Jobby", "a@jobby.example", lead), ("Other", "", None)):
            c.execute("INSERT INTO job_candidates (company, company_key, country, found_via, found_platform, found_gmail, "
                      "status, email, lead_id, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                      (company, jobleads.company_key(company, "US"), "US", "adzuna", "", "", "ready", email, lead_id, iso(), iso()))
        # amazon: 3 found; 1 with email, 1 with only a phone, 1 with none; the email one is imported, sent, interested
        al = _lead(c, "amazon", "Amzy", stage="interested")
        c.execute("INSERT INTO messages (lead_id, kind, channel, status, sent_at, source, angle, body, created_at) "
                  "VALUES (?, 'first', 'email', 'sent', ?, 'ai', 'x', 'hi', ?)", (al, iso(), iso()))
        _ecom(c, "Amzy", status="imported", email="hi@amzy.example", lead_id=al)
        _ecom(c, "Phoneco", status="ready", phone="+919800000000")
        _ecom(c, "Nobody", status="no_contact")
        c.commit()
    out = app.ecom_overview({})
    by = {s["key"]: s for s in out["sources"]}
    assert set(by) == {"jobs", "amazon"}
    assert by["jobs"] == {"key": "jobs", "found": 2, "contact_found": 1, "imported": 1, "sent": 1, "replied": 1}
    assert by["amazon"] == {"key": "amazon", "found": 3, "contact_found": 2, "imported": 1, "sent": 1, "replied": 1}
    rows = {r["key"]: r for r in out["scorecard"]}
    assert rows["adzuna"]["found"] == 2 and rows["adzuna"]["email_found"] == 1 and rows["adzuna"]["replied"] == 1
    assert rows["amazon"] == {"key": "amazon", "found": 3, "email_found": 1, "imported": 1, "sent": 1, "replied": 1}
    assert out["scorecard"][-1]["key"] == "amazon"


def test_overview_on_empty_database(app):
    out = app.ecom_overview({})
    assert all(s["found"] == 0 for s in out["sources"]) and out["scorecard"][-1] == {
        "key": "amazon", "found": 0, "email_found": 0, "imported": 0, "sent": 0, "replied": 0}


def test_jobstats_module_overview_matches(app, db_path):
    with store.connect(db_path) as c:
        assert jobstats.overview(c) == app.ecom_overview({})


# ------------------------------------------------------------------------------------------------ review fixes (E)
def test_amazon_lead_can_report_and_report_route_builds_mini_audit(app, db_path, monkeypatch):
    import sitecheck.report as screport

    class NoPdf:
        def start(self):
            return False

        def render(self, *a):
            return False

        def close(self):
            pass

    monkeypatch.setattr(screport, "_PdfRenderer", NoPdf)
    findings = [{"code": "few_images", "value": 3}, {"code": "low_rating", "value": 3.7, "extra": {"reviews": 12}}]
    with store.connect(db_path) as c:
        amz = _lead(c, "amazon", "Brandco", stage="interested", pitch="amazon_audit",
                    extra={"findings": findings, "sample_title": "Long Product Title Pack of 3", "marketplace": "amazon"})
        bare = _lead(c, "amazon", "Nofind", stage="interested", pitch="amazon_audit", host="n.example",
                     email="n@n.example", extra={})
        local = _lead(c, "maps", "Localco", stage="interested", host="l.example", email="l@l.example")
    rows = {r["id"]: r for r in app.leads({})["leads"]}
    assert rows[amz]["can_report"] is True
    assert rows[bare]["can_report"] is False and rows[local]["can_report"] is False
    out = app.lead_action({}, str(amz), "report")
    html = Path(out["html"]).read_text(encoding="utf-8")
    assert "Listing mini-audit" in html and "Brandco" in html and "Only 3 photos" in html
    assert "Long Product Title" not in html and "84529 04511" in html
    assert app.leads({})["leads"] and {r["id"]: r for r in app.leads({})["leads"]}[amz]["has_report"] is True


def test_lesson_add_and_review_pass_the_segment(app, db_path, monkeypatch):
    from reachout import writer

    assert app.lesson_add({"market": "india", "text": "Keep it short", "segment": "ecom"})["id"]
    assert app.lesson_add({"market": "india", "text": "Say the city"})["id"]
    assert app.lesson_add({"market": "india", "text": "All means local", "segment": "all"})["id"]
    with store.connect(db_path) as c:
        got = {r["text"]: r["segment"] for r in c.execute("SELECT text, segment FROM lessons")}
    assert got == {"Keep it short": "ecom", "Say the city": "local", "All means local": "local"}
    asked: list = []
    app.learner = types.SimpleNamespace(add_request=lambda which, force=False, segment=None: asked.append((which, segment)),
                                        status=lambda: {"running": False})
    monkeypatch.setattr(writer, "configured", lambda cfg: True)
    app.learning_review({"segment": "ecom"})
    app.learning_review({})
    assert asked == [(None, "ecom"), (None, "local")]
    assert [x["text"] for x in app.learning_get({"segment": "ecom"})["markets"]["india"]["lessons"]] == ["Keep it short"]


def test_ecom_contacts_run_gets_the_maps_gap_setting(app, monkeypatch):
    seen: dict = {}

    def process(conn, ids=None, maps_gap=25, **kw):
        seen["gap"] = maps_gap
        return {"text": "ok"}

    monkeypatch.setattr(ecomleads, "process", process)
    app.settings.update({"jobs": {"maps_gap_seconds": 40}})
    app.ecom_bulk({"ids": [1], "action": "find_contacts"})
    _wait(app)
    assert seen["gap"] == 40.0


# ================================================================================================ upgrade wiring
import base64  # noqa: E402

import openpyxl  # noqa: E402

from reachout import ecom_export, jobleads  # noqa: E402

_MX = lambda d: d in ("weakco.in", "brandx.in")  # noqa: E731


@pytest.fixture
def opened(app, tmp_path, monkeypatch):
    """Never opens Excel: records the paths instead; uploads go to a temp folder."""
    seen: list = []
    monkeypatch.setattr(server.App, "_open_file", staticmethod(lambda p: seen.append(p)))
    monkeypatch.setattr(server.App, "_uploads_dir", staticmethod(lambda: tmp_path / "uploads"))
    monkeypatch.setattr(jobleads, "_default_mx", _MX)
    return seen


def _b64_sheet(tmp_path, rows, name="up.xlsx"):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(ecom_export.TEMPLATE_HEADERS)
    for r in rows:
        ws.append([r.get(h, "") for h in ecom_export.TEMPLATE_HEADERS])
    p = tmp_path / name
    wb.save(p)
    return base64.b64encode(p.read_bytes()).decode()


def test_new_routes_registered(app):
    have = {(m, p.pattern) for m, p, _ in app.routes}
    for m, pat in (("GET", r"/api/ecom/(\d+)"), ("POST", r"/api/ecom/(\d+)/contact"), ("POST", "/api/ecom/add"),
                   ("POST", "/api/ecom/upload"), ("POST", "/api/ecom/export"), ("POST", "/api/ecom/template")):
        assert (m, pat) in have


def test_body_limit_only_raised_for_upload():
    assert server.body_limit("/api/ecom/upload") == 6_000_000
    assert server.body_limit("/api/ecom/add") == 1_000_000 and server.body_limit("/api/leads") == 1_000_000


def test_detail_and_404(app, db_path):
    with store.connect(db_path) as c:
        cid = _ecom(c, "Acme")
    d = app.ecom_detail({}, str(cid))
    assert d["brand"]["brand"] == "Acme" and d["products"] == [] and d["reachout"]["method"] == "none"
    with pytest.raises(server.ApiError) as ei:
        app.ecom_detail({}, "999")
    assert ei.value.status == 404


def test_contact_route_saves_and_validates(app, db_path, opened):
    with store.connect(db_path) as c:
        cid = _ecom(c, "Weakco")
    out = app.ecom_contact({"email": "hi@weakco.in", "found_via": "Instagram"}, str(cid))
    assert out["ok"] and out["status"] == "ready" and out["lead_updated"] is False and out["message"]
    for body, status in (({"email": "x@nomail.example"}, 400), ({"phone": "1"}, 400), ({}, 400)):
        with pytest.raises(server.ApiError) as ei:
            app.ecom_contact(body, str(cid))
        assert ei.value.status == status and ei.value.args[0]
    with pytest.raises(server.ApiError) as ei:
        app.ecom_contact({"note": "x"}, "999")
    assert ei.value.status == 404


def test_writes_409_while_runner_busy(app, db_path, opened, tmp_path):
    with store.connect(db_path) as c:
        cid = _ecom(c, "Weakco")
    app.jobs_runner.state["running"] = True
    for call in (lambda: app.ecom_contact({"note": "n"}, str(cid)), lambda: app.ecom_add({"brand": "Z", "images": 2}),
                 lambda: app.ecom_upload({"name": "a.xlsx", "data_b64": _b64_sheet(tmp_path, [{"Brand": "Weakco"}])})):
        with pytest.raises(server.ApiError) as ei:
            call()
        assert ei.value.status == 409


def test_add_route(app, db_path, opened):
    out = app.ecom_add({"brand": "BrandX", "images": 3, "rating": 3.5, "email": "a@brandx.in"})
    assert out["ok"] and out["id"] and out["score"] >= 5 and out["status"] == "ready" and out["findings"]
    with pytest.raises(server.ApiError) as ei:
        app.ecom_add({"brand": "BrandX", "images": 3})
    assert ei.value.status == 400 and "already" in str(ei.value)
    with pytest.raises(server.ApiError) as ei:
        app.ecom_add({"brand": "Newco", "images": 9})
    assert ei.value.status == 400 and "problem" in str(ei.value)


def test_upload_route_updates_adds_refuses_and_deletes_temp(app, db_path, opened, tmp_path):
    with store.connect(db_path) as c:
        _ecom(c, "Weakco")
    data = _b64_sheet(tmp_path, [{"Brand": "Weakco", "Email": "a@weakco.in"}, {"Brand": "Newco", "Photos": 2},
                                 {"Brand": "Bad", "Email": "q@nomail.example"}])
    out = app.ecom_upload({"name": "up.xlsx", "data_b64": data})
    assert out["ok"] and out["updated"] == 1 and out["added"] == 1 and len(out["refused"]) == 1 and out["text"]
    assert out["refused"][0]["row"] == 4 and out["refused"][0]["brand"] == "Bad"
    assert list((tmp_path / "uploads").iterdir()) == []  # temp file always deleted


def test_upload_route_rejects_bad_files_and_deletes_temp(app, opened, tmp_path):
    for body, status in (({"name": "a.exe", "data_b64": "AAAA"}, 400), ({"name": "a.xlsx", "data_b64": "***"}, 400),
                         ({"name": "a.xlsx", "data_b64": ""}, 400),
                         ({"name": "a.xlsx", "data_b64": base64.b64encode(b"junk").decode()}, 400),
                         ({"name": "a.xlsx", "data_b64": base64.b64encode(b"x" * 4_600_000).decode()}, 413)):
        with pytest.raises(server.ApiError) as ei:
            app.ecom_upload(body)
        assert ei.value.status == status
    up = tmp_path / "uploads"
    assert not up.exists() or list(up.iterdir()) == []
    nobrand = tmp_path / "nb.csv"
    nobrand.write_text("Email\nx@y.in\n")
    with pytest.raises(server.ApiError) as ei:
        app.ecom_upload({"name": "nb.csv", "data_b64": base64.b64encode(nobrand.read_bytes()).decode()})
    assert "Brand column" in str(ei.value)


def test_export_and_template_routes(app, db_path, opened, tmp_path):
    with store.connect(db_path) as c:
        a = _ecom(c, "Acme")
    out = app.ecom_export({"ids": [a, 99999]})
    assert out["ok"] and out["count"] == 1 and Path(out["path"]).is_file() and opened == [Path(out["path"])]
    assert Path(out["path"]).parent == tmp_path / "Downloads"
    for bad in ({}, {"ids": []}, {"ids": ["x"]}, {"ids": list(range(1, 2002))}):
        with pytest.raises(server.ApiError) as ei:
            app.ecom_export(bad)
        assert ei.value.status == 400
    with pytest.raises(server.ApiError):
        app.ecom_export({"ids": [99999]})
    t = app.ecom_template({})
    assert t["ok"] and Path(t["path"]).is_file() and opened[-1] == Path(t["path"])


def test_progress_structure_eta_and_separate_last(app, db_path, monkeypatch):
    with store.connect(db_path) as c:
        ids = [_ecom(c, f"Brand{i}") for i in range(3)]

    import threading
    release = threading.Event()

    def process(conn, ids=None, events=None, should_stop=None, **kw):
        events({"done": 0, "total": 3, "brand": "Brand0", "step": "Guessing the website", "tally": {}, "recent": []})
        time.sleep(0.05)
        events({"done": 1, "total": 3, "brand": "Brand1", "step": "Looking up on Google Maps",
                "tally": {"ready": 1, "phone_only": 0, "website_needed": 0, "no_contact": 0},
                "recent": [{"brand": "Brand0", "outcome": "ready", "detail": "x"}]})
        while not should_stop():
            time.sleep(0.01)
        release.wait(5)
        return {"text": "checked 1"}

    monkeypatch.setattr(ecomleads, "process", process)
    # `events` is a real parameter here, so the runner passes it
    assert app.ecom_bulk({"ids": ids, "action": "find_contacts"})["ok"]
    for _ in range(100):
        pr = app.ecom_get({})["progress"]
        if pr and pr["done"] == 1:
            break
        time.sleep(0.02)
    got = app.ecom_get({})
    pr = got["progress"]
    assert pr["mode"] == "ecom_contacts" and pr["done"] == 1 and pr["total"] == 3 and pr["brand"] == "Brand1"
    assert pr["step"] == "Looking up on Google Maps" and pr["tally"]["ready"] == 1 and pr["recent"][0]["brand"] == "Brand0"
    assert isinstance(pr["eta_seconds"], int) and pr["eta_seconds"] >= 0 and pr["started_at"] and pr["stopping"] is False
    assert got["running"]["running"] is True
    assert app.jobs_runner.stop() is True
    assert app.ecom_get({})["progress"]["stopping"] is True
    release.set()
    _wait(app)
    after = app.ecom_get({})
    assert after["running"]["running"] is False and after["running"]["last"].startswith("Stopped. checked 1")
    assert after["progress"]["done"] == 1 and after["progress"]["brand"] == "" and after["progress"]["stopping"] is False
    # Hiring brands has its own last-run line and no progress key
    jobs_snap = app.jobs_runner.snapshot()
    assert jobs_snap["last"] == "" and "progress" not in jobs_snap


def test_progress_is_null_before_any_run_and_cleared_on_next_run(app, monkeypatch):
    assert app.ecom_get({})["progress"] is None
    monkeypatch.setattr(ecomleads, "process", lambda conn, ids=None, **kw: {"text": "none"})
    app.ecom_bulk({"ids": [1], "action": "find_contacts"})
    _wait(app)
    app.jobs_runner.state["progress"] = {"mode": "ecom_contacts", "done": 1, "total": 1}
    app.ecom_bulk({"ids": [1], "action": "find_contacts"})
    _wait(app)
    assert app.ecom_get({})["progress"] is None


def test_real_process_through_the_runner_reports_events(app, db_path, monkeypatch):
    with store.connect(db_path) as c:
        cid = _ecom(c, "Quietco")
    monkeypatch.setattr(jobleads, "default_http_get", lambda *a, **k: (404, "", ""), raising=False)
    real = ecomleads.process

    def process(conn, ids=None, progress=None, should_stop=None, events=None, **kw):
        return real(conn, ids, progress=progress, should_stop=should_stop, events=events,
                    http_get=lambda u: (404, u, ""), dns_ok=lambda d: False, mx=lambda d: False)

    monkeypatch.setattr(ecomleads, "process", process)
    app.ecom_bulk({"ids": [cid], "action": "find_contacts"})
    _wait(app)
    got = app.ecom_get({})
    assert got["progress"]["done"] == 1 and got["progress"]["tally"]["website_needed"] == 1
    assert got["progress"]["recent"][0]["outcome"] == "website_needed"
    assert "1 checked" in got["running"]["last"]
