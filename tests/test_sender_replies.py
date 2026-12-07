"""Reply checks in the sender (fake windows, scan_number replaced: no browser, no AI, nothing is sent)."""

from datetime import timedelta
from pathlib import Path

import pytest

from reachout import config, sender, store, wa_accounts


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    path = tmp_path / "reachout.db"
    store.init(path)
    monkeypatch.setattr(store, "DB_PATH", path)
    return path


@pytest.fixture
def conn(db_path: Path):
    connection = store.connect(db_path)
    yield connection
    connection.close()


class Win:
    def __init__(self, is_open: bool = True) -> None:
        self.is_open = is_open
        self.closed = False

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def snd(tmp_path: Path, db_path: Path, monkeypatch):
    s = sender.Sender(config.Settings(tmp_path / "settings.json"))
    s.settings.update({"test_mode": False, "sending_enabled": True, "channels": {"whatsapp": False, "email": False}})
    s.scans = []  # type: ignore[attr-defined]
    s.script = {}  # type: ignore[attr-defined]
    s.opened = []  # type: ignore[attr-defined]
    s.restores = []  # type: ignore[attr-defined]

    def fake_scan(window, acc, settings, **kw):
        s.scans.append(acc["id"])
        s.restores.append(kw.get("restore"))
        out = s.script.get(acc["id"], {"screen": "ready", "text": f"{acc['label']}: 3 chats read"})
        if isinstance(out, Exception):
            raise out
        return out

    def fake_wa(acc):
        s.opened.append(acc["id"])
        win = s._was.get(acc["id"]) or Win(False)
        win.is_open = True
        s._was[acc["id"]] = win
        return win

    monkeypatch.setattr(sender.replies, "scan_number", fake_scan)
    monkeypatch.setattr(sender.Sender, "wa", lambda self, acc: fake_wa(acc))
    return s


def _acc(conn, linked: bool = True) -> int:
    acc_id = wa_accounts.add(conn)
    if linked:
        wa_accounts.set_state(conn, acc_id, paused_reason="")
    return acc_id


def _open_ready(snd, acc_id: int, wa: str = "ready", is_open: bool = True) -> None:
    snd._was[acc_id] = Win(is_open)
    snd._set_wa(acc_id, wa)


def _in_window(monkeypatch) -> None:
    monkeypatch.setattr(sender, "window_bounds", lambda cfg, n: (n - timedelta(hours=1), n + timedelta(hours=1)))


# ------------------------------------------------------------------------------------------------ automatic check
def test_auto_check_runs_only_inside_the_send_window(conn, snd, monkeypatch):
    a = _acc(conn)
    _open_ready(snd, a)
    monkeypatch.setattr(sender, "window_bounds", lambda cfg, n: (n + timedelta(hours=1), n + timedelta(hours=2)))
    snd._tick()
    assert snd.scans == []
    _in_window(monkeypatch)
    snd._tick()
    assert snd.scans == [a]
    label = wa_accounts.get(conn, a)["label"]
    assert snd.state["replies"]["last_at"] and snd.state["replies"]["summary"] == [f"{label}: 3 chats read"]
    assert snd.state["replies"]["running"] is False


def test_auto_check_needs_the_setting_and_respects_every_min(conn, snd, monkeypatch):
    a = _acc(conn)
    _open_ready(snd, a)
    _in_window(monkeypatch)
    snd.settings.update({"replies": {"auto": False}})
    snd._tick()
    assert snd.scans == []
    snd.settings.update({"replies": {"auto": True, "every_min": 30}})
    snd._tick()
    snd._tick()  # 30 minutes have not passed
    assert snd.scans == [a]
    snd._replies_at -= 31 * 60
    snd._tick()
    assert snd.scans == [a, a]


def test_auto_check_only_scans_open_ready_unpaused_numbers_and_never_opens_a_window(conn, snd, monkeypatch):
    ready, closed, not_ready, paused, off = (_acc(conn) for _ in range(5))
    _open_ready(snd, ready)
    _open_ready(snd, closed, is_open=False)
    _open_ready(snd, not_ready, wa="needs_login")
    _open_ready(snd, paused)
    wa_accounts.set_state(conn, paused, paused_reason="paused by you")
    _open_ready(snd, off)
    wa_accounts.set_state(conn, off, enabled=False)
    _in_window(monkeypatch)
    snd._auto_replies(snd.settings.load())
    assert snd.scans == [ready]
    assert snd.opened == []


# ------------------------------------------------------------------------------------------------ the button
def test_button_opens_windows_and_skips_blocked_and_scan_paused(conn, snd):
    a, b, scan, block, off = (_acc(conn) for _ in range(5))
    wa_accounts.set_state(conn, scan, paused_reason=sender.SCAN_PAUSE)
    wa_accounts.set_state(conn, block, paused_reason=sender.BLOCK_PAUSE)
    wa_accounts.set_state(conn, off, enabled=False)
    snd._check_replies_now()  # no send window needed
    assert snd.scans == [a, b] and snd.opened == [a, b]
    summary = snd.state["replies"]["summary"]
    assert any("paused - scan the QR code first" in line for line in summary)
    assert any("block / limit" in line for line in summary)
    assert len(summary) == 4 and snd.state["replies"]["running"] is False and snd.state["busy"] == ""
    assert snd.snapshot()["replies"]["summary"] is not snd.state["replies"]["summary"]


def test_button_command_goes_through_run_dispatch(conn, snd):
    a = _acc(conn)
    snd.commands.put(("check_replies", None))
    snd.commands.put(("quit", None))
    snd.run()
    assert snd.scans == [a]


# ------------------------------------------------------------------------------------------------ results
def test_needs_login_pauses_that_number_only(conn, snd):
    a, b = _acc(conn), _acc(conn)
    snd.script[a] = {"screen": "needs_login", "text": "WhatsApp: not ready (needs_login)"}
    snd._check_replies_now()
    assert wa_accounts.get(conn, a)["paused_reason"] == sender.SCAN_PAUSE
    assert wa_accounts.get(conn, b)["paused_reason"] == ""
    assert snd.state["wa_accounts"][str(a)]["wa"] == "needs_login"
    assert snd.state["paused"]["whatsapp"] == ""
    assert snd.scans == [a, b]


def test_blocked_has_the_same_effects_as_a_blocked_send(conn, snd):
    a, b = _acc(conn), _acc(conn)
    snd.settings.update({"channels": {"whatsapp": True}})
    snd.script[a] = {"screen": "blocked", "text": "x"}
    snd._check_replies_now()
    assert snd.settings.load()["channels"]["whatsapp"] is False
    assert wa_accounts.get(conn, a)["paused_reason"] == sender.BLOCK_PAUSE
    assert "block / limit" in snd.state["paused"]["whatsapp"] and "[" in snd.state["paused"]["whatsapp"]
    assert snd.state["wa"] == "blocked"
    assert snd.scans == [a]  # the other number is not scanned after a block


def test_an_exception_in_one_number_does_not_stop_the_other(conn, snd):
    a, b = _acc(conn), _acc(conn)
    snd.script[a] = RuntimeError("boom")
    snd._check_replies_now()
    assert snd.scans == [a, b]
    r = snd.state["replies"]
    assert "boom" in r["error"] and len(r["summary"]) == 2 and "could not check" in r["summary"][0]
    logs = [row[0] for row in conn.execute("SELECT msg FROM log").fetchall()]
    assert any("boom" in m for m in logs) and any("3 chats read" in m for m in logs)


def test_only_the_button_may_restore_a_minimised_window(conn, snd, monkeypatch):
    a = _acc(conn)
    _open_ready(snd, a)
    _in_window(monkeypatch)
    snd._auto_replies(snd.settings.load())
    assert snd.restores == [False]
    snd._check_replies_now()
    assert snd.restores == [False, True]
