"""WhatsApp numbers: saving, limits, daily room, which number sends, and the one-time move (no network)."""

import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from reachout import config, store, wa_accounts
from reachout.wa_accounts import WaAccountError

NOW = config.now_ist()


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    path = tmp_path / "reachout.db"
    store.init(path)
    return path


@pytest.fixture
def conn(db_path: Path):
    connection = store.connect(db_path)
    yield connection
    connection.close()


def _lead(conn, n: int = 1) -> int:
    now = config.iso()
    cur = conn.execute("INSERT INTO leads (source, name, stage, created_at, updated_at) VALUES ('t', ?, 'approved', ?, ?)",
                       (f"Biz {n}", now, now))
    conn.commit()
    return int(cur.lastrowid or 0)


def _msg(conn, lead_id: int, kind: str = "first", status: str = "sent", acc: int | None = None,
         channel: str = "whatsapp", sending_at: str | None = None) -> int:
    now = config.iso()
    cur = conn.execute(
        "INSERT INTO messages (lead_id, kind, channel, body, source, status, wa_account_id, created_at, sending_at) "
        "VALUES (?, ?, ?, 'Hi', 'test', ?, ?, ?, ?)",
        (lead_id, kind, channel, status, acc, now, sending_at or (now if status != "approved" else None)))
    conn.commit()
    return int(cur.lastrowid or 0)


class _Settings:
    def __init__(self, caps: Any) -> None:
        self.caps = caps

    def load(self) -> dict[str, Any]:
        return {"caps": {"whatsapp": self.caps}}


def test_add_names_profile_and_label(conn) -> None:
    acc_id = wa_accounts.add(conn)
    acc = wa_accounts.get(conn, acc_id)
    assert acc and acc["profile"] == f"wa-profile-{acc_id}" and acc["label"] == f"WhatsApp {acc_id}"
    assert acc["daily_max"] == 30 and acc["enabled"] == 1
    assert acc["paused_reason"] == wa_accounts.SCAN_PAUSE  # not linked yet, so the sender leaves it alone
    other = wa_accounts.add(conn, "Sales phone", 12)
    assert wa_accounts.get(conn, other)["label"] == "Sales phone"
    assert [a["id"] for a in wa_accounts.list_all(conn)] == [acc_id, other]
    assert wa_accounts.profile_dir(acc) == config.data_dir() / acc["profile"]


def test_max_accounts_refused(conn) -> None:
    for _ in range(wa_accounts.MAX_ACCOUNTS):
        wa_accounts.add(conn)
    with pytest.raises(WaAccountError):
        wa_accounts.add(conn)


def test_update_rules(conn) -> None:
    acc_id = wa_accounts.add(conn)
    wa_accounts.update(conn, acc_id, label=" Shop ", daily_max=0)
    acc = wa_accounts.get(conn, acc_id)
    assert acc and acc["label"] == "Shop" and acc["daily_max"] == 0
    for bad in ("abc", -1, "1.5"):
        with pytest.raises(WaAccountError):
            wa_accounts.update(conn, acc_id, daily_max=bad)
    with pytest.raises(WaAccountError):
        wa_accounts.update(conn, acc_id, label="  ")
    with pytest.raises(WaAccountError):
        wa_accounts.update(conn, 999, label="x")


def test_set_state_and_enabled_only(conn) -> None:
    a, b = wa_accounts.add(conn), wa_accounts.add(conn)
    wa_accounts.set_state(conn, a, enabled=False)
    wa_accounts.set_state(conn, b, paused_reason="logged out")
    assert [x["id"] for x in wa_accounts.list_all(conn, enabled_only=True)] == [b]
    assert wa_accounts.get(conn, b)["paused_reason"] == "logged out"
    wa_accounts.set_state(conn, b, paused_reason="")
    assert wa_accounts.get(conn, b)["paused_reason"] == ""


def test_delete_rules_and_ids_never_reused(conn) -> None:
    a, b = wa_accounts.add(conn), wa_accounts.add(conn)
    wa_accounts.delete(conn, b)
    assert wa_accounts.get(conn, b) is None
    c = wa_accounts.add(conn)
    assert c > b
    _msg(conn, _lead(conn), acc=a)
    with pytest.raises(WaAccountError):
        wa_accounts.delete(conn, a)
    conn.execute("INSERT INTO wa_accounts (label, profile, created_at) VALUES ('Orig', 'wa-profile', ?)",
                 (config.iso(),))
    conn.commit()
    orig = wa_accounts.list_all(conn)[-1]["id"]
    with pytest.raises(WaAccountError):
        wa_accounts.delete(conn, orig)
    with pytest.raises(WaAccountError):
        wa_accounts.delete(conn, 999)


def test_sent_today_room_and_total_cap(conn) -> None:
    a, b = wa_accounts.add(conn, daily_max=3), wa_accounts.add(conn, daily_max=5)
    for acc_id in (a, b):  # linked numbers
        wa_accounts.set_state(conn, acc_id, paused_reason="")
    midnight = NOW.replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday = config.iso(midnight - timedelta(seconds=1))
    _msg(conn, _lead(conn, 1), acc=a)
    _msg(conn, _lead(conn, 2), acc=a, status="check_manually")
    _msg(conn, _lead(conn, 3), acc=a, sending_at=yesterday)
    _msg(conn, _lead(conn, 4), acc=a, status="approved")
    _msg(conn, _lead(conn, 5), acc=a, channel="email")
    assert wa_accounts.sent_today(conn, a, NOW) == 2
    assert wa_accounts.room_today(conn, wa_accounts.get(conn, a), NOW) == 1
    assert wa_accounts.room_today(conn, wa_accounts.get(conn, b), NOW) == 5
    _msg(conn, _lead(conn, 6), acc=a)
    assert wa_accounts.room_today(conn, wa_accounts.get(conn, a), NOW) == 0  # full
    wa_accounts.set_state(conn, b, paused_reason="x")
    assert wa_accounts.room_today(conn, wa_accounts.get(conn, b), NOW) == 0  # paused
    wa_accounts.set_state(conn, b, paused_reason="", enabled=False)
    assert wa_accounts.room_today(conn, wa_accounts.get(conn, b), NOW) == 0  # off
    assert wa_accounts.total_cap(conn) == 3
    wa_accounts.set_state(conn, b, enabled=True)
    assert wa_accounts.total_cap(conn) == 8


def test_first_accounts_and_may_send(conn) -> None:
    a, b = wa_accounts.add(conn), wa_accounts.add(conn)
    l1, l2, l3, l4 = (_lead(conn, n) for n in range(1, 5))
    _msg(conn, l1, acc=a)
    _msg(conn, l2, acc=b, status="check_manually")
    _msg(conn, l3, acc=a, status="approved")  # not sent: does not count
    _msg(conn, l4, acc=None)  # no number recorded
    assert wa_accounts.first_accounts(conn, [l1, l2, l3, l4]) == {l1: a, l2: b}
    assert wa_accounts.first_accounts(conn, []) == {}
    first = {l1: a}
    assert wa_accounts.may_send(a, {"kind": "first", "lead_id": 9, "wa_account_id": a}, first)
    assert not wa_accounts.may_send(b, {"kind": "first", "lead_id": 9, "wa_account_id": a}, first)
    assert wa_accounts.may_send(a, {"kind": "follow_up", "lead_id": l1, "wa_account_id": None}, first)
    assert not wa_accounts.may_send(b, {"kind": "follow_up", "lead_id": l1, "wa_account_id": None}, first)
    assert wa_accounts.may_send(b, {"kind": "follow_up", "lead_id": l2, "wa_account_id": None}, first)
    assert wa_accounts.may_send(b, {"kind": "first", "lead_id": l1}, first)


def test_migrate(db_path: Path, conn) -> None:
    l1, l2, l3, l4 = (_lead(conn, n) for n in range(1, 5))
    m_sent = _msg(conn, l1)
    m_check = _msg(conn, l2, status="check_manually")
    m_appr = _msg(conn, l3, status="approved")
    m_mail = _msg(conn, l4, channel="email")
    acc_id = wa_accounts.migrate(_Settings(42))
    assert acc_id
    acc = wa_accounts.get(conn, acc_id)
    assert acc and acc["label"] == "WhatsApp 1" and acc["profile"] == "wa-profile" and acc["daily_max"] == 42
    assert acc["paused_reason"] == ""  # already linked
    got = {r["id"]: r["wa_account_id"] for r in conn.execute("SELECT id, wa_account_id FROM messages")}
    assert got == {m_sent: acc_id, m_check: acc_id, m_appr: None, m_mail: None}
    assert conn.execute("SELECT COUNT(*) FROM log WHERE msg LIKE '%WhatsApp 1%'").fetchone()[0] == 1
    assert wa_accounts.migrate(_Settings(42)) is None
    assert len(wa_accounts.list_all(conn)) == 1


def test_migrate_bad_caps_falls_back(db_path: Path, conn) -> None:
    wa_accounts.migrate(_Settings("lots"))
    assert wa_accounts.list_all(conn)[0]["daily_max"] == 30


def test_init_adds_column_to_old_database(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    store.init(path)
    raw = store.connect(path)
    raw.execute("DROP INDEX messages_wa_account")
    raw.execute("ALTER TABLE messages DROP COLUMN wa_account_id")
    raw.execute("DROP TABLE wa_accounts")
    raw.commit()
    raw.close()
    store.init(path)
    raw = store.connect(path)
    assert "wa_account_id" in {r[1] for r in raw.execute("PRAGMA table_info(messages)")}
    assert raw.execute("SELECT COUNT(*) FROM wa_accounts").fetchone()[0] == 0
    raw.close()
