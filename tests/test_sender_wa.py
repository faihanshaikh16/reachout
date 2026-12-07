"""Several WhatsApp numbers in the sender: turn-taking, own limits, follow-ups, pauses, window limit (fake windows,
no browser, no network)."""

import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from reachout import config, sender, store, wa_accounts
from reachout.whatsapp import WaResult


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


class FakeWindows:
    """Stands in for every number's WhatsApp window: records the sends, answers from a script."""

    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []  # (number id, digits)
        self.script: dict[int, list[WaResult]] = {}

    def window(self, acc_id: int) -> Any:
        outer = self

        class Window:
            def send(self, digits: str, text: str, *, preflight: bool = True) -> WaResult:
                outer.sent.append((acc_id, digits))
                queued = outer.script.get(acc_id) or []
                return queued.pop(0) if queued else WaResult("sent", "msg-dblcheck")

            def status(self, timeout_s: float = 60.0) -> WaResult:
                queued = outer.script.get(acc_id) or []
                return queued.pop(0) if queued else WaResult("ready")

            def diagnose(self) -> dict[str, Any]:
                return {}

        return Window()


@pytest.fixture
def snd(tmp_path: Path, db_path: Path, monkeypatch):
    s = sender.Sender(config.Settings(tmp_path / "settings.json"))
    s.settings.update({"test_mode": False, "sending_enabled": True, "channels": {"whatsapp": True}})
    fake = FakeWindows()
    monkeypatch.setattr(sender.Sender, "wa", lambda self, acc: fake.window(int(acc["id"])))
    s.fake = fake  # type: ignore[attr-defined]
    return s


def _acc(conn, daily_max: int = 30, linked: bool = True) -> int:
    """A new number; ``linked`` resumes it (a brand-new number starts paused until its QR code is scanned)."""
    acc_id = wa_accounts.add(conn, daily_max=daily_max)
    if linked:
        wa_accounts.set_state(conn, acc_id, paused_reason="")
    return acc_id


def _lead(conn, n: int) -> int:
    now = config.iso()
    cur = conn.execute(
        "INSERT INTO leads (source, name, phone_e164, stage, created_at, updated_at) "
        "VALUES ('t', ?, ?, 'approved', ?, ?)", (f"Biz {n}", f"+9198500000{n:02d}", now, now))
    conn.commit()
    return int(cur.lastrowid or 0)


def _msg(conn, lead_id: int, kind: str = "first", status: str = "approved", acc_id: int | None = None) -> int:
    now = config.iso()
    sent = status in ("sent", "check_manually", "sending")
    cur = conn.execute(
        "INSERT INTO messages (lead_id, kind, channel, body, source, status, wa_account_id, created_at, approved_at, "
        "sending_at, sent_at) VALUES (?, ?, 'whatsapp', 'Hi there', 'test', ?, ?, ?, ?, ?, ?)",
        (lead_id, kind, status, acc_id, now, now, now if sent else None, now if status == "sent" else None))
    conn.commit()
    return int(cur.lastrowid or 0)


def _row(conn, msg_id: int) -> sqlite3.Row:
    return conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()


def _acc_row(conn, acc_id: int) -> dict[str, Any]:
    return wa_accounts.get(conn, acc_id) or {}


def _tick(snd) -> None:
    """One tick of the WhatsApp schedule, as if every number's wait was over."""
    snd._wa_due.clear()
    now = config.now_ist()
    snd._tick_whatsapp(snd.settings.load(), now, (now - timedelta(hours=1), now + timedelta(hours=8)))


def _new_messages(conn, count: int) -> list[int]:
    return [_msg(conn, _lead(conn, n)) for n in range(1, count + 1)]


# ------------------------------------------------------------------------------------------------ taking turns
def test_numbers_take_turns(conn, snd):
    a, b = _acc(conn), _acc(conn)
    _new_messages(conn, 4)
    _tick(snd)
    assert [n for n, _ in snd.fake.sent] == [a, b]
    _tick(snd)
    assert [n for n, _ in snd.fake.sent] == [a, b, a, b]
    rows = conn.execute("SELECT wa_account_id FROM messages WHERE status = 'sent' ORDER BY id").fetchall()
    assert [r[0] for r in rows] == [a, b, a, b]


def test_the_number_that_sent_least_goes_first(conn, snd):
    a, b = _acc(conn), _acc(conn)
    _msg(conn, _lead(conn, 90), status="sent", acc_id=a)  # number a already sent today
    _new_messages(conn, 1)
    _tick(snd)
    assert [n for n, _ in snd.fake.sent] == [b]


def test_each_number_stops_at_its_own_daily_max(conn, snd):
    a, b = _acc(conn, daily_max=1), _acc(conn, daily_max=3)
    _new_messages(conn, 8)
    for _ in range(6):
        _tick(snd)
    numbers = [n for n, _ in snd.fake.sent]
    assert numbers.count(a) == 1 and numbers.count(b) == 3
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE status = 'approved'").fetchone()[0] == 4


def test_next_due_is_kept_per_number_and_in_the_snapshot(conn, snd):
    a, b = _acc(conn), _acc(conn)
    _new_messages(conn, 2)
    _tick(snd)
    snap = snd.snapshot()
    assert set(snap["wa_next_due"]) == {str(a), str(b)}
    assert snap["next_due"]["whatsapp"] == min(snap["wa_next_due"].values())
    assert snap["wa_accounts"][str(a)]["wa"] == "ready" and snap["wa"] == "ready"
    snap["wa_accounts"][str(a)]["wa"] = "changed"  # a copy: the sender's own state is not touched
    assert snd.snapshot()["wa_accounts"][str(a)]["wa"] == "ready"
    snd._tick_whatsapp(snd.settings.load(), config.now_ist(),
                       (config.now_ist() - timedelta(hours=1), config.now_ist() + timedelta(hours=8)))
    assert len(snd.fake.sent) == 2  # both numbers wait for their own next send time


# ------------------------------------------------------------------------------------------------ follow-ups
def test_follow_up_goes_only_from_the_number_that_sent_the_first_message(conn, snd):
    a, b = _acc(conn), _acc(conn)
    lead = _lead(conn, 1)
    _msg(conn, lead, status="sent", acc_id=b)
    follow = _msg(conn, lead, kind="follow_up")
    _tick(snd)
    assert snd.fake.sent == [(b, "919850000001")]
    assert _row(conn, follow)["status"] == "sent" and _row(conn, follow)["wa_account_id"] == b
    assert a != b


def test_follow_up_waits_while_its_number_is_paused_or_off(conn, snd):
    a, b = _acc(conn), _acc(conn)
    lead = _lead(conn, 1)
    _msg(conn, lead, status="sent", acc_id=b)
    follow = _msg(conn, lead, kind="follow_up")
    wa_accounts.set_state(conn, b, paused_reason="paused by hand")
    _tick(snd)
    assert snd.fake.sent == [] and _row(conn, follow)["status"] == "approved"
    wa_accounts.set_state(conn, b, paused_reason="", enabled=False)
    _tick(snd)
    assert snd.fake.sent == [] and _row(conn, follow)["status"] == "approved"
    snd._send_one(dict(_row(conn, follow)), "whatsapp", snd.settings.load())  # a direct send does not pick another number either
    assert snd.fake.sent == [] and _row(conn, follow)["status"] == "approved"
    wa_accounts.set_state(conn, b, enabled=True)
    _tick(snd)
    assert snd.fake.sent == [(b, "919850000001")] and _row(conn, follow)["status"] == "sent"


# ------------------------------------------------------------------------------------------------ pauses
def test_needs_login_pauses_only_that_number_and_frees_the_message(conn, snd):
    a, b = _acc(conn), _acc(conn)
    first, second = _new_messages(conn, 2)
    snd.fake.script[a] = [WaResult("needs_login")]
    _tick(snd)
    assert snd.fake.sent == [(a, "919850000001"), (b, "919850000002")]
    assert _acc_row(conn, a)["paused_reason"] == "scan the QR code in this number's WhatsApp window"
    assert _acc_row(conn, b)["paused_reason"] == ""
    assert snd.state["paused"]["whatsapp"] == ""  # the channel goes on
    freed = _row(conn, first)
    assert freed["status"] == "approved" and freed["wa_account_id"] is None
    assert _row(conn, second)["status"] == "sent" and _row(conn, second)["wa_account_id"] == b
    _tick(snd)  # the freed first message later goes from the other number
    assert snd.fake.sent[-1] == (b, "919850000001") and _row(conn, first)["wa_account_id"] == b
    assert snd.snapshot()["wa_accounts"][str(a)]["wa"] == "needs_login"


def test_blocked_stops_all_numbers(conn, snd):
    a, b = _acc(conn), _acc(conn)
    first, second = _new_messages(conn, 2)
    snd.fake.script[a] = [WaResult("blocked")]
    _tick(snd)
    assert snd.fake.sent == [(a, "919850000001")]  # nothing more in this tick
    expected = "WhatsApp shows a block / limit screen on this number - all WhatsApp sending stopped"
    assert _acc_row(conn, a)["paused_reason"] == expected
    assert snd.settings.load()["channels"]["whatsapp"] is False
    assert snd.state["paused"]["whatsapp"].startswith("WhatsApp shows a block / limit screen") and "WhatsApp 1" in (
        snd.state["paused"]["whatsapp"])
    assert _row(conn, first)["status"] == "approved" and _row(conn, second)["status"] == "approved"
    assert snd.state["wa"] == "blocked" and b


def test_three_problems_in_a_row_pause_only_that_number_in_the_database(conn, snd):
    a, b = _acc(conn), _acc(conn, daily_max=0)  # only number a can send
    _new_messages(conn, 3)
    snd.fake.script[a] = [WaResult("not_sent", "chat did not open")] * 3
    for _ in range(3):
        _tick(snd)
    assert len(snd.fake.sent) == 3
    assert _acc_row(conn, a)["paused_reason"] == "3 problems in a row - check the log, then resume it"
    assert _acc_row(conn, b)["paused_reason"] == "" and snd.state["paused"]["whatsapp"] == ""
    assert conn.execute("SELECT COUNT(*) FROM log WHERE level = 'warn' AND msg LIKE '%WhatsApp 1 paused%'"
                        ).fetchone()[0] == 1
    _tick(snd)
    assert len(snd.fake.sent) == 3  # paused: nothing more from it


def test_unclear_results_count_per_number_and_a_success_resets(conn, snd):
    a, b = _acc(conn), _acc(conn, daily_max=0)
    msgs = _new_messages(conn, 4)
    snd.fake.script[a] = [WaResult("uncertain", "no bubble"), WaResult("sent", "x"), WaResult("uncertain", "no bubble"),
                          WaResult("uncertain", "no bubble")]
    for _ in range(4):
        _tick(snd)
    assert _row(conn, msgs[0])["status"] == "check_manually"
    assert _acc_row(conn, a)["paused_reason"] == "" and b  # the sent one in between reset the count
    assert snd._wa_fails[a] == 2


def test_resumed_number_starts_clean(conn, snd):
    a = _acc(conn)
    _new_messages(conn, 1)
    snd._wa_fails[a] = 2
    wa_accounts.set_state(conn, a, paused_reason="3 problems in a row - check the log, then resume it")
    _tick(snd)
    assert snd.fake.sent == []
    wa_accounts.set_state(conn, a, paused_reason="")
    snd._wa_due[a] = config.now_ist() + timedelta(hours=1)
    snd._tick_whatsapp(snd.settings.load(), config.now_ist(),
                       (config.now_ist() - timedelta(hours=1), config.now_ist() + timedelta(hours=8)))
    assert a not in snd._wa_fails and len(snd.fake.sent) == 1  # failure count and wait forgotten


def test_open_window_clears_a_scan_pause(conn, snd):
    a = _acc(conn)
    wa_accounts.set_state(conn, a, paused_reason="scan the QR code in this number's WhatsApp window")
    snd._open_wa(a)
    assert _acc_row(conn, a)["paused_reason"] == "" and snd.snapshot()["wa_accounts"][str(a)]["wa"] == "ready"
    wa_accounts.set_state(conn, a, paused_reason="3 problems in a row - check the log, then resume it")
    snd._open_wa(None)  # None = the first turned-on number
    assert _acc_row(conn, a)["paused_reason"].startswith("3 problems")


def test_new_number_starts_paused_and_is_not_picked(conn, snd):
    a = _acc(conn, linked=False)
    assert _acc_row(conn, a)["paused_reason"] == wa_accounts.SCAN_PAUSE == sender.SCAN_PAUSE
    lead = _lead(conn, 1)
    m = _msg(conn, lead)
    _tick(snd)
    assert snd.fake.sent == [] and _row(conn, m)["status"] == "approved"


def test_open_window_and_self_test_work_on_a_paused_number(conn, snd):
    a = _acc(conn, linked=False)
    snd.settings.update({"test_phone": "+919850000099"})
    snd._open_wa(a)
    assert snd.snapshot()["wa_accounts"][str(a)]["wa"] == "ready"
    wa_accounts.set_state(conn, a, paused_reason="paused by you")
    snd._test_wa((a, "hello"))
    assert snd.fake.sent == [(a, "919850000099")]


def test_sent_self_test_clears_a_scan_pause_and_the_number_then_sends(conn, snd):
    a = _acc(conn, linked=False)
    snd.settings.update({"test_phone": "+919850000099"})
    snd._test_wa((a, "hello"))
    assert _acc_row(conn, a)["paused_reason"] == ""
    assert conn.execute("SELECT COUNT(*) FROM log WHERE msg LIKE '%is linked and ready to send%'").fetchone()[0] == 1
    m = _msg(conn, _lead(conn, 1))
    _tick(snd)
    assert _row(conn, m)["status"] == "sent" and _row(conn, m)["wa_account_id"] == a


def test_self_test_that_is_not_sent_keeps_the_scan_pause(conn, snd):
    a = _acc(conn, linked=False)
    snd.settings.update({"test_phone": "+919850000099"})
    snd.fake.script[a] = [WaResult("needs_login")]
    snd._test_wa((a, "hello"))
    assert _acc_row(conn, a)["paused_reason"] == wa_accounts.SCAN_PAUSE


@pytest.mark.parametrize("reason", [sender.BLOCK_PAUSE, sender.FAILS_PAUSE, "paused by you"])
def test_sent_self_test_does_not_clear_other_pauses(conn, snd, reason):
    a = _acc(conn)
    wa_accounts.set_state(conn, a, paused_reason=reason)
    snd.settings.update({"test_phone": "+919850000099"})
    snd._test_wa((a, "hello"))
    assert _acc_row(conn, a)["paused_reason"] == reason


def test_self_test_line_names_the_number(conn, snd):
    a = _acc(conn)
    snd.settings.update({"test_phone": "+919850000099"})
    snd._test_wa((a, "hello"))
    assert snd.fake.sent == [(a, "919850000099")]
    assert snd.state["last_test"].startswith("WhatsApp test to your number (from WhatsApp 1): sent")
    snd._test_wa("hello again")  # the old shape: the first turned-on number
    assert len(snd.fake.sent) == 2 and snd.state["last_test"].startswith("WhatsApp test to your number (from")


# ------------------------------------------------------------------------------------------------ one message, one send
def test_wa_account_id_is_stored_on_a_sent_message(conn, snd):
    a = _acc(conn)
    (msg,) = _new_messages(conn, 1)
    _tick(snd)
    assert _row(conn, msg)["status"] == "sent" and _row(conn, msg)["wa_account_id"] == a


def test_a_claimed_message_is_never_sent_by_a_second_number(conn, snd):
    a, b = _acc(conn), _acc(conn)
    (msg,) = _new_messages(conn, 1)
    stale = dict(_row(conn, msg))  # both numbers saw it waiting
    cfg = snd.settings.load()
    snd._send_one(dict(stale), "whatsapp", cfg, wa_acc=_acc_row(conn, a))
    snd._send_one(dict(stale), "whatsapp", cfg, wa_acc=_acc_row(conn, b))
    assert snd.fake.sent == [(a, "919850000001")]


def test_send_one_picks_the_number_that_sent_least(conn, snd):
    a, b = _acc(conn), _acc(conn)
    _msg(conn, _lead(conn, 90), status="sent", acc_id=a)
    (msg,) = _new_messages(conn, 1)
    snd._send_one(dict(_row(conn, msg)), "whatsapp", snd.settings.load())
    assert snd.fake.sent == [(b, "919850000001")]


def test_send_one_without_a_usable_number_leaves_the_message_approved(conn, snd):
    a = _acc(conn)
    (msg,) = _new_messages(conn, 1)
    wa_accounts.set_state(conn, a, paused_reason="paused by hand")
    snd._send_one(dict(_row(conn, msg)), "whatsapp", snd.settings.load())
    row = _row(conn, msg)
    assert snd.fake.sent == [] and row["status"] == "approved" and row["attempts"] == 0 and row["sending_at"] is None


def test_no_numbers_at_all_sends_nothing(conn, snd):
    _new_messages(conn, 2)
    _tick(snd)
    assert snd.fake.sent == []


def test_a_paused_channel_or_switched_off_whatsapp_stops_the_loop(conn, snd):
    _acc(conn), _acc(conn)
    _new_messages(conn, 3)
    snd.pause("whatsapp", "stopped by hand")
    _tick(snd)
    assert snd.fake.sent == []


# ------------------------------------------------------------------------------------------------ old call shape
def test_old_three_argument_finish_wa_still_works(conn, snd):
    lead_id = _lead(conn, 1)
    msg_id = _msg(conn, lead_id, status="sending")
    lead = store.get_lead(conn, lead_id)
    snd._finish_wa(dict(_row(conn, msg_id)), lead, WaResult("sent", "msg-dblcheck"))
    assert _row(conn, msg_id)["status"] == "sent"
    second = _msg(conn, _lead(conn, 2), status="sending")
    snd._finish_wa(dict(_row(conn, second)), store.get_lead(conn, 2), WaResult("needs_login"))
    assert _row(conn, second)["status"] == "approved"
    assert snd.state["paused"]["whatsapp"] == "scan the QR code in the WhatsApp window"  # channel level, as before
    for _ in range(3):
        snd._finish_wa(dict(_row(conn, second)), store.get_lead(conn, 2), WaResult("uncertain", "x"))
    assert snd.state["paused"]["whatsapp"].startswith("3 problems in a row")


# ------------------------------------------------------------------------------------------------ windows
class _FakeWindow:
    def __init__(self, profile_dir: Path, *, browser_channel: str = "chrome", **kw: Any) -> None:
        self.profile_dir = profile_dir
        self.is_open = False  # like the real one: a window opens when it is first used
        self.closed = 0

    def close(self) -> None:
        self.is_open = False
        self.closed += 1


@pytest.fixture
def real_wa(tmp_path: Path, db_path: Path, monkeypatch):
    """A Sender whose own ``wa()`` runs, with fake windows and a steady clock."""
    s = sender.Sender(config.Settings(tmp_path / "settings.json"))
    monkeypatch.setattr(sender, "WhatsApp", _FakeWindow)
    ticks = iter(range(1, 1000))
    monkeypatch.setattr(sender.time, "monotonic", lambda: float(next(ticks)))
    return s


def _use(window: _FakeWindow) -> _FakeWindow:
    window.is_open = True
    return window


def test_more_than_the_window_limit_closes_the_least_recently_used(conn, real_wa):
    ids = [_acc(conn) for _ in range(4)]
    accs = [_acc_row(conn, i) for i in ids]
    assert sender.MAX_OPEN_WINDOWS == 3
    first = [_use(real_wa.wa(a)) for a in accs[:3]]
    assert all(w.is_open for w in first)
    assert first[0].profile_dir == wa_accounts.profile_dir(accs[0])
    assert real_wa.wa(accs[0]) is first[0]  # used again: now number 2 is the one used longest ago
    fourth = _use(real_wa.wa(accs[3]))
    assert [w.is_open for w in first] == [True, False, True] and fourth.is_open
    real_wa.wa(accs[1])  # its turn again: room is made first (the window itself opens when it is used)
    assert not first[2].is_open and sum(w.is_open for w in real_wa._was.values()) == 2


def test_windows_of_removed_or_switched_off_numbers_are_closed(conn, real_wa):
    a, b = _acc(conn), _acc(conn)
    wa_a, wa_b = _use(real_wa.wa(_acc_row(conn, a))), _use(real_wa.wa(_acc_row(conn, b)))
    wa_accounts.set_state(conn, b, enabled=False)
    real_wa._close_stale_windows(wa_accounts.list_all(conn))
    assert wa_a.is_open and not wa_b.is_open
    real_wa._close_all_windows()
    assert not wa_a.is_open and real_wa._was == {}


# ------------------------------------------------------------------------------------------------ turned-off numbers, failed first messages
def test_open_and_self_test_do_nothing_for_a_turned_off_number(conn, snd):
    a = _acc(conn)
    wa_accounts.set_state(conn, a, enabled=False)
    snd.settings.update({"test_phone": "+919850000099"})
    snd._open_wa(a)
    assert snd.state["last_test"].endswith("Turn this number on first.") and snd.snapshot()["wa_accounts"] == {}
    snd._test_wa((a, "hello"))
    assert snd.fake.sent == [] and snd.state["last_test"].endswith("Turn this number on first.")


def test_a_failed_first_message_is_free_to_go_from_any_number_when_retried(conn, snd):
    a = _acc(conn)
    lead = _lead(conn, 1)
    msg = _msg(conn, lead)
    snd.fake.script[a] = [WaResult("not_sent", "x"), WaResult("not_sent", "x")]
    _tick(snd)
    _tick(snd)
    row = _row(conn, msg)
    assert row["status"] == "failed" and row["wa_account_id"] is None
