"""Lead country (import, phone region, backfill), market helpers, new tables / columns and config defaults."""

import csv
import io
import json
import sqlite3
from pathlib import Path

import pytest

from reachout import contacts, importers, learning, market, store
from reachout.config import DEFAULTS

HEADER = ("name,category,address,city,postal_code,country,phone,website,rating,reviews_count,emails,maps_url,"
          "place_id,cid,business_status,latitude,longitude,keyword").split(",")


@pytest.fixture
def conn(tmp_path: Path, monkeypatch):
    (tmp_path / "data").mkdir()
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path / "data"))
    store.init(tmp_path / "reachout.db")
    connection = store.connect(tmp_path / "reachout.db")
    yield connection
    connection.close()


def _import(conn, tmp_path: Path, name: str, phone: str, country: str, place_id: str = "P1") -> dict:
    d = dict.fromkeys(HEADER, "")
    d.update(name=name, phone=phone, country=country, place_id=place_id, category="Preschool", city="X")
    buf = io.StringIO(newline="")
    w = csv.writer(buf)
    w.writerow(HEADER)
    w.writerow([d[h] for h in HEADER])
    path = tmp_path / f"{place_id}-leads.csv"
    path.write_text(buf.getvalue(), encoding="utf-8-sig", newline="")
    importers.import_path(conn, str(path))
    row = conn.execute("SELECT * FROM leads WHERE place_id = ?", (place_id,)).fetchone()
    return store.lead_dict(row)


def test_export_country_code_and_name(conn, tmp_path):
    a = _import(conn, tmp_path, "Vegas Kids", "(702) 564-1234", "US", "PA")
    b = _import(conn, tmp_path, "Reno Kids", "(702) 564-1235", "United States", "PB")
    assert (a["country"], a["phone_e164"]) == ("US", "+17025641234")
    assert b["country"] == "US" and b["phone_e164"] == "+17025641235"


def test_unknown_country_text_falls_back_to_phone(conn, tmp_path):
    lead = _import(conn, tmp_path, "Mystery Kids", "+1 702 564 1234", "Narnia", "PC")
    assert lead["country"] == "US"


def test_indian_row_unchanged(conn, tmp_path):
    lead = _import(conn, tmp_path, "Sunrise Kids", "098000 26600", "IN", "PD")
    assert (lead["phone_e164"], lead["country"]) == ("+919800026600", "IN")
    blank = _import(conn, tmp_path, "Blank Kids", "98000 26601", "", "PE")
    assert (blank["phone_e164"], blank["country"]) == ("+919800026601", "IN")


def test_country_code_cases():
    cc = contacts.country_code
    assert cc("us") == "US" and cc(" ca ") == "CA"
    assert cc("United States") == "US" and cc("united states of america") == "US" and cc("USA") == "US"
    assert cc("Canada") == "CA" and cc("UK") == "GB" and cc("Great Britain") == "GB"
    assert cc("United Arab Emirates") == "AE" and cc("New Zealand") == "NZ" and cc("Saudi Arabia") == "SA"
    assert cc("") == "" and cc(None) == "" and cc("Narnia") == "" and cc("123") == ""


def test_country_from_phone_cases():
    assert contacts.country_from_phone("+919800026600") == "IN"
    assert contacts.country_from_phone("+17025641234") == "US"
    assert contacts.country_from_phone("+442071838750") == "GB"
    assert contacts.country_from_phone("") == "" and contacts.country_from_phone("junk") == ""
    assert contacts.country_from_phone("+1") == ""


def test_phone_info_region_default_and_override():
    assert contacts.phone_info("098000 26600") == ("+919800026600", contacts.phone_info("098000 26600")[1])
    assert contacts.phone_info("(702) 564-1234", "US")[0] == "+17025641234"
    assert contacts.phone_info("(702) 564-1234")[0] == "+917025641234"  # default region IN, as before


def _insert_lead(conn, name, phone="", extra=None, country=None, stage="ready"):
    cols = {"source": "t", "name": name, "phone_e164": phone, "stage": stage, "created_at": "2026-01-01T00:00:00+05:30",
            "updated_at": "2026-01-01T00:00:00+05:30", "extra": json.dumps(extra) if extra else None}
    if country is not None:
        cols["country"] = country
    with conn:
        conn.execute(f"INSERT INTO leads ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})", tuple(cols.values()))


def _dump(conn):
    return ([tuple(r) for r in conn.execute("SELECT * FROM leads ORDER BY id")],
            [tuple(r) for r in conn.execute("SELECT * FROM messages ORDER BY id")])


def test_backfill_fills_only_blank_rows_and_is_idempotent(conn, tmp_path):
    _insert_lead(conn, "From code", "+919800026600", {"country_code": "GB"}, stage="drafted")
    _insert_lead(conn, "From name", "", {"country": "Canada"})
    _insert_lead(conn, "From phone", "+17025641234")
    _insert_lead(conn, "Nothing", "")
    _insert_lead(conn, "Already set", "+17025641234", country="AU")
    with conn:
        conn.execute("UPDATE leads SET country = '' WHERE name != 'Already set'")
    before = _dump(conn)
    store.init(tmp_path / "reachout.db")
    conn2 = store.connect(tmp_path / "reachout.db")
    try:
        got = {r["name"]: (r["country"], r["stage"], r["updated_at"]) for r in conn2.execute("SELECT * FROM leads")}
        after = _dump(conn2)
    finally:
        conn2.close()
    assert got["From code"][0] == "GB" and got["From name"][0] == "CA" and got["From phone"][0] == "US"
    assert got["Nothing"][0] == "" and got["Already set"][0] == "AU"
    for b, a in zip(before[0], after[0]):  # only the country column (index of 'country') differs
        diff = [i for i, (x, y) in enumerate(zip(b, a)) if x != y]
        assert all(conn.execute("PRAGMA table_info(leads)").fetchall()[i][1] == "country" for i in diff)
    store.init(tmp_path / "reachout.db")
    conn3 = store.connect(tmp_path / "reachout.db")
    try:
        assert _dump(conn3) == after
    finally:
        conn3.close()


def test_reimport_fills_empty_country(conn, tmp_path):
    first = _import(conn, tmp_path, "Vegas Kids", "(702) 564-1234", "US", "PF")
    with conn:
        conn.execute("UPDATE leads SET country = '' WHERE id = ?", (first["id"],))
    again = _import(conn, tmp_path, "Vegas Kids", "(702) 564-1234", "US", "PF")
    assert again["id"] == first["id"] and again["country"] == "US"
    assert conn.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 1


def _cols(conn, table):
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


NEW_MSG = {"ai_body", "ai_subject", "core_final", "reject_reason", "learn_note"}


def test_new_columns_and_tables_fresh_db(conn):
    assert "country" in _cols(conn, "leads") and NEW_MSG <= _cols(conn, "messages")
    assert {"lessons", "learning_reviews"} <= _tables(conn)
    assert {"id", "market", "text", "why", "source", "status", "review_id", "created_at", "segment"} == _cols(conn, "lessons")
    assert {"id", "at", "market", "lessons_n", "note", "segment"} == _cols(conn, "learning_reviews")


def test_new_columns_added_to_old_db(tmp_path):
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    # pre-change shape: leads / messages without the new columns, no lessons tables
    raw.executescript(store.SCHEMA.split("CREATE TABLE IF NOT EXISTS lessons")[0])
    raw.execute("INSERT INTO leads (source, name, phone_e164, stage, created_at, updated_at) "
                "VALUES ('t', 'Old', '+17025641234', 'ready', 'x', 'x')")
    raw.commit()
    raw.close()
    store.init(path)
    store.init(path)
    c = store.connect(path)
    try:
        assert "country" in _cols(c, "leads") and NEW_MSG <= _cols(c, "messages")
        assert {"lessons", "learning_reviews"} <= _tables(c)
        row = c.execute("SELECT country, stage, updated_at FROM leads").fetchone()
        assert tuple(row) == ("US", "ready", "x")
    finally:
        c.close()


def test_market_helpers(conn):
    assert market.market({"country": ""}) == "india" and market.market({"country": "IN"}) == "india"
    assert market.market({"country": "US"}) == "intl" and market.market({}) == "india"
    sender = {"city": "Pune", "place_abroad": "Remote"}
    assert market.place_for({"country": "IN"}, sender) == "Pune"
    assert market.place_for({"country": "US"}, sender) == "Remote"
    assert market.place_for({"country": "US"}, {"city": "Pune"}) == ""
    _insert_lead(conn, "A", country="")
    _insert_lead(conn, "B", country="IN")
    _insert_lead(conn, "C", country="US")
    names = lambda m: sorted(r[0] for r in conn.execute(f"SELECT l.name FROM leads l WHERE {market.MARKET_SQL[m]}"))  # noqa: E731
    assert names("india") == ["A", "B"] and names("intl") == ["C"]
    row = conn.execute("SELECT * FROM leads WHERE name = 'C'").fetchone()
    assert market.market(row) == "intl"
    assert store.get_lead(conn, row["id"])["country"] == "US"


def test_config_defaults():
    assert DEFAULTS["sender"]["place_abroad"] == ""
    assert DEFAULTS["learning"] == {"on": True, "every_days": 7}


def test_lessons_helpers(conn):
    lid = learning.add_lesson(conn, "intl", "  Keep it short  ")
    row = conn.execute("SELECT * FROM lessons WHERE id = ?", (lid,)).fetchone()
    assert (row["market"], row["text"], row["source"], row["status"]) == ("intl", "Keep it short", "user", "on")
    assert learning.set_lesson_status(conn, lid, "off") and learning.set_lesson_status(conn, lid, "deleted")
    assert not learning.set_lesson_status(conn, 999, "on") and not learning.set_lesson_status(conn, lid, "bogus")
    assert learning.summary(conn)["markets"]["intl"]["lessons"] == []


def test_full_export_with_spelled_out_country_reads_us_phone_as_us(tmp_path):
    path = tmp_path / "full.csv"
    addr = json.dumps({"city": "Henderson", "country": "United States"})
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["title", "link", "complete_address", "phone"])
        w.writerow(["Acme Dental", "https://maps.example/x", addr, "(702) 555-0123"])
    rows, _ = importers.read_mapsscraper(path)
    assert rows[0]["country"] == "United States"  # value kept as is
    assert rows[0]["phone"].startswith("+1702")
