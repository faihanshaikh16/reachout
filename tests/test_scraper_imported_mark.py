"""The "already imported" mark of the Scraper-results picker follows the file name, not the (overwritten) batch."""

import csv
import sqlite3
import time
from pathlib import Path

from reachout import importers, scraper_exports, store

JOB = "11111111-2222-3333-4444-555555555555"
JOB2 = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
HEADER = ["name", "category", "address", "city", "postal_code", "country", "phone", "website", "rating",
          "reviews_count", "emails", "maps_url", "place_id", "cid", "business_status", "latitude", "longitude",
          "keyword"]
OLD = 1_000_000_000  # an old modification time


def _leads(path: Path, name="Sunrise Play School", phone="+91 98765 43210") -> Path:
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(HEADER)
        w.writerow([name, "Preschool", "1 Main Rd", "Pune", "411001", "IN", phone, "", "4.5", "10", "", "",
                    "pid1", "cid1", "Open", "", "", "preschool"])
    return path


def _db(tmp_path: Path) -> sqlite3.Connection:
    store.init(tmp_path / "r.db")
    return store.connect()


def _names(folder: Path, **kw):
    return {e["job_id"]: e for e in scraper_exports.list_exports(folder, None, set(), time.time() + 1000, **kw)}


def test_import_records_file_and_survives_new_batch(tmp_path: Path):
    folder = tmp_path / "data"
    folder.mkdir()
    f1 = _leads(folder / f"{JOB}-leads.csv")
    f2 = _leads(folder / f"{JOB2}-leads.csv", name="Other School", phone="+91 91234 56789")
    conn = _db(tmp_path)
    importers.import_mapsscraper(conn, f1, "first batch")
    assert store.imported_file_names(conn) == {f1.name.casefold()}
    got = _names(folder, imported_names=store.imported_file_names(conn), since=None)
    assert got[JOB]["imported"] is True and got[JOB2]["imported"] is False
    # the same place comes again in file 2 under a new batch: lead batch is overwritten, file 1 stays marked
    _leads(f2)  # same lead as file 1
    importers.import_mapsscraper(conn, f2, "second batch")
    batches = {r[0] for r in conn.execute("SELECT DISTINCT import_batch FROM leads")}
    assert "first batch" not in batches
    got = _names(folder, imported_names=store.imported_file_names(conn), since=None)
    assert got[JOB]["imported"] is True and got[JOB2]["imported"] is True
    conn.close()


def test_none_keeps_old_behaviour(tmp_path: Path):
    folder = tmp_path / "d"
    folder.mkdir()
    _leads(folder / f"{JOB}-leads.csv")
    now = time.time() + 1000
    assert scraper_exports.list_exports(folder, None, {JOB + "-leads"}, now)[0]["imported"] is True
    assert scraper_exports.list_exports(folder, None, set(), now)[0]["imported"] is False
    # with names given but no `since`, the old batch rule is off
    assert scraper_exports.list_exports(folder, None, {JOB + "-leads"}, now, imported_names=set())[0]["imported"] is False


def test_since_rule(tmp_path: Path):
    import os
    folder = tmp_path / "d"
    folder.mkdir()
    old = _leads(folder / f"{JOB}-leads.csv")
    new = _leads(folder / f"{JOB2}-leads.csv")
    os.utime(old, (OLD, OLD))
    batches = {JOB + "-leads", JOB2 + "-leads"}
    got = {e["job_id"]: e for e in scraper_exports.list_exports(
        folder, None, batches, time.time() + 1000, imported_names=set(), since=time.time() - 100)}
    assert got[JOB]["imported"] is True      # older than `since` and batch name matches
    assert got[JOB2]["imported"] is False    # newer than `since`: only a recorded name counts
    got = {e["job_id"]: e for e in scraper_exports.list_exports(
        folder, None, batches, time.time() + 1000, imported_names={new.name.casefold()}, since=time.time() - 100)}
    assert got[JOB2]["imported"] is True


def test_backfill_from_log_and_idempotent_init(tmp_path: Path):
    path = tmp_path / "old.db"
    store.init(path)
    conn = store.connect(path)
    with conn:
        conn.execute("DROP TABLE imported_files")
        conn.execute("DROP TABLE store_meta")
        store.log(conn, "info", "imported MapsScraper export AAAA-leads.csv (Pune preschool): {'rows': 3}")
        store.log(conn, "info", "imported MapsScraper export My File.xlsx (x y): {'rows': 1}")
        store.log(conn, "info", "something else entirely")
    conn.close()
    store.init(path)
    conn = store.connect(path)
    assert store.imported_file_names(conn) == {"aaaa-leads.csv", "my file.xlsx"}
    since = store.imported_files_since(conn)
    assert since
    # a file imported by hand later is added, and a second init changes nothing
    store.record_imported_file(conn, "New.csv", "p", "b")
    conn.commit()
    before = (conn.execute("SELECT * FROM imported_files ORDER BY name").fetchall(),
              conn.execute("SELECT * FROM store_meta").fetchall())
    conn.close()
    store.init(path)
    conn = store.connect(path)
    after = (conn.execute("SELECT * FROM imported_files ORDER BY name").fetchall(),
             conn.execute("SELECT * FROM store_meta").fetchall())
    assert [tuple(r) for r in before[0]] == [tuple(r) for r in after[0]]
    assert [tuple(r) for r in before[1]] == [tuple(r) for r in after[1]]
    assert "new.csv" in store.imported_file_names(conn)
    conn.close()
