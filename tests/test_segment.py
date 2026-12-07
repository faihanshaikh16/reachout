"""Segment (local / ecom): the helper names, the SQL, and the lessons / learning_reviews migration."""

import sqlite3
from pathlib import Path

import pytest

from reachout import importers, store
from reachout.segment import ECOM_SOURCES, SEGMENT_SQL, segment_clause, segment_of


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


def test_segment_of():
    for src in ECOM_SOURCES:
        assert segment_of(src) == "ecom"
    for src in ("maps", "scraper", "test", "", None, "Maps"):
        assert segment_of(src) == "local"


def test_segment_sql_and_clause_agree_with_segment_of():
    mem = sqlite3.connect(":memory:")
    mem.execute("CREATE TABLE leads (id INTEGER PRIMARY KEY, source TEXT)")
    sources = [*ECOM_SOURCES, "maps", "scraper", "", None]
    for i, src in enumerate(sources):
        mem.execute("INSERT INTO leads (id, source) VALUES (?, ?)", (i, src))
    got = dict(mem.execute(f"SELECT l.source, {SEGMENT_SQL} FROM leads l").fetchall())
    for src in sources:
        assert got[src] == segment_of(src)
    for seg in ("local", "ecom"):
        sql, params = segment_clause(seg)
        ids = {r[0] for r in mem.execute(f"SELECT l.id FROM leads l WHERE {sql}", params)}
        assert ids == {i for i, s in enumerate(sources) if segment_of(s) == seg}
    sql, params = segment_clause("all")
    assert len(mem.execute(f"SELECT 1 FROM leads l WHERE {sql}", params).fetchall()) == len(sources)


def _lead(conn, source: str, **kw) -> dict:
    lead = {"source": source, "name": "Brand", "email": "a@brand.example", "phone_e164": "", "website": "",
            "findings": None, "stage": "ready", "pitch": "", "country": "IN", **kw}
    return store.get_lead(conn, importers._insert(conn, lead))


def test_amazon_lead_never_needs_scan_and_never_website_pitch(conn):
    lead = _lead(conn, "amazon", website="https://brand.example", pitch="amazon_audit")
    assert importers.pitch_for(lead) == "amazon_audit"
    assert importers.stage_for(lead) == ("ready", "")
    assert importers.stage_for({**lead, "email": "", "phone_e164": "+919876543210"}) == ("ready", "")
    stage, reason = importers.stage_for({**lead, "email": "", "phone_e164": ""})
    assert stage == "skipped" and reason
    for src in ("flipkart", "meesho"):
        assert importers.pitch_for({"source": src, "website": ""}) == "amazon_audit"
    # a local lead with a site and no scan still needs one
    assert importers.stage_for({"source": "maps", "email": "a@b.example", "website": "https://b.example",
                                "findings": None})[0] == "needs_scan"


def test_lessons_migration_twice_no_change(db_path):
    def shape() -> tuple:
        c = store.connect(db_path)
        try:
            cols = tuple((t, tuple(r[1] for r in c.execute(f"PRAGMA table_info({t})")))
                         for t in ("lessons", "learning_reviews"))
            rows = c.execute("SELECT COUNT(*) FROM lessons").fetchone()[0]
            return cols, rows
        finally:
            c.close()

    first = shape()
    assert "segment" in dict(first[0])["lessons"] and "segment" in dict(first[0])["learning_reviews"]
    store.init(db_path)
    store.init(db_path)
    assert shape() == first


def test_old_lessons_table_gets_segment_local(tmp_path, monkeypatch):
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    path = tmp_path / "r.db"
    store.init(path)
    c = store.connect(path)
    c.executescript("DROP TABLE lessons; DROP TABLE learning_reviews;"
                    "CREATE TABLE lessons (id INTEGER PRIMARY KEY, market TEXT NOT NULL, text TEXT NOT NULL, "
                    "why TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT 'ai', "
                    "status TEXT NOT NULL DEFAULT 'on', review_id INTEGER, created_at TEXT NOT NULL);"
                    "CREATE TABLE learning_reviews (id INTEGER PRIMARY KEY, at TEXT NOT NULL, market TEXT NOT NULL, "
                    "lessons_n INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '');"
                    "INSERT INTO lessons (market, text, created_at) VALUES ('india', 'old', 'x');")
    c.commit()
    c.close()
    store.init(path)
    c = store.connect(path)
    assert c.execute("SELECT segment FROM lessons").fetchone()[0] == "local"
    assert "segment" in {r[1] for r in c.execute("PRAGMA table_info(learning_reviews)")}
    c.close()
