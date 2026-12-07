"""Jooble / Careerjet job sources: no network, http injected, add_candidates stubbed."""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from reachout import jobleads, jobsources, store
from reachout.config import now_ist
from reachout.jobsources import SourceRefused, calls_today, search_careerjet, search_jooble

KEY = "SECRET-KEY-123"


@pytest.fixture()
def conn(tmp_path: Path):
    store.init(tmp_path / "t.db")
    c = store.connect(tmp_path / "t.db")
    yield c
    c.close()


@pytest.fixture()
def added(monkeypatch):
    calls: list[tuple[list, str]] = []

    def fake(conn, rows, found_via):
        calls.append((list(rows), found_via))
        return {"found": len(rows), "new": len(rows), "recruiters": 0, "agencies": 0, "duplicates": 0,
                "no_country": 0, "text": ""}

    monkeypatch.setattr(jobleads, "add_candidates", fake, raising=False)
    return calls


def _days_ago(n: int) -> str:
    return (now_ist() - timedelta(days=n)).isoformat(timespec="seconds")


def _jooble_page(n: int, old: bool = False) -> dict:
    return {"totalCount": 99, "jobs": [
        {"title": f"Shopify dev {i}", "company": f"Brand{i}", "location": "Mumbai", "link": f"https://j/{i}",
         "updated": _days_ago(60 if old and i == 0 else 1), "id": str(i), "type": "Full-time"} for i in range(n)]}


def _cj_page(n: int) -> dict:
    return {"type": "JOBS", "hits": 50, "pages": 3, "jobs": [
        {"title": f"Ecom {i}", "company": f"Co{i}", "locations": "Pune", "url": f"https://cj/{i}",
         "date": _days_ago(2)} for i in range(n)]}


def _http(payload_fn, log=None, status=200):
    def http(method, url, headers, body):
        if log is not None:
            log.append((method, url, headers, body))
        return status, json.dumps(payload_fn(len(log) if log is not None else 1))
    return http


S = {"jobs": {"jooble_key": KEY, "careerjet_key": KEY, "countries": ["IN"], "keywords": ["shopify"], "pages": 1}}


def test_jooble_mapping_and_request(conn, added):
    log: list = []
    res = search_jooble(conn, S, http=_http(lambda n: _jooble_page(3), log))
    method, url, _h, body = log[0]
    assert method == "POST" and url == f"https://jooble.org/api/{KEY}"
    sent = json.loads(body)
    assert sent["keywords"] == "shopify" and sent["location"] == "India" and sent["page"] == "1"
    rows, via = added[0]
    assert via == "jooble"
    assert rows[0] == {"company": "Brand0", "job_title": "Shopify dev 0", "location": "Mumbai", "country": "IN",
                       "job_url": "https://j/0", "posted": rows[0]["posted"], "source_id": "0", "category": "Full-time"}
    assert res["found"] == 3 and res["new"] == 3 and res["calls"] == 1 and calls_today(conn, "jooble") == 1


def test_old_jobs_dropped(conn, added):
    search_jooble(conn, S, http=_http(lambda n: _jooble_page(3, old=True)))
    assert [r["company"] for r in added[0][0]] == ["Brand1", "Brand2"]


def test_pagination_and_countries(conn, added):
    s = {"jobs": {**S["jobs"], "countries": ["IN", "US"], "pages": 2}}
    log: list = []
    search_jooble(conn, s, http=_http(lambda n: _jooble_page(20), log))
    assert len(log) == 4
    assert [json.loads(c[3])["page"] for c in log] == ["1", "2", "1", "2"]
    assert json.loads(log[2][3])["location"] == "United States"
    assert {r["country"] for rows, _ in added for r in rows} == {"IN", "US"}


def test_short_page_stops_paging(conn, added):
    log: list = []
    search_jooble(conn, {"jobs": {**S["jobs"], "pages": 3}}, http=_http(lambda n: _jooble_page(2), log))
    assert len(log) == 1


def test_careerjet_mapping_and_request(conn, added):
    log: list = []
    res = search_careerjet(conn, S, http=_http(lambda n: _cj_page(2), log))
    method, url, headers, _b = log[0]
    assert method == "GET" and url.startswith("https://search.api.careerjet.net/v4/query?")
    assert "locale_code=en_IN" in url and "user_ip=" in url and "user_agent=" in url
    assert headers["Authorization"].startswith("Basic ")
    rows, via = added[0]
    assert via == "careerjet" and rows[0]["company"] == "Co0" and rows[0]["location"] == "Pune"
    assert rows[0]["country"] == "IN" and rows[0]["job_url"] == "https://cj/0"
    assert res["calls"] == 1 and calls_today(conn, "careerjet") == 1


def test_daily_cap_stops_and_persists(conn, added):
    s = {"jobs": {**S["jobs"], "pages": 5, "jooble_daily_cap": 3}}
    log: list = []
    res = search_jooble(conn, s, http=_http(lambda n: _jooble_page(20), log))
    assert len(log) == 3 and res["calls"] == 3 and calls_today(conn, "jooble") == 3
    assert "Jooble daily limit reached (3 calls today) - try again tomorrow" in res["text"]
    log2: list = []
    res2 = search_jooble(conn, s, http=_http(lambda n: _jooble_page(20), log2))
    assert log2 == [] and res2["calls"] == 0 and calls_today(conn, "jooble") == 3


def test_missing_key(conn):
    with pytest.raises(ValueError, match="Add your Jooble key in Settings > Hiring brands"):
        search_jooble(conn, {"jobs": {}}, http=_http(lambda n: {}))
    with pytest.raises(ValueError, match="Careerjet"):
        search_careerjet(conn, {"jobs": {}}, http=_http(lambda n: {}))


@pytest.mark.parametrize("status", [401, 403])
def test_refused_key(conn, added, status):
    with pytest.raises(SourceRefused) as e:
        search_jooble(conn, S, http=_http(lambda n: {}, status=status))
    assert "refused the key" in str(e.value) and KEY not in str(e.value)
    with pytest.raises(SourceRefused) as e2:
        search_careerjet(conn, S, http=_http(lambda n: {}, status=status))
    assert KEY not in str(e2.value)
    assert all(KEY not in r["msg"] for r in conn.execute("SELECT msg FROM log"))


def test_429_stops(conn, added):
    log: list = []
    with pytest.raises(SourceRefused) as e:
        search_jooble(conn, {"jobs": {**S["jobs"], "pages": 3}}, http=_http(lambda n: {}, log, status=429))
    assert "limit" in str(e.value) and KEY not in str(e.value) and len(log) == 1


def test_network_error_skipped(conn, added):
    n = {"i": 0}

    def http(method, url, headers, body):
        n["i"] += 1
        return (0, "") if n["i"] <= 2 else (200, json.dumps(_jooble_page(1)))

    res = search_jooble(conn, {"jobs": {**S["jobs"], "keywords": ["a", "b"]}}, http=http, sleep=lambda s: None)
    assert res["errors"] == 1 and res["calls"] == 3 and res["found"] == 1 and KEY not in res["text"]


def test_retry_once_on_no_answer(conn, added):
    n = {"i": 0}
    slept: list = []

    def http(method, url, headers, body):
        n["i"] += 1
        return (0, "") if n["i"] == 1 else (200, json.dumps(_jooble_page(2)))

    res = search_jooble(conn, S, http=http, sleep=slept.append)
    assert n["i"] == 2 and res["calls"] == 2 and res["errors"] == 0 and res["found"] == 2
    assert sum(slept) == 3 and calls_today(conn, "jooble") == 2


def test_retry_fails_twice_counts_error(conn, added):
    n = {"i": 0}

    def http(method, url, headers, body):
        n["i"] += 1
        return 0, ""

    res = search_careerjet(conn, S, http=http, sleep=lambda s: None)
    assert n["i"] == 2 and res["errors"] == 1 and res["calls"] == 2


def test_retry_respects_cap_and_stop(conn, added):
    n = {"i": 0}

    def http(method, url, headers, body):
        n["i"] += 1
        return 0, ""

    s = {"jobs": {**S["jobs"], "jooble_daily_cap": 1}}
    search_jooble(conn, s, http=http, sleep=lambda s: None)
    assert n["i"] == 1
    n["i"] = 0
    conn.execute("DELETE FROM job_api_calls")
    search_jooble(conn, S, http=http, should_stop=lambda: n["i"] >= 1, sleep=lambda s: None)
    assert n["i"] == 1


def test_user_agent_and_old_affid_fallback(conn, added):
    log: list = []
    search_jooble(conn, S, http=_http(lambda n: _jooble_page(1), log))
    assert "ReachoutBot" in log[0][2]["User-Agent"]
    old = {"jobs": {**S["jobs"], "careerjet_key": "", "careerjet_affid": KEY}}
    log2: list = []
    search_careerjet(conn, old, http=_http(lambda n: _cj_page(1), log2))
    assert "ReachoutBot" in log2[0][2]["User-Agent"] and log2[0][2]["Authorization"].startswith("Basic ")


def test_should_stop(conn, added):
    log: list = []
    res = search_careerjet(conn, S, http=_http(lambda n: _cj_page(20), log), should_stop=lambda: True)
    assert log == [] and res["calls"] == 0 and "stopped early" in res["text"]
