"""/api/security status and the recovery-key endpoint."""
import queue
import types
from pathlib import Path

import pytest

from reachout import server, store, vault, wa_accounts
from reachout.config import Settings


class FakeSender:
    def __init__(self):
        self.commands = queue.Queue()

    def snapshot(self):
        return {"mb_next_due": {}, "replies": {}}


@pytest.fixture
def app(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    store.init(tmp_path / "reachout.db")
    monkeypatch.setattr(server, "mailbox_stats", lambda conn, now, worker=None: {})
    settings = Settings(tmp_path / "settings.json")
    wa_accounts.migrate(settings)
    return server.App(settings, FakeSender(), types.SimpleNamespace(jobs=queue.Queue(), current=""), "tok", 1, None)


def _route(app, method, path):
    return next(f for m, p, f in app.routes if m == method and p.fullmatch(path))


def test_routes_exist_with_right_methods(app):
    assert any(m == "GET" and p.fullmatch("/api/security") for m, p, _ in app.routes)
    assert any(m == "POST" and p.fullmatch("/api/security/recovery_key") for m, p, _ in app.routes)
    assert not any(m == "GET" and p.fullmatch("/api/security/recovery_key") for m, p, _ in app.routes)


def test_status_shape_and_values(app, monkeypatch):
    monkeypatch.setattr(store, "security_status", lambda: {"db_encrypted": True, "backups_total": 5,
                                                           "backups_encrypted": 4, "key_file": True}, raising=False)
    monkeypatch.setattr(type(app.settings), "raw_secrets_plain", lambda self: False)
    r = _route(app, "GET", "/api/security")(None)
    assert set(r) == {"db_encrypted", "secrets_encrypted", "backups_total", "backups_encrypted", "key_file", "plain_files"}
    assert r["db_encrypted"] is True and r["backups_total"] == 5 and r["backups_encrypted"] == 4 and r["key_file"] is True
    assert r["secrets_encrypted"] is vault.available()


def test_status_secrets_plain_is_false(app, monkeypatch):
    monkeypatch.setattr(type(app.settings), "raw_secrets_plain", lambda self: True)
    assert _route(app, "GET", "/api/security")(None)["secrets_encrypted"] is False


def test_status_survives_a_failing_store_function(app, monkeypatch):
    def boom():
        raise RuntimeError("x")
    monkeypatch.setattr(store, "security_status", boom, raising=False)
    r = _route(app, "GET", "/api/security")(None)
    assert r["db_encrypted"] is False and r["backups_total"] == 0


@pytest.mark.parametrize("body", [None, {}, {"confirm": "show"}, {"confirm": "yes"}, {"confirm": ""}, "SHOW", []])
def test_recovery_key_needs_exact_confirm(app, monkeypatch, body):
    monkeypatch.setattr(store, "recovery_key", lambda: "ABCD-EFGH", raising=False)
    with pytest.raises(server.ApiError) as e:
        _route(app, "POST", "/api/security/recovery_key")(body)
    assert e.value.status == 400


def test_recovery_key_with_confirm(app, monkeypatch):
    monkeypatch.setattr(store, "recovery_key", lambda: "ABCD-EFGH-IJKL", raising=False)
    assert _route(app, "POST", "/api/security/recovery_key")({"confirm": "SHOW"}) == {"key": "ABCD-EFGH-IJKL"}


def test_plain_files_counted_and_exports_cleared(app, tmp_path):
    (tmp_path / "exports").mkdir()
    (tmp_path / "exports" / "needs_scan.csv").write_text("a", encoding="utf-8")
    (tmp_path / "scans" / "x").mkdir(parents=True)
    (tmp_path / "scans" / "x" / "assessments.jsonl").write_text("b", encoding="utf-8")
    assert _route(app, "GET", "/api/security")(None)["plain_files"] == 2
    assert _route(app, "POST", "/api/security/clear_exports")({}) == {"removed": 1}
    assert not (tmp_path / "exports" / "needs_scan.csv").exists()
    assert (tmp_path / "scans" / "x" / "assessments.jsonl").exists()
    assert _route(app, "GET", "/api/security")(None)["plain_files"] == 1


def test_bad_content_length_is_400_not_500_or_hang(app):
    import json
    import socket
    import threading
    from http.server import ThreadingHTTPServer

    server.Handler.app = app
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    app.port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def post(length):
        s = socket.create_connection(("127.0.0.1", app.port), timeout=5)
        s.sendall((f"POST /api/security/recovery_key HTTP/1.1\r\nHost: 127.0.0.1:{app.port}\r\nX-Reachout-Token: tok\r\n"
                   f"Content-Type: application/json\r\nContent-Length: {length}\r\nConnection: close\r\n\r\n{{}}").encode())
        raw = b""
        while chunk := s.recv(4096):
            raw += chunk
        s.close()
        head, _, body = raw.partition(b"\r\n\r\n")
        return int(head.split()[1]), json.loads(body)

    try:
        for bad in ("abc", "-1", "-99999"):
            assert post(bad) == (400, {"error": "bad length"})
        assert post(2_000_000)[0] == 413
    finally:
        httpd.shutdown()
        httpd.server_close()
