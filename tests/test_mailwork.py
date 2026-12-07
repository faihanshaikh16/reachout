"""Warm-up engine: window rules, recipients, caps, IMAP rescue / seen / reply logic, test command, stats.
No network: the IMAP server and send_mail are fakes."""

import json
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from reachout import config, mailboxes, mailer, mailwork, store, warmup_list

NOW = datetime.combine(config.now_ist().date(), datetime.min.time().replace(hour=12), config.IST)
OLD = (NOW.date() - timedelta(days=40)).isoformat()


# ------------------------------------------------------------------------------------------------ fakes
class FakeImap:
    """Mimics the imaplib calls mailwork uses."""

    servers: dict[str, "FakeImap"] = {}
    instances: list["FakeImap"] = []

    def __init__(self, caps: tuple[str, ...] = ("IMAP4REV1", "MOVE", "UIDPLUS")) -> None:
        self.capabilities = caps
        self.folders: dict[str, dict[str, Any]] = {
            "INBOX": {"flags": "\\HasNoChildren", "validity": 7, "msgs": {}},
            "Junk": {"flags": "\\HasNoChildren \\Junk", "validity": 8, "msgs": {}},
        }
        self.current = ""
        self.calls: list[tuple] = []
        self.fail_login = False
        self.logged_out = False

    def add(self, folder: str, uid: int, message_id: str, *, subject: str = "Hi", sender: str = "a@x.com") -> None:
        self.folders[folder]["msgs"][uid] = {"mid": message_id, "subject": subject, "from": sender, "flags": set()}

    def login(self, user: str, password: str) -> None:
        if self.fail_login:
            raise OSError("LOGIN failed")

    def logout(self) -> None:
        self.logged_out = True

    def list(self):
        return "OK", [f'({f["flags"]}) "/" "{n}"'.encode() for n, f in self.folders.items()]

    def select(self, name: str, readonly: bool = False):
        name = name.strip('"')
        assert readonly is False
        if name not in self.folders:
            return "NO", [b"nope"]
        self.current = name
        return "OK", [str(len(self.folders[name]["msgs"])).encode()]

    def response(self, code: str):
        return code, [str(self.folders[self.current]["validity"]).encode()]

    def uid(self, cmd: str, *args: Any):
        self.calls.append((cmd, self.current) + args)
        msgs = self.folders[self.current]["msgs"]
        if cmd == "SEARCH":
            if args[1] == "UID":
                low = int(args[2].split(":")[0])
                found = [u for u in msgs if u >= low] or ([max(msgs)] if msgs else [])  # real servers do this
            else:
                found = list(msgs)
            return "OK", [" ".join(str(u) for u in sorted(found)).encode()]
        if cmd == "FETCH":
            out: list[Any] = []
            for u in (int(x) for x in args[0].split(",")):
                m = msgs[u]
                head = f"Message-ID: {m['mid']}\r\nFrom: {m['from']}\r\nSubject: {m['subject']}\r\n\r\n".encode()
                out += [(f"{u} (UID {u} BODY[HEADER.FIELDS (MESSAGE-ID)] {{{len(head)}}}".encode(), head), b")"]
            return "OK", out
        if cmd == "STORE":
            msgs[int(args[0])]["flags"].add(args[2].strip("()"))
            return "OK", [b""]
        if cmd in ("MOVE", "COPY"):
            m = msgs[int(args[0])]
            dest = self.folders[args[1]]["msgs"]
            dest[max(dest, default=100) + 1] = {**m, "flags": set(m["flags"])}
            if cmd == "MOVE":
                del msgs[int(args[0])]
            return "OK", [b""]
        if cmd == "EXPUNGE":
            msgs.pop(int(args[0]), None)
            return "OK", [b""]
        raise AssertionError(cmd)

    def expunge(self):
        self.calls.append(("expunge", self.current))
        msgs = self.folders[self.current]["msgs"]
        for u in [u for u, m in msgs.items() if "\\Deleted" in m["flags"]]:
            del msgs[u]
        return "OK", [b""]


class Env:
    def __init__(self, settings, sent, worker, conn) -> None:
        self.settings, self.sent, self.worker, self.conn = settings, sent, worker, conn


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    store.init(tmp_path / "reachout.db")
    settings = config.Settings(tmp_path / "settings.json")
    settings.update({"sending_enabled": True, "test_email": "me@example.com",
                     "warmup": {"manual": False},  # these tests cover the automatic (inbox-reading) warm-up
                     "window": {"days": [0, 1, 2, 3, 4, 5, 6], "start": "10:00", "end": "18:00"}})
    sent: list[dict[str, Any]] = []

    def fake_send(smtp, sender, to, subject, body, **kw):
        sent.append({"smtp": smtp, "to": to, "subject": subject, "body": body, **kw})
        return kw.get("message_id", "")

    monkeypatch.setattr(mailwork.mailer, "send_mail", fake_send)
    FakeImap.servers, FakeImap.instances = {}, []

    def connect(host: str, port: int) -> FakeImap:
        server = FakeImap.servers.setdefault(host, FakeImap())  # a mailbox without a test server: empty, working inbox
        FakeImap.instances.append(server)
        return server

    monkeypatch.setattr(mailwork, "_connect", connect)
    worker = mailwork.MailWorker(settings)
    worker.rng.seed(1)
    conn = store.connect(tmp_path / "reachout.db")
    yield Env(settings, sent, worker, conn)
    conn.close()


def _mb(conn, n: int, **extra) -> int:
    return mailboxes.save(conn, {"label": f"M{n}", "from_email": f"m{n}@example.com", "from_name": f"Name{n} Last",
                                 "smtp_host": "smtp.example.com", "imap_host": f"imap{n}.example.com",
                                 "smtp_password": "secretpw", "warmup_start": OLD, "warmup_daily_max": 3,
                                 "imap_enabled": 1, "role": "outreach" if n % 2 else "warmup_partner", **extra})


def _run_ticks(env, now: datetime, n: int = 40) -> None:
    for i in range(n):
        env.worker._tick(now + timedelta(minutes=15 * i))


def _mail_row(conn, from_mb: int, to_mb: int, mid: str, **extra) -> int:
    cur = conn.execute("INSERT INTO warmup_mails (from_mb, to_mb, message_id, subject, in_reply_to, sent_at) "
                       "VALUES (?, ?, ?, ?, ?, ?)", (from_mb, to_mb, mid, extra.get("subject", "Plan"),
                                                     extra.get("in_reply_to", ""), config.iso(NOW)))
    conn.commit()
    return int(cur.lastrowid or 0)


def _rows(conn) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM warmup_mails ORDER BY id").fetchall()


def _imap_for(n: int, **kw) -> FakeImap:
    server = FakeImap(**kw)
    FakeImap.servers[f"imap{n}.example.com"] = server
    return server


# ------------------------------------------------------------------------------------------------ sending rules
def test_sends_between_mailboxes_inside_window(env):
    ids = {_mb(env.conn, 1), _mb(env.conn, 2), _mb(env.conn, 3)}
    emails = {f"m{i}@example.com" for i in (1, 2, 3)}
    _run_ticks(env, NOW, 30)
    assert env.sent
    rows = _rows(env.conn)
    assert all(r["from_mb"] != r["to_mb"] and r["to_mb"] in ids for r in rows)
    assert {s["to"] for s in env.sent} <= emails
    assert all(s["smtp"]["from_email"] != s["to"] for s in env.sent)
    assert all(s["message_id"].endswith("@example.com>") for s in env.sent)


def test_never_outside_window(env):
    _mb(env.conn, 1)
    _mb(env.conn, 2)
    _run_ticks(env, NOW.replace(hour=19), 10)
    _run_ticks(env, NOW.replace(hour=5), 10)
    assert env.sent == [] and _rows(env.conn) == []


def test_never_when_sending_disabled(env):
    _mb(env.conn, 1)
    _mb(env.conn, 2)
    env.settings.update({"sending_enabled": False})
    _run_ticks(env, NOW, 20)
    assert env.sent == []


def test_test_mode_does_not_stop_warmup(env):
    _mb(env.conn, 1)
    _mb(env.conn, 2)
    env.settings.update({"test_mode": True})
    _run_ticks(env, NOW, 20)
    assert env.sent


def test_single_mailbox_sends_nothing(env):
    _mb(env.conn, 1)
    _run_ticks(env, NOW, 20)
    assert env.sent == []


def test_paused_mailbox_is_not_a_recipient(env):
    _mb(env.conn, 1)
    _mb(env.conn, 2)
    c = _mb(env.conn, 3)
    mailboxes.set_state(env.conn, c, paused_reason="login refused")
    _run_ticks(env, NOW, 40)
    assert env.sent and all(s["to"] != "m3@example.com" and s["smtp"]["from_email"] != "m3@example.com"
                            for s in env.sent)


def test_daily_cap_respected(env):
    a, b = _mb(env.conn, 1), _mb(env.conn, 2)  # cap 3 each
    _run_ticks(env, NOW, 31)
    for mb in (a, b):
        assert mailboxes.warmup_sent_today(env.conn, mb, NOW) <= 3
    assert len(env.sent) == 6


def test_spacing_at_least_ten_minutes_minus_jitter(env):
    bounds = config.window_bounds(env.settings.load(), NOW)
    assert bounds
    for _ in range(50):
        assert env.worker._schedule(NOW, bounds, 3) - NOW >= timedelta(seconds=480)


def test_not_sent_deletes_row_and_auth_error_pauses(env, monkeypatch):
    a, b = _mb(env.conn, 1), _mb(env.conn, 2)

    def boom(*a_, **kw):
        raise mailer.MailAuthError("SMTP login refused: 535")

    monkeypatch.setattr(mailwork.mailer, "send_mail", boom)
    mb_a, mb_b = mailboxes.get(env.conn, a), mailboxes.get(env.conn, b)
    assert not mailwork._send_warmup(env.conn, env.settings.load(), mb_a, mb_b, "S", "B", NOW)
    assert _rows(env.conn) == []
    assert "login refused" in mailboxes.get(env.conn, a)["paused_reason"]

    def unsure(*a_, **kw):
        raise mailer.MailUncertain("broke")

    monkeypatch.setattr(mailwork.mailer, "send_mail", unsure)
    assert mailwork._send_warmup(env.conn, env.settings.load(), mb_b, mb_a, "S", "B", NOW)
    assert len(_rows(env.conn)) == 1


def test_thread_survives_exception(env, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(env.worker, "_tick", broken)
    env.worker._handle("tick", None)  # must not raise
    assert "kaboom" in env.conn.execute("SELECT msg FROM log ORDER BY id DESC").fetchone()[0]


# ------------------------------------------------------------------------------------------------ IMAP pass
def test_rescue_from_spam_with_move(env):
    a, b = _mb(env.conn, 1), _mb(env.conn, 2)
    _mail_row(env.conn, a, b, "<w1@example.com>")
    server = _imap_for(2)
    server.add("Junk", 4, "<W1@example.com>")
    server.add("INBOX", 3, "<other@real.com>")  # not a warm-up mail
    env.worker.rng.random = lambda: 0.99  # no replies, no flag
    env.worker._imap_pass(NOW, force=True)
    row = _rows(env.conn)[0]
    assert row["folder"] == "spam" and row["rescued"] == 1 and row["seen_at"]
    inbox = server.folders["INBOX"]["msgs"]
    assert any(m["mid"] == "<W1@example.com>" and "\\Seen" in m["flags"] for m in inbox.values())
    assert server.folders["Junk"]["msgs"] == {}
    assert inbox[3]["flags"] == set()  # untouched
    assert server.logged_out
    assert mailboxes.get(env.conn, b)["imap_status"].startswith("ok, checked 12:00")


def test_rescue_copy_fallback(env):
    a, b = _mb(env.conn, 1), _mb(env.conn, 2)
    _mail_row(env.conn, a, b, "<w1@example.com>")
    server = _imap_for(2, caps=("IMAP4REV1",))
    server.add("Junk", 4, "<w1@example.com>")
    env.worker.rng.random = lambda: 0.99
    env.worker._imap_pass(NOW, force=True)
    assert not any(c[0] == "expunge" for c in server.calls)  # no UIDPLUS: never a blanket expunge
    assert any(m["mid"] == "<w1@example.com>" for m in server.folders["INBOX"]["msgs"].values())
    assert _rows(env.conn)[0]["rescued"] == 1


def test_inbox_mail_is_seen_not_moved(env):
    a, b = _mb(env.conn, 1), _mb(env.conn, 2)
    _mail_row(env.conn, a, b, "<w1@example.com>")
    server = _imap_for(2)
    server.add("INBOX", 9, "<w1@example.com>")
    env.worker.rng.random = lambda: 0.99
    env.worker._imap_pass(NOW, force=True)
    assert "\\Seen" in server.folders["INBOX"]["msgs"][9]["flags"]
    row = _rows(env.conn)[0]
    assert row["folder"] == "inbox" and row["rescued"] == 0
    assert not any(c[0] in ("MOVE", "COPY") for c in server.calls)


def test_first_run_uses_since_then_uid_filter(env):
    a, b = _mb(env.conn, 1), _mb(env.conn, 2)
    server = _imap_for(2)
    server.add("INBOX", 5, "<x@real.com>")
    env.worker.rng.random = lambda: 0.99
    env.worker._imap_pass(NOW, force=True)
    first = [c for c in server.calls if c[0] == "SEARCH" and c[1] == "INBOX"][0]
    assert first[3] == "SINCE" and first[4] == mailwork._imap_date(NOW - timedelta(days=3))
    state = json.loads(mailboxes.get(env.conn, b)["imap_state"])
    assert state["INBOX"] == {"uidvalidity": "7", "last_uid": 5}
    # second pass: UID search; a server may return the last message (5) again, which must be ignored
    _mail_row(env.conn, a, b, "<w2@example.com>")
    server.add("INBOX", 6, "<w2@example.com>")
    server.calls.clear()
    env.worker._imap_pass(NOW, force=True)
    search = [c for c in server.calls if c[0] == "SEARCH" and c[1] == "INBOX"][0]
    assert search[3:] == ("UID", "6:*")
    assert _rows(env.conn)[0]["folder"] == "inbox"
    assert json.loads(mailboxes.get(env.conn, b)["imap_state"])["INBOX"]["last_uid"] == 6
    # nothing new: the server still reports 6, which is filtered out
    server.calls.clear()
    env.worker._imap_pass(NOW, force=True)
    assert not [c for c in server.calls if c[0] in ("FETCH", "STORE")]


def test_uidvalidity_change_restarts_with_since(env):
    _mb(env.conn, 1)
    _mb(env.conn, 2)
    server = _imap_for(2)
    server.add("INBOX", 5, "<x@real.com>")
    env.worker._imap_pass(NOW, force=True)
    server.folders["INBOX"]["validity"] = 99
    server.calls.clear()
    env.worker._imap_pass(NOW, force=True)
    assert [c for c in server.calls if c[0] == "SEARCH" and c[1] == "INBOX"][0][3] == "SINCE"


def test_reply_recorded_without_double_re(env):
    a, b = _mb(env.conn, 1), _mb(env.conn, 2)
    _mail_row(env.conn, a, b, "<w1@example.com>", subject="Re: Plan")
    server = _imap_for(2)
    server.add("INBOX", 3, "<w1@example.com>", subject="Re: Plan")
    env.worker.rng.random = lambda: 0.0  # always reply (and flag)
    env.worker._imap_pass(NOW, force=True)
    assert len(env.sent) == 1
    s = env.sent[0]
    assert s["to"] == "m1@example.com" and s["subject"] == "Re: Plan"
    assert s["in_reply_to"] == "<w1@example.com>"
    rows = _rows(env.conn)
    assert len(rows) == 2 and rows[1]["from_mb"] == b and rows[1]["to_mb"] == a
    assert rows[1]["in_reply_to"] == "<w1@example.com>" and rows[1]["message_id"] == s["message_id"]
    assert rows[0]["replied_at"]


def test_reply_adds_re_once(env):
    a, b = _mb(env.conn, 1), _mb(env.conn, 2)
    _mail_row(env.conn, a, b, "<w1@example.com>", subject="Plan")
    _imap_for(2).add("INBOX", 3, "<w1@example.com>")
    env.worker.rng.random = lambda: 0.0
    env.worker._imap_pass(NOW, force=True)
    assert env.sent[0]["subject"] == "Re: Plan"


def test_reply_skipped_at_night_and_deep_thread_and_no_room(env):
    a, b = _mb(env.conn, 1), _mb(env.conn, 2)
    server = _imap_for(2)
    env.worker.rng.random = lambda: 0.0
    _mail_row(env.conn, a, b, "<w1@example.com>")
    server.add("INBOX", 3, "<w1@example.com>")
    env.worker._imap_pass(NOW.replace(hour=22), force=True)  # reading works at night, replying does not
    assert env.sent == [] and _rows(env.conn)[0]["folder"] == "inbox"
    # a mail that is already the 2nd reply in its thread gets no reply
    _mail_row(env.conn, a, b, "<r0@example.com>")
    _mail_row(env.conn, b, a, "<r1@example.com>", in_reply_to="<r0@example.com>")
    _mail_row(env.conn, a, b, "<r2@example.com>", in_reply_to="<r1@example.com>")
    server.add("INBOX", 4, "<r2@example.com>")
    env.worker._imap_pass(NOW, force=True)
    assert env.sent == []
    # no room today: b already sent its 3
    _mail_row(env.conn, a, b, "<w9@example.com>")
    for i in range(3):
        _mail_row(env.conn, b, a, f"<fill{i}@example.com>")
    server.add("INBOX", 5, "<w9@example.com>")
    env.worker._imap_pass(NOW, force=True)
    assert env.sent == []


def test_imap_error_sets_status_and_thread_survives(env):
    _mb(env.conn, 1)
    b = _mb(env.conn, 2)
    _imap_for(2).fail_login = True
    env.worker._handle("check_now", None)
    status = mailboxes.get(env.conn, b)["imap_status"]
    assert status.startswith("IMAP problem: LOGIN failed") and "user name or password" in status
    assert "secretpw" not in status


def test_imap_runs_every_15_minutes_only(env):
    _mb(env.conn, 1)
    _mb(env.conn, 2)
    _imap_for(2)
    env.worker._tick(NOW)
    n = len(FakeImap.instances)
    assert n == 2  # both mailboxes once
    env.worker._tick(NOW + timedelta(minutes=5))
    assert len(FakeImap.instances) == n
    env.worker._tick(NOW + timedelta(minutes=16))
    assert len(FakeImap.instances) == n + 2


def test_junk_folder_finding():
    assert mailwork._find_junk([("INBOX", ""), ("Bulk Mail", ""), ("Spam", "")]) == "Spam"
    assert mailwork._find_junk([("INBOX", ""), ("Weird", "\\HasNoChildren \\Junk")]) == "Weird"
    assert mailwork._find_junk([("INBOX", "")]) == ""


# ------------------------------------------------------------------------------------------------ test command
def test_test_command_result(env):
    a = _mb(env.conn, 1)
    _imap_for(1)
    env.worker._handle("test", a)
    assert env.sent[-1]["subject"] == "Reachout test email" and env.sent[-1]["to"] == "me@example.com"
    result = env.worker.snapshot()["last_test"]
    assert "m1@example.com" in result and "sent to me@example.com" in result and "IMAP) works" in result
    assert _rows(env.conn) == []


def test_test_command_outside_window_and_failures(env):
    a = _mb(env.conn, 1)
    _imap_for(1).fail_login = True
    env.settings.update({"sending_enabled": False})
    env.worker._handle("test", a)
    result = env.worker.snapshot()["last_test"]
    assert "sent to me@example.com" in result and "failed" in result and "secretpw" not in result
    env.settings.update({"test_email": ""})
    env.sent.clear()
    env.worker._handle("test", a)
    assert env.sent == [] and "My own email address" in env.worker.snapshot()["last_test"]


# ------------------------------------------------------------------------------------------------ stats
def test_mailbox_stats(env):
    a, b = _mb(env.conn, 1), _mb(env.conn, 2)
    stats = mailwork.mailbox_stats(env.conn, NOW)
    assert stats[a]["spam_rate_7d"] is None and stats[a]["next_warmup"] == ""
    assert stats[a]["warmup_cap"] == 3 and stats[a]["day"] == 41 and stats[a]["outreach_today"] == 0
    assert stats[b]["outreach_cap"] == 0  # partner
    assert re.match(r"\d{4}-\d\d-\d\d$", stats[a]["outreach_from"])
    for i in range(6):
        row = _mail_row(env.conn, a, b, f"<s{i}@example.com>")
        env.conn.execute("UPDATE warmup_mails SET seen_at = ?, folder = ? WHERE id = ?",
                         (config.iso(NOW - timedelta(days=1)), "spam" if i < 2 else "inbox", row))
    old = _mail_row(env.conn, a, b, "<old@example.com>")
    env.conn.execute("UPDATE warmup_mails SET seen_at = ?, folder = 'spam' WHERE id = ?",
                     (config.iso(NOW - timedelta(days=9)), old))
    env.conn.commit()
    stats = mailwork.mailbox_stats(env.conn, NOW)
    assert stats[a]["spam_rate_7d"] == pytest.approx(2 / 6)
    assert stats[a]["warmup_today"] == 7
    env.worker.next_due[a] = NOW + timedelta(minutes=20)
    assert mailwork.mailbox_stats(env.conn, NOW, env.worker)[a]["next_warmup"] == config.iso(NOW + timedelta(minutes=20))


# ------------------------------------------------------------------------------------------------ review fixes
def test_failed_copy_keeps_the_spam_original_and_is_not_rescued(env):
    a, b = _mb(env.conn, 1), _mb(env.conn, 2)
    _mail_row(env.conn, a, b, "<w1@example.com>")
    server = _imap_for(2)
    server.add("Junk", 4, "<w1@example.com>")
    plain = server.uid

    def uid(cmd, *args):
        if cmd == "MOVE":
            server.calls.append((cmd, server.current) + args)
            return "NO", [b"quota"]
        return plain(cmd, *args)

    server.uid = uid
    env.worker.rng.random = lambda: 0.99
    env.worker._imap_pass(NOW, force=True)
    assert 4 in server.folders["Junk"]["msgs"]
    assert _rows(env.conn)[0]["rescued"] == 0


def test_capabilities_are_refreshed_after_login(env):
    _mb(env.conn, 1), _mb(env.conn, 2)
    server = _imap_for(2, caps=("IMAP4REV1",))
    asked: list[bool] = []
    server.capability = lambda: (asked.append(True), setattr(server, "capabilities", ("IMAP4REV1", "MOVE")))
    env.worker._imap_pass(NOW, force=True)
    assert asked


def test_a_crash_midway_does_not_skip_the_unprocessed_mail(env):
    a, b = _mb(env.conn, 1), _mb(env.conn, 2)
    _mail_row(env.conn, a, b, "<w1@example.com>")
    _mail_row(env.conn, a, b, "<w2@example.com>")
    server = _imap_for(2)
    server.add("INBOX", 5, "<w1@example.com>")
    server.add("INBOX", 6, "<w2@example.com>")
    plain = server.uid

    def uid(cmd, *args):
        if cmd == "STORE" and args[0] == "6":
            raise OSError("connection lost")
        return plain(cmd, *args)

    server.uid = uid
    env.worker.rng.random = lambda: 0.99
    env.worker._imap_pass(NOW, force=True)
    assert json.loads(mailboxes.get(env.conn, b)["imap_state"])["INBOX"]["last_uid"] == 5
    server.uid = plain
    env.worker._imap_pass(NOW, force=True)
    assert [r["folder"] for r in _rows(env.conn)] == ["inbox", "inbox"]


def test_empty_first_look_remembers_the_real_end_of_the_folder(env):
    _mb(env.conn, 1)
    b = _mb(env.conn, 2)
    server = _imap_for(2)
    server.add("INBOX", 40, "<old@real.com>")
    plain = server.uid
    server.uid = lambda cmd, *args: ("OK", [b""]) if cmd == "SEARCH" and args[1] == "SINCE" else plain(cmd, *args)
    env.worker._imap_pass(NOW, force=True)
    assert json.loads(mailboxes.get(env.conn, b)["imap_state"])["INBOX"]["last_uid"] == 40


def test_paused_mailbox_is_not_checked_on_schedule(env):
    _mb(env.conn, 1)
    mailboxes.set_state(env.conn, _mb(env.conn, 2), paused_reason="login refused")
    paused = _imap_for(2)
    env.worker._imap_pass(NOW)
    assert paused not in FakeImap.instances
    env.worker._imap_pass(NOW, force=True)
    assert paused in FakeImap.instances


def test_unexpected_send_error_does_not_repeat_every_tick(env, monkeypatch):
    _mb(env.conn, 1), _mb(env.conn, 3)
    calls: list[int] = []

    def bad(*args, **kwargs):
        calls.append(1)
        raise ValueError("bad header")

    monkeypatch.setattr(mailwork.mailer, "send_mail", bad)
    env.worker._tick(NOW)
    env.worker._tick(NOW + timedelta(hours=2))
    first = len(calls)
    env.worker._tick(NOW + timedelta(hours=2, seconds=30))
    assert len(calls) == first  # rescheduled, not retried at once
    assert _rows(env.conn) == []  # no row left behind to eat the daily cap


def test_login_hints_name_the_real_cause():
    from reachout.mailwork import login_hint
    assert "switch on IMAP" in login_hint("[ALERT] You are yet to enable IMAP for your account")
    assert "app password" in login_hint("[AUTHENTICATIONFAILED] Invalid credentials(Failure)")
    assert "app password" in login_hint("SMTP login refused: 535")


def test_domain_hint_warns_when_the_domain_cannot_receive_mail(monkeypatch):
    import types, sys
    from reachout import mailwork

    class NoAnswer(Exception):
        pass

    class MX:
        def __init__(self, host): self.exchange = host

    def resolve(domain, kind, lifetime=0):
        if domain == "new.shop":
            raise NoAnswer()
        return [MX("mx.zoho.in.")]
    fake = types.ModuleType("dns.resolver"); fake.resolve = resolve
    monkeypatch.setitem(sys.modules, "dns", types.ModuleType("dns")); monkeypatch.setitem(sys.modules, "dns.resolver", fake)
    sys.modules["dns"].resolver = fake
    assert "no email (MX) records" in mailwork.domain_hint("me@new.shop", "smtp.zoho.in")
    assert mailwork.domain_hint("me@ok.store", "smtp.zoho.in") == ""
    assert "Zoho" in mailwork.domain_hint("me@ok.store", "smtp.gmail.com")


def test_no_warmup_to_a_mailbox_whose_inbox_check_fails(env):
    a = _mb(env.conn, 1)
    b = _mb(env.conn, 2)
    _imap_for(2).fail_login = True  # e.g. a new domain without mail records, or a wrong password
    _run_ticks(env, NOW, 30)
    assert all(s["to"] != "m2@example.com" for s in env.sent)


def test_test_result_flags_a_user_name_that_is_not_the_from_address(env, monkeypatch):
    monkeypatch.setattr(mailwork, "domain_hint", lambda *a, **k: "")
    b = _mb(env.conn, 1, smtp_user="old@other.shop")
    env.worker._handle("test", b)
    assert "the user name is old@other.shop but the From address is m1@example.com" in env.worker.snapshot()["last_test"]


# ------------------------------------------------------------------------------------------------ inbox reading optional
def test_no_imap_connection_when_off_and_status_untouched(env):
    a = _mb(env.conn, 1, imap_enabled=0)
    env.conn.execute("UPDATE mailboxes SET imap_status = 'kept' WHERE id = ?", (a,))
    env.conn.commit()
    env.worker._imap_pass(NOW, force=True)
    assert FakeImap.instances == [] and mailboxes.get(env.conn, a)["imap_status"] == "kept"


def test_warmup_only_to_imap_enabled_ok_recipients(env, monkeypatch):
    a = _mb(env.conn, 1, imap_enabled=0)
    b = _mb(env.conn, 2, imap_enabled=0)
    c = _mb(env.conn, 3, imap_enabled=1)
    d = _mb(env.conn, 4, imap_enabled=1)
    env.conn.execute("UPDATE mailboxes SET imap_status = 'ok, checked 11:00' WHERE id IN (?, ?, ?)", (a, b, c))
    env.conn.commit()  # d is on but has no ok check yet; a and b are ok-looking but off
    monkeypatch.setattr(mailwork.MailWorker, "_imap_pass", lambda self, *x, **k: None)  # keep the statuses above
    _run_ticks(env, NOW.replace(hour=10, minute=1))
    rows = _rows(env.conn)
    assert rows and {r["to_mb"] for r in rows} == {c}
    assert d not in {r["to_mb"] for r in rows}


def test_no_imap_sender_can_warm_up_a_gmail_partner(env):
    a = _mb(env.conn, 1, imap_enabled=0)
    g = _mb(env.conn, 2, imap_enabled=1, smtp_host="smtp.gmail.com", imap_host="imap.gmail.com")
    _run_ticks(env, NOW.replace(hour=10, minute=1))
    rows = _rows(env.conn)
    assert rows and all(r["from_mb"] == a and r["to_mb"] == g for r in rows)
    assert env.sent and all(m["to"] == "m2@example.com" for m in env.sent)
    assert [i for i in FakeImap.instances] and mailboxes.get(env.conn, a)["imap_status"] == ""


def test_test_says_inbox_reading_is_off(env):
    a = _mb(env.conn, 1, imap_enabled=0)
    env.worker._handle("test", a)
    result = env.worker.snapshot()["last_test"]
    assert "sent to me@example.com" in result and "inbox reading is off for this mailbox (not needed for sending)" in result
    assert FakeImap.instances == [] and "IMAP) works" not in result


def test_warmup_possible_and_imap_enabled_stats(env):
    a, b = _mb(env.conn, 1, imap_enabled=0), _mb(env.conn, 2, imap_enabled=0)
    stats = mailwork.mailbox_stats(env.conn, NOW, env.worker)
    assert stats[a]["imap_enabled"] is False and stats[a]["warmup_possible"] is False
    env.conn.execute("UPDATE mailboxes SET imap_enabled = 1, imap_status = 'ok, checked 11:00' WHERE id = ?", (b,))
    env.conn.commit()
    stats = mailwork.mailbox_stats(env.conn, NOW, env.worker)
    assert stats[a]["warmup_possible"] is True and stats[b]["warmup_possible"] is False and stats[b]["imap_enabled"] is True


# ------------------------------------------------------------------------------------------------ manual warm-up (list)
@pytest.fixture
def manual(env, monkeypatch):
    env.settings.update({"warmup": {"manual": True}})
    monkeypatch.setattr(mailwork, "domain_hint", lambda *a, **k: "")
    return env


def _contact(env, email: str, name: str = "") -> int:
    return warmup_list.add(env.conn, email, name)


def _lead(conn, email: str, extra: str | None = None) -> int:
    now = config.iso()
    cur = conn.execute("INSERT INTO leads (source, name, stage, email, extra, created_at, updated_at) "
                       "VALUES ('t', 'Lead', 'ready', ?, ?, ?, ?)", (email, extra, now, now))
    conn.commit()
    return int(cur.lastrowid or 0)


def test_manual_mailboxes_with_inbox_reading_off_mail_each_other(manual):
    a, b = _mb(manual.conn, 1, imap_enabled=0), _mb(manual.conn, 2, imap_enabled=0)
    _run_ticks(manual, NOW.replace(hour=10, minute=1))
    rows = _rows(manual.conn)
    assert rows and {(r["from_mb"], r["to_mb"]) for r in rows} <= {(a, b), (b, a)}
    assert all(r["to_email"] in ("m1@example.com", "m2@example.com") for r in rows)


def test_manual_off_means_no_mail_to_list_or_imap_off_boxes(env, monkeypatch):
    monkeypatch.setattr(mailwork, "domain_hint", lambda *a, **k: "")
    a = _mb(env.conn, 1, imap_enabled=0)
    _mb(env.conn, 2, imap_enabled=0)
    _contact(env, "me@gmail.com")
    assert env.settings.load()["warmup"]["manual"] is False
    _run_ticks(env, NOW.replace(hour=10, minute=1))
    assert env.sent == [] and _rows(env.conn) == []
    assert mailwork.mailbox_stats(env.conn, NOW, env.worker)[a]["warmup_possible"] is False


def test_list_only_one_mailbox_sends_to_the_list(manual):
    a = _mb(manual.conn, 1, imap_enabled=0)
    c = _contact(manual, "Mine@Gmail.com", "Sam Doe")
    _run_ticks(manual, NOW.replace(hour=10, minute=1))
    rows = _rows(manual.conn)
    assert len(rows) == 3  # the daily cap of 3
    assert all(r["to_mb"] == 0 and r["to_contact"] == c and r["to_email"] == "mine@gmail.com" and r["from_mb"] == a
               for r in rows)
    assert {m["to"] for m in manual.sent} == {"mine@gmail.com"}
    assert mailwork.mailbox_stats(manual.conn, NOW, manual.worker)[a]["warmup_possible"] is True


def test_about_half_go_to_the_list_and_only_to_valid_recipients(manual):
    _mb(manual.conn, 1, imap_enabled=0, warmup_daily_max=40)
    _mb(manual.conn, 2, imap_enabled=0, warmup_daily_max=40)
    _contact(manual, "x@gmail.com")
    _contact(manual, "y@outlook.com")
    off = _contact(manual, "z@gmail.com")
    warmup_list.set_enabled(manual.conn, off, False)
    manual.settings.update({"window": {"days": [0, 1, 2, 3, 4, 5, 6], "start": "00:00", "end": "23:59"}})
    _run_ticks(manual, NOW.replace(hour=0, minute=1), 96)
    to_list = [m for m in manual.sent if m["to"].endswith(("gmail.com", "outlook.com"))]
    assert len(manual.sent) > 10 and 0.25 < len(to_list) / len(manual.sent) < 0.75
    assert {m["to"] for m in manual.sent} <= {"x@gmail.com", "y@outlook.com", "m1@example.com", "m2@example.com"}


def test_last_moment_check_skips_a_list_address_that_became_a_lead(manual):
    a = _mb(manual.conn, 1, imap_enabled=0)
    c = _contact(manual, "friend@gmail.com")
    _lead(manual.conn, "", json.dumps({"emails": ["Friend@Gmail.com", "other@x.com"]}))
    mb = mailboxes.get(manual.conn, a)
    contact = {"contact_id": c, "email": "friend@gmail.com", "name": ""}
    assert not mailwork._send_warmup(manual.conn, manual.settings.load(), mb, contact, "S", "B", NOW)
    assert manual.sent == [] and _rows(manual.conn) == []
    assert "NOT sent" in manual.conn.execute("SELECT msg FROM log ORDER BY id DESC").fetchone()[0]
    _run_ticks(manual, NOW.replace(hour=10, minute=1))
    assert manual.sent == []  # the only possible recipient is that address


def test_last_moment_check_dnc_disabled_and_removed(manual):
    a = _mb(manual.conn, 1, imap_enabled=0)
    mb = mailboxes.get(manual.conn, a)
    c = _contact(manual, "friend@gmail.com")
    contact = {"contact_id": c, "email": "friend@gmail.com", "name": ""}
    manual.conn.execute("INSERT INTO dnc (kind, value, reason, at) VALUES ('email', 'friend@gmail.com', 'x', ?)",
                        (config.iso(),))
    manual.conn.commit()
    assert not mailwork._send_warmup(manual.conn, manual.settings.load(), mb, contact, "S", "B", NOW)
    manual.conn.execute("DELETE FROM dnc")
    warmup_list.set_enabled(manual.conn, c, False)
    assert not mailwork._send_warmup(manual.conn, manual.settings.load(), mb, contact, "S", "B", NOW)
    warmup_list.set_enabled(manual.conn, c, True)
    assert mailwork._send_warmup(manual.conn, manual.settings.load(), mb, contact, "S", "B", NOW)
    assert [m["to"] for m in manual.sent] == ["friend@gmail.com"]
    stranger = {"contact_id": 999, "email": "stranger@gmail.com", "name": ""}
    assert not mailwork._send_warmup(manual.conn, manual.settings.load(), mb, stranger, "S", "B", NOW)


def test_list_mail_failure_removes_the_row(manual, monkeypatch):
    a = _mb(manual.conn, 1, imap_enabled=0)
    c = _contact(manual, "friend@gmail.com")

    def boom(*a_, **kw):
        raise mailer.MailNotSent("no")

    monkeypatch.setattr(mailwork.mailer, "send_mail", boom)
    assert not mailwork._send_warmup(manual.conn, manual.settings.load(), mailboxes.get(manual.conn, a),
                                     {"contact_id": c, "email": "friend@gmail.com", "name": ""}, "S", "B", NOW)
    assert _rows(manual.conn) == []


def test_manual_still_needs_window_and_sending_on(manual):
    _mb(manual.conn, 1, imap_enabled=0)
    _contact(manual, "friend@gmail.com")
    _run_ticks(manual, NOW.replace(hour=19), 10)
    manual.settings.update({"sending_enabled": False})
    _run_ticks(manual, NOW, 10)
    assert manual.sent == []


def test_manual_imap_on_but_failing_mailbox_is_not_a_recipient(manual):
    _mb(manual.conn, 1, imap_enabled=0)
    _mb(manual.conn, 2, imap_enabled=1)
    _imap_for(2).fail_login = True
    _run_ticks(manual, NOW.replace(hour=10, minute=1), 30)
    assert all(s["to"] != "m2@example.com" for s in manual.sent)


def test_replies_never_go_to_list_mails(manual):
    a, b = _mb(manual.conn, 1), _mb(manual.conn, 2)
    c = _contact(manual, "friend@gmail.com")
    manual.conn.execute("INSERT INTO warmup_mails (from_mb, to_mb, message_id, subject, sent_at, to_contact, to_email) "
                        "VALUES (?, 0, '<l@x>', 'Hi', ?, ?, 'friend@gmail.com')", (a, config.iso(NOW), c))
    manual.conn.commit()
    manual.worker._imap_pass(NOW, force=True)
    assert manual.sent == []
    assert manual.conn.execute("SELECT seen_at FROM warmup_mails").fetchone()[0] is None


def test_warmup_today_lists_mails_with_names_and_limit(manual):
    a, b = _mb(manual.conn, 1), _mb(manual.conn, 2)
    c = _contact(manual, "friend@gmail.com")
    manual.conn.execute("INSERT INTO warmup_mails (from_mb, to_mb, message_id, subject, sent_at, to_contact, to_email) "
                        "VALUES (?, 0, '<1@x>', 'To list', ?, ?, 'friend@gmail.com')", (a, config.iso(NOW), c))
    manual.conn.execute("INSERT INTO warmup_mails (from_mb, to_mb, message_id, subject, sent_at) VALUES (?, ?, '<2@x>', "
                        "'To box', ?)", (b, a, config.iso(NOW + timedelta(minutes=5))))
    manual.conn.execute("INSERT INTO warmup_mails (from_mb, to_mb, message_id, subject, sent_at) VALUES (?, ?, '<3@x>', "
                        "'Old', ?)", (b, a, config.iso(NOW - timedelta(days=1))))
    manual.conn.commit()
    today = mailwork.warmup_today(manual.conn, NOW)
    assert today == [{"time": "12:05", "from": "m2@example.com", "to": "m1@example.com", "subject": "To box"},
                     {"time": "12:00", "from": "m1@example.com", "to": "friend@gmail.com", "subject": "To list"}]
    assert len(mailwork.warmup_today(manual.conn, NOW, limit=1)) == 1


def test_a_full_simulated_day_only_reaches_mailboxes_and_list_and_keeps_caps(manual):
    ids = [_mb(manual.conn, n, imap_enabled=n % 2, warmup_daily_max=6) for n in (1, 2, 3)]
    for i in range(8):
        _contact(manual, f"friend{i}@gmail.com")
    _lead(manual.conn, "owner@shop.in", json.dumps({"emails": ["info@shop.in"]}))
    manual.settings.update({"window": {"days": [0, 1, 2, 3, 4, 5, 6], "start": "09:00", "end": "20:00"}})
    start = NOW.replace(hour=8, minute=30)
    for i in range(60):  # a fake clock: every 15 minutes from 08:30 to 23:15
        manual.worker._tick(start + timedelta(minutes=15 * i))
    allowed = {f"m{n}@example.com" for n in (1, 2, 3)} | {f"friend{i}@gmail.com" for i in range(8)}
    assert manual.sent and {m["to"] for m in manual.sent} <= allowed
    for mb in ids:
        assert 0 < mailboxes.warmup_sent_today(manual.conn, mb, NOW) <= 6
    assert all("09:00" <= r["sent_at"][11:16] < "20:00" for r in _rows(manual.conn))
    assert len(mailwork.warmup_today(manual.conn, NOW, limit=500)) == len(manual.sent)


def test_list_address_refused_by_server_is_switched_off(manual, monkeypatch):
    import smtplib
    a = _mb(manual.conn, 1, imap_enabled=0)
    c = _contact(manual, "typo@gmail.com")

    def refused(*a_, **kw):
        try:
            raise smtplib.SMTPRecipientsRefused({"typo@gmail.com": (550, b"no such user")})
        except smtplib.SMTPRecipientsRefused as exc:
            raise mailer.MailNotSent("refused") from exc

    monkeypatch.setattr(mailwork.mailer, "send_mail", refused)
    assert not mailwork._send_warmup(manual.conn, manual.settings.load(), mailboxes.get(manual.conn, a),
                                     {"contact_id": c, "email": "typo@gmail.com", "name": ""}, "S", "B", NOW)
    row = manual.conn.execute("SELECT enabled, note FROM warmup_contacts WHERE id = ?", (c,)).fetchone()
    assert row["enabled"] == 0 and row["note"]


# ------------------------------------------------------------------------------------------------ "send a warm-up mail now"
def test_warmup_now_one_mail_per_mailbox_any_time_any_switch(env):
    env.settings.update({"sending_enabled": False, "warmup": {"manual": False}})
    a, b = _mb(env.conn, 1, imap_enabled=0), _mb(env.conn, 2, imap_enabled=0)
    night = NOW.replace(hour=3)
    lines = env.worker._warmup_now(night)
    assert len(env.sent) == 2 and len(_rows(env.conn)) == 2
    assert {r["from_mb"] for r in _rows(env.conn)} == {a, b}
    assert all(line.endswith(": sent") for line in lines)
    assert env.worker.snapshot()["last_test"].startswith("Warm-up now: m1@example.com -> ")


def test_warmup_now_via_command_queue(env):
    _mb(env.conn, 1)
    _mb(env.conn, 2)
    env.worker._handle("warmup_now", None)
    assert len(_rows(env.conn)) >= 2


def test_warmup_now_limit_used_up_paused_and_switched_off(env):
    a, b = _mb(env.conn, 1), _mb(env.conn, 2)
    c, d = _mb(env.conn, 3), _mb(env.conn, 4)
    mailboxes.set_state(env.conn, c, paused_reason="paused by you")
    mailboxes.set_state(env.conn, d, enabled=False)
    for i in range(3):
        _mail_row(env.conn, a, b, f"<x{i}@e>")
    lines = env.worker._warmup_now(NOW)
    assert "m1@example.com: today's warm-up limit is used up" in lines
    assert [r["from_mb"] for r in _rows(env.conn)].count(a) == 3
    assert not any(s["smtp"]["from_email"] in ("m3@example.com", "m4@example.com") or
                   s["to"] in ("m3@example.com", "m4@example.com") for s in env.sent)
    assert len(env.sent) == 1 and env.sent[0]["smtp"]["from_email"] == "m2@example.com"


def test_warmup_now_single_mailbox_no_list_and_no_mailbox(env):
    assert env.worker._warmup_now(NOW) == ["No mailbox is switched on."]
    _mb(env.conn, 1)
    lines = env.worker._warmup_now(NOW)
    assert env.sent == [] and "no address to send to" in lines[0]


def test_warmup_now_never_mails_a_lead(env, monkeypatch):
    monkeypatch.setattr(mailwork, "domain_hint", lambda *a, **k: "")
    _mb(env.conn, 1)
    cid = warmup_list.add(env.conn, "friend@gmail.test", "Friend")
    assert cid
    now = config.iso()
    env.conn.execute("INSERT INTO leads (source, name, stage, email, created_at, updated_at) "
                     "VALUES ('t', 'Lead', 'ready', 'friend@gmail.test', ?, ?)", (now, now))
    env.conn.commit()
    lines = env.worker._warmup_now(NOW)
    assert env.sent == [] and _rows(env.conn) == []
    assert lines == ["m1@example.com -> friend@gmail.test: NOT sent - see the log"]


def test_warmup_now_pushes_the_automatic_time_back(env):
    a = _mb(env.conn, 1)
    _mb(env.conn, 2)
    env.worker.next_due[a] = NOW + timedelta(minutes=1)
    env.worker._warmup_now(NOW)
    assert env.worker.next_due[a] >= NOW + timedelta(seconds=mailwork.MIN_GAP_S)
    later = NOW + timedelta(hours=3)
    env.worker.next_due[a] = later
    env.worker._warmup_now(NOW + timedelta(seconds=1))
    assert env.worker.next_due[a] == later
