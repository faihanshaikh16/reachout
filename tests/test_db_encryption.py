"""SQLCipher: the whole leads database (and its backups) is encrypted with a key wrapped by Windows (DPAPI)."""

import shutil
import sqlite3
import threading
from pathlib import Path

import pytest

from reachout import dbdriver, recover, store, vault

MARKER = "Zebra Marker Dental Clinic"


def _real_plain_db(path: Path) -> None:
    """A plain database with the app's real schema and 5 leads (what an un-migrated install looks like)."""
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(store.SCHEMA)
    for i in range(5):
        conn.execute("INSERT INTO leads (source, name, stage, created_at, updated_at) VALUES ('t', ?, 'ready', 'x', 'x')",
                     (f"{MARKER} {i}",))
    conn.commit()
    conn.close()


def _plain_db(path: Path, *, wal: bool = False, rows: int = 5) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    if wal:
        conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("CREATE TABLE leads (id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
    conn.executemany("INSERT INTO leads (name) VALUES (?)", [(f"{MARKER} {i}",) for i in range(rows)])
    conn.execute("INSERT INTO notes (body) VALUES ('x')")
    conn.execute("PRAGMA user_version = 9")
    conn.commit()
    return conn


@pytest.fixture(autouse=True)
def _fresh_keys():
    store.forget_keys()
    store._warned_plain.clear()
    yield
    store.forget_keys()


def _plain_copy_with_wal(tmp_path: Path, name: str = "reachout.db") -> Path:
    """A plain WAL database whose -wal file still holds data (copied while a connection is open)."""
    src = tmp_path / "src"
    src.mkdir()
    conn = _plain_db(src / name, wal=True)
    conn.execute("INSERT INTO leads (name) VALUES ('late row')")
    conn.commit()
    out = tmp_path / "data"
    out.mkdir()
    for f in src.iterdir():
        shutil.copy(f, out / f.name)
    conn.close()
    return out / name


def test_new_database_is_encrypted(tmp_path):
    path = tmp_path / "reachout.db"
    store.init(path)
    with store.db() as conn:
        conn.execute("INSERT INTO log (at, level, msg) VALUES ('t', 'info', ?)", (MARKER,))
        conn.commit()
    assert not store.is_plain_file(path)
    raw = b"".join(p.read_bytes() for p in tmp_path.glob("reachout.db*"))
    assert MARKER.encode() not in raw and b"SQLite format 3" not in raw[:16]
    with pytest.raises(sqlite3.DatabaseError):
        sqlite3.connect(str(path)).execute("SELECT count(*) FROM sqlite_master")


def test_wrong_key_fails_with_a_clear_error(tmp_path):
    path = tmp_path / "reachout.db"
    store.init(path)
    with pytest.raises(store.DbKeyError):
        store._open_keyed(path, b"\x01" * 32)


def test_key_file_is_dpapi_wrapped_not_raw(tmp_path):
    path = tmp_path / "reachout.db"
    store.init(path)
    blob = (tmp_path / store.KEY_FILE).read_bytes()
    key = store.key_for(tmp_path)
    assert len(key) == 32 and key not in blob and key.hex().encode() not in blob
    assert vault.unprotect_bytes(blob) == key


def test_each_folder_gets_its_own_key(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    assert store.key_for(a) != store.key_for(b)
    assert store.key_for(a) == store.key_for(a)  # cached / stable


def test_migrates_plain_database_with_wal(tmp_path):
    path = _plain_copy_with_wal(tmp_path)
    assert (path.parent / "reachout.db-wal").exists() and store.is_plain_file(path)
    assert store.encrypt_if_plain(path) == "encrypted"
    assert not store.is_plain_file(path)
    assert not (path.parent / "reachout.db-wal").exists()
    store.DB_PATH = path
    with store.db() as conn:
        assert conn.execute("SELECT count(*) FROM leads").fetchone()[0] == 6
        assert conn.execute("SELECT count(*) FROM notes").fetchone()[0] == 1
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 9
    leftovers = sorted(p.name for p in path.parent.iterdir())
    assert leftovers == ["db.key", "reachout.db"]  # no plain copy, no tmp, no lock
    assert store.encrypt_if_plain(path) == "already"


def test_init_migrates_first_and_keeps_data(tmp_path):
    path = tmp_path / "reachout.db"
    _real_plain_db(path)
    store.init(path)
    assert not store.is_plain_file(path)
    with store.db() as conn:
        assert conn.execute("SELECT count(*) FROM leads").fetchone()[0] == 5
        assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'messages'").fetchone()  # schema added


def test_migration_failure_keeps_plain_and_app_still_opens_it(tmp_path, monkeypatch):
    path = tmp_path / "reachout.db"
    _real_plain_db(path)
    before = path.read_bytes()

    def boom(conn):
        raise RuntimeError("disk full")

    monkeypatch.setattr(store, "_row_counts", boom)
    result = store.encrypt_if_plain(path)
    assert result.startswith("failed") and "disk full" in result
    assert path.read_bytes() == before and store.is_plain_file(path)
    assert not list(tmp_path.glob("*.enc-tmp*")) and not (tmp_path / store.LOCK_FILE).exists()
    store.init(path)  # still runs on the plain file
    assert store.is_plain_file(path)
    with store.db() as conn:
        assert conn.execute("SELECT count(*) FROM leads").fetchone()[0] == 5
    monkeypatch.undo()
    assert store.encrypt_if_plain(path) == "encrypted"  # next start succeeds


def test_migration_fails_when_the_file_is_held_open_and_keeps_plain(tmp_path):
    path = tmp_path / "reachout.db"
    held = _plain_db(path, wal=True)  # an old Reachout still running: -wal / -shm are in use
    try:
        result = store.encrypt_if_plain(path)
        assert result.startswith("failed")
        assert store.is_plain_file(path)
        assert held.execute("SELECT count(*) FROM leads").fetchone()[0] == 5
    finally:
        held.close()
    assert store.encrypt_if_plain(path) == "encrypted"


def test_unwrappable_key_gives_a_recovery_message(tmp_path):
    path = tmp_path / "reachout.db"
    store.init(path)
    store.forget_keys()
    (tmp_path / store.KEY_FILE).write_bytes(b"garbage that DPAPI cannot open")
    with pytest.raises(store.DbKeyError) as err:
        store.connect(path)
    assert "recover_key.bat" in str(err.value)


def test_backups_conversion_is_idempotent(tmp_path):
    (tmp_path / "backups").mkdir()
    for i in range(3):
        _plain_db(tmp_path / "backups" / f"b{i}.db").close()
    (tmp_path / "backups" / "notes.txt").write_text("keep")
    assert store.encrypt_backups(tmp_path) == (3, 3)
    assert store.encrypt_backups(tmp_path) == (0, 0)
    assert store.encrypt_backups(tmp_path / "backups") == (0, 0)  # the backups folder itself is accepted too
    key = store.key_for(tmp_path)
    for i in range(3):
        conn = store._open_keyed(tmp_path / "backups" / f"b{i}.db", key)
        assert conn.execute("SELECT count(*) FROM leads").fetchone()[0] == 5
        conn.close()
    assert (tmp_path / "backups" / "notes.txt").read_text() == "keep"
    assert not list((tmp_path / "backups").glob("*.enc-tmp*"))


def test_backups_failure_is_skipped(tmp_path):
    (tmp_path / "backups").mkdir()
    _plain_db(tmp_path / "backups" / "good.db").close()
    bad = tmp_path / "backups" / "bad.db"
    bad.write_bytes(store.PLAIN_HEADER + b"not really a database" * 50)
    done, total = store.encrypt_backups(tmp_path)
    assert (done, total) == (1, 2)
    assert store.is_plain_file(bad)


def test_security_status(tmp_path):
    path = tmp_path / "reachout.db"
    (tmp_path / "backups").mkdir()
    _real_plain_db(path)
    _plain_db(tmp_path / "backups" / "x.db").close()
    assert store.security_status(tmp_path) == {"db_encrypted": False, "backups_total": 1, "backups_encrypted": 0,
                                               "key_file": False}
    store.init(path)
    store.encrypt_backups(tmp_path)
    assert store.security_status(tmp_path) == {"db_encrypted": True, "backups_total": 1, "backups_encrypted": 1,
                                               "key_file": True}


def test_backup_to_writes_an_encrypted_copy(tmp_path):
    path = tmp_path / "reachout.db"
    store.init(path)
    dest = tmp_path / "copy.db"
    store.backup_to(dest)
    assert not store.is_plain_file(dest)
    conn = store._open_keyed(dest, store.key_for(tmp_path))
    assert conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] > 5
    conn.close()


def test_recovery_key_format_and_round_trip(tmp_path):
    store.init(tmp_path / "reachout.db")
    text = store.recovery_key()
    groups = text.split("-")
    assert len(groups) == 13 and all(len(g) == 4 for g in groups)
    assert text == text.upper() and "=" not in text
    assert store.parse_recovery_key(text) == store.key_for(tmp_path)
    assert store.parse_recovery_key(text.lower().replace("-", " ")) == store.key_for(tmp_path)
    with pytest.raises(ValueError):
        store.parse_recovery_key("ABCD-EFGH")


def test_recover_flow_rewraps_key(tmp_path, monkeypatch, capsys):
    path = tmp_path / "reachout.db"
    store.init(path)
    with store.db() as conn, conn:
        conn.execute("INSERT INTO log (at, level, msg) VALUES ('t', 'info', 'hello')")
    text = store.recovery_key()
    key = store.key_for(tmp_path)
    (tmp_path / store.KEY_FILE).write_bytes(b"broken wrap")  # Windows profile changed
    store.forget_keys()
    with pytest.raises(store.DbKeyError):
        store.connect(path)

    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("builtins.input", lambda prompt="": "not-a-key")
    assert recover.main() == 1  # not a key: nothing changes
    assert (tmp_path / store.KEY_FILE).read_bytes() == b"broken wrap"
    monkeypatch.setattr("builtins.input", lambda prompt="": "-".join(["AAAA"] * 13))
    assert recover.main() == 1  # well formed but the wrong key
    assert (tmp_path / store.KEY_FILE).read_bytes() == b"broken wrap"

    monkeypatch.setattr("builtins.input", lambda prompt="": text)
    assert recover.main() == 0
    assert "Done" in capsys.readouterr().out
    assert vault.unprotect_bytes((tmp_path / store.KEY_FILE).read_bytes()) == key
    olds = list(tmp_path.glob("db.key.old-*"))
    assert len(olds) == 1 and olds[0].read_bytes() == b"broken wrap"
    with store.db() as conn:
        assert conn.execute("SELECT msg FROM log WHERE msg = 'hello'").fetchone()


def test_two_starts_at_once_migrate_once(tmp_path):
    path = tmp_path / "reachout.db"
    _plain_db(path, rows=200).close()
    results: list[str] = []
    threads = [threading.Thread(target=lambda: results.append(store.encrypt_if_plain(path))) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("encrypted") == 1, results
    assert all(r in ("encrypted", "already") for r in results), results
    assert not store.is_plain_file(path)


def test_driver_exception_names_are_exported():
    assert dbdriver.IntegrityError and dbdriver.OperationalError and dbdriver.Error and dbdriver.Row
