"""Source scorecard: zeros for empty sources, counts by the candidate's own source, read-only."""

from pathlib import Path

import pytest

from reachout import jobleads, jobstats, store


@pytest.fixture
def conn(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    path = tmp_path / "reachout.db"
    store.init(path)
    c = store.connect(path)
    jobleads.ensure_schema(c)
    yield c
    c.close()


def test_empty_db_gives_seven_zero_rows(conn):
    rows = jobstats.scorecard(conn)
    assert [r["key"] for r in rows] == list(jobleads.SOURCE_KEYS)
    assert all(r[k] == 0 for r in rows for k in ("found", "email_found", "imported", "sent", "replied"))


def test_counts_use_own_source_and_do_not_write(conn):
    ts = "2026-12-01T00:00:00"
    for company, via, plat, email in (("A Co", "jooble", "", "a@a.example"), ("B Co", "alerts", "naukri", ""),
                                      ("C Co", "alerts", "other", "")):
        conn.execute("INSERT INTO job_candidates (company, company_key, country, found_via, found_platform, email, status, "
                     "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     (company, jobleads.company_key(company, "IN"), "IN", via, plat, email, "ready", ts, ts))
    conn.commit()
    before = conn.total_changes
    by = {r["key"]: r for r in jobstats.scorecard(conn)}
    assert conn.total_changes == before
    assert by["jooble"]["found"] == 1 and by["jooble"]["email_found"] == 1
    assert by["naukri"]["found"] == 1 and by["alert_other"]["found"] == 1 and by["adzuna"]["found"] == 0
    assert all(r["imported"] == r["sent"] == r["replied"] == 0 for r in by.values())
