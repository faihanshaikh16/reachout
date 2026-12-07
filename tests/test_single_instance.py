"""One Reachout at a time: lock, main() with a held lock, and the 'login already open' WhatsApp error."""
from pathlib import Path

from reachout import server
from reachout.whatsapp import WaResult
import test_sender_wa as t
from test_sender_wa import db_path, conn, snd  # noqa: F401  (fixtures)


def test_second_lock_fails_while_first_is_held(tmp_path: Path):
    assert server.acquire_single_instance(tmp_path)
    first = server._LOCK_HANDLE
    import sys
    if sys.platform == "win32":
        import msvcrt
        h = open(tmp_path / "reachout.lock", "a+b")
        h.seek(0)
        try:
            msvcrt.locking(h.fileno(), msvcrt.LK_NBLCK, 1)
            raise AssertionError("second lock should fail")
        except OSError:
            pass
        finally:
            h.close()
    assert not server.acquire_single_instance(tmp_path) or server._LOCK_HANDLE is not first
    server.release_single_instance()
    assert server.acquire_single_instance(tmp_path)
    server.release_single_instance()


def test_main_with_held_lock_returns_0_and_starts_no_sender(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(server, "data_dir", lambda: tmp_path)
    opened = []
    monkeypatch.setattr(server.webbrowser, "open", lambda url: opened.append(url))
    monkeypatch.setattr(server, "_port_in_use", lambda port: True)
    started = []
    monkeypatch.setattr(server.Sender, "start", lambda self: started.append(1))
    # hold the lock from a separate handle (a different process would look the same)
    import msvcrt
    h = open(tmp_path / "reachout.lock", "a+b")
    h.seek(0)
    msvcrt.locking(h.fileno(), msvcrt.LK_NBLCK, 1)
    try:
        assert server.main(["--port", "8799"]) == 0
    finally:
        h.seek(0)
        msvcrt.locking(h.fileno(), msvcrt.LK_UNLCK, 1)
        h.close()
    assert started == [] and opened == ["http://127.0.0.1:8799/"]


def test_login_already_open_is_not_a_problem(conn, snd):  # noqa: F811
    a = t._acc(conn)
    m = t._msg(conn, t._lead(conn, 1))
    snd.fake.script[a] = [WaResult("not_sent", "browser problem before sending: Error: BrowserType.launch_persistent_context: "
                                   "Opening in existing browser session.")] * 3
    for _ in range(3):
        t._tick(snd)
    assert t._row(conn, m)["status"] == "approved"
    assert snd._wa_fails.get(a, 0) == 0
    assert not t._acc_row(conn, a)["paused_reason"]
    assert conn.execute("SELECT count(*) FROM log WHERE msg LIKE '%already open in another%'").fetchone()[0] >= 1
