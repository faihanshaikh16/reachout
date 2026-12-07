"""Recovery: write a new db.key (wrapped for the current Windows user) from the recovery key the user saved.

Run through ``recover_key.bat`` (``run.py --recover``). Needed when Windows can no longer unwrap db.key (the Windows
password was reset by an administrator, or the profile changed)."""

import os
import time
from pathlib import Path

from reachout import dbdriver, store, vault
from reachout.config import data_dir


def _opens(db: Path, key: bytes) -> bool:
    try:
        conn = store._open_keyed(db, key)
    except (store.DbKeyError, dbdriver.Error):
        return False
    conn.close()
    return True


def recover(folder: Path, text: str) -> str:
    """Check the typed recovery key against the database and re-wrap db.key. Returns a message; raises ValueError."""
    key = store.parse_recovery_key(text)
    db = folder / "reachout.db"
    if not db.exists():
        raise ValueError(f"No database found in {folder}.")
    if store.is_plain_file(db):
        raise ValueError("The database is not encrypted, so it needs no recovery key.")
    if not _opens(db, key):
        raise ValueError("That recovery key does not open the database. Check it letter by letter and try again.")
    target = folder / store.KEY_FILE
    if target.exists():
        old = folder / f"{store.KEY_FILE}.old-{time.strftime('%Y%m%d')}"
        n = 1
        while old.exists():
            n += 1
            old = folder / f"{store.KEY_FILE}.old-{time.strftime('%Y%m%d')}-{n}"
        os.replace(target, old)
    store._write_key_file(folder, key)
    store.forget_keys()
    return "Done. The key is saved again for this Windows user. Start Reachout as usual."


def main() -> int:
    if not vault.available():
        print("This tool needs Windows.")
        return 2
    folder = data_dir()
    print(f"Reachout data folder: {folder}")
    print("Type the recovery key you saved (13 groups of 4 letters and numbers), then press Enter.")
    try:
        text = input("Recovery key: ")
        print(recover(folder, text))
        return 0
    except ValueError as exc:
        print(f"Not done: {exc}")
        return 1
    except Exception as exc:  # never a bare traceback for the user
        print(f"Not done: {type(exc).__name__}: {exc}")
        return 1
