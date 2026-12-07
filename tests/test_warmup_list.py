"""The warm-up list: refusals, bulk add, search, safety rule. No network (the MX check is replaced)."""

import json
import sqlite3
import time
from pathlib import Path

import pytest

from reachout import config, mailboxes, mailwork, store, warmup_list
from reachout.warmup_list import ListError


@pytest.fixture
def conn(tmp_path: Path, monkeypatch):
    store.init(tmp_path / "r.db")
    monkeypatch.setattr(mailwork, "domain_hint",
                        lambda email, host="": "no email (MX) records" if email.endswith("@nomx.org") else "")
    c = store.connect(tmp_path / "r.db")
    yield c
    c.close()


def _lead(conn, email: str, extra=None) -> None:
    now = config.iso()
    conn.execute("INSERT INTO leads (source, name, stage, email, extra, created_at, updated_at) "
                 "VALUES ('t', 'Lead', 'ready', ?, ?, ?, ?)", (email, extra, now, now))
    conn.commit()


def _mailbox(conn, email: str) -> None:
    mailboxes.save(conn, {"label": "M", "from_email": email, "smtp_host": "smtp.x.com", "smtp_password": "p",
                          "warmup_start": "2026-01-01"})


def test_add_and_list(conn):
    cid = warmup_list.add(conn, " Me@Gmail.com ", "Me Myself")
    out = warmup_list.list_all(conn)
    assert out["total"] == 1 and out["rows"] == [{"id": cid, "email": "me@gmail.com", "name": "Me Myself",
                                                  "enabled": 1, "sent_7d": 0}]


@pytest.mark.parametrize("bad, words", [
    ("nonsense", "not a valid"),
    ("a@b", "not a valid"),
    ("x@nomx.org", "no email"),
])
def test_refusals_plain(conn, bad, words):
    with pytest.raises(ListError, match=words):
        warmup_list.add(conn, bad)


def test_refuses_duplicate_mailbox_lead_dnc(conn):
    warmup_list.add(conn, "me@gmail.com")
    with pytest.raises(ListError, match="already on the list"):
        warmup_list.add(conn, "ME@gmail.com")
    _mailbox(conn, "Box@Yae.store")
    with pytest.raises(ListError, match="your own sending mailboxes"):
        warmup_list.add(conn, "box@yae.store")
    _lead(conn, "Owner@Shop.in", json.dumps({"emails": ["Info@Shop.in; sales@shop.in"], "x": 1}))
    for e in ("owner@shop.in", "INFO@shop.in", "sales@shop.in"):
        with pytest.raises(ListError, match="belongs to a lead"):
            warmup_list.add(conn, e)
    conn.execute("INSERT INTO dnc (kind, value, reason, at) VALUES ('email', 'no@x.com', '', ?)", (config.iso(),))
    conn.commit()
    with pytest.raises(ListError, match="Do-Not-Contact"):
        warmup_list.add(conn, "No@x.com")
    assert warmup_list.list_all(conn)["total"] == 1


def test_a_lookalike_address_is_not_a_lead(conn):
    _lead(conn, "", json.dumps({"emails": ["bigger@shop.in"]}))
    assert warmup_list.add(conn, "ger@shop.in")


def test_add_many_mixed_separators_names_and_refusals(conn):
    _lead(conn, "lead@shop.in")
    text = ('a@gmail.com, b@gmail.com;c@gmail.com\nJane Doe <d@gmail.com>\n"Bob, B" <e@gmail.com>  f@gmail.com '
            "lead@shop.in  bad  x@nomx.org a@gmail.com")
    out = warmup_list.add_many(conn, text)
    assert out["added"] == 6
    reasons = {r["email"]: r["reason"] for r in out["refused"]}
    assert set(reasons) == {"lead@shop.in", "bad", "x@nomx.org", "a@gmail.com"}
    assert "lead" in reasons["lead@shop.in"] and "already" in reasons["a@gmail.com"]
    names = {r["email"]: r["name"] for r in warmup_list.list_all(conn)["rows"]}
    assert names["d@gmail.com"] == "Jane Doe" and names["e@gmail.com"] == "Bob, B" and names["a@gmail.com"] == ""


def test_500_addresses_are_quick_and_unlimited(conn, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(mailwork, "domain_hint", lambda email, host="": calls.append(email) or "")
    text = "\n".join(f"user{i}@gmail.com" for i in range(500))
    t = time.time()
    out = warmup_list.add_many(conn, text)
    assert out == {"added": 500, "refused": []}
    assert time.time() - t < 10
    assert len(calls) == 1  # one MX lookup per domain per call
    assert warmup_list.list_all(conn)["total"] == 500


def test_search_paging_and_counts(conn):
    warmup_list.add_many(conn, "\n".join(f"u{i:03d}@gmail.com" for i in range(120)) + "\nzed@outlook.com")
    page = warmup_list.list_all(conn, limit=100)
    assert page["total"] == 121 and len(page["rows"]) == 100
    assert len(warmup_list.list_all(conn, limit=100, offset=100)["rows"]) == 21
    found = warmup_list.list_all(conn, search="OUTLOOK")
    assert found["total"] == 1 and found["rows"][0]["email"] == "zed@outlook.com"
    cid = found["rows"][0]["id"]
    conn.execute("INSERT INTO warmup_mails (from_mb, to_mb, message_id, sent_at, to_contact, to_email) "
                 "VALUES (1, 0, '<a>', ?, ?, 'zed@outlook.com')", (config.iso(), cid))
    conn.commit()
    assert warmup_list.list_all(conn, search="zed")["rows"][0]["sent_7d"] == 1


def test_enable_disable_delete_and_safe_recipient(conn):
    cid = warmup_list.add(conn, "me@gmail.com")
    _mailbox(conn, "box@yae.store")
    assert warmup_list.is_safe_recipient(conn, "ME@gmail.com") and warmup_list.is_safe_recipient(conn, "box@yae.store")
    assert not warmup_list.is_safe_recipient(conn, "stranger@gmail.com") and not warmup_list.is_safe_recipient(conn, "")
    warmup_list.set_enabled(conn, cid, False)
    assert not warmup_list.is_safe_recipient(conn, "me@gmail.com")
    assert warmup_list.list_all(conn)["rows"][0]["enabled"] == 0
    warmup_list.set_enabled(conn, cid, True)
    _lead(conn, "ME@gmail.com")
    assert not warmup_list.is_safe_recipient(conn, "me@gmail.com")  # became a lead later
    warmup_list.delete(conn, cid)
    assert warmup_list.list_all(conn)["total"] == 0


def test_old_database_gets_the_new_columns(tmp_path):
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE warmup_mails (id INTEGER PRIMARY KEY, from_mb INTEGER NOT NULL, to_mb INTEGER NOT NULL, "
              "message_id TEXT NOT NULL, subject TEXT NOT NULL DEFAULT '', in_reply_to TEXT NOT NULL DEFAULT '', "
              "sent_at TEXT NOT NULL, seen_at TEXT, folder TEXT NOT NULL DEFAULT '', rescued INTEGER NOT NULL DEFAULT 0, "
              "replied_at TEXT)")
    c.commit()
    c.close()
    store.init(path)
    store.init(path)  # twice: harmless
    c = store.connect(path)
    cols = {r[1] for r in c.execute("PRAGMA table_info(warmup_mails)")}
    assert {"to_contact", "to_email"} <= cols
    assert c.execute("SELECT COUNT(*) FROM warmup_contacts").fetchone()[0] == 0
    c.close()


def test_default_setting():
    assert config.DEFAULTS["warmup"] == {"manual": True}


def test_mx_lookups_happen_before_any_insert(conn, monkeypatch):
    seen = []

    def hint(email, host=""):
        seen.append(conn.in_transaction)
        return ""

    monkeypatch.setattr(mailwork, "domain_hint", hint)
    out = warmup_list.add_many(conn, "a@one.com b@two.com c@one.com")
    assert out["added"] == 3 and seen == [False, False]


def test_lead_address_anywhere_in_the_export_and_dnc_domains_are_refused(tmp_path, monkeypatch):
    import json as _json
    from reachout import store, warmup_list
    store.init(tmp_path / "r.db")
    conn = store.connect(tmp_path / "r.db")
    conn.execute("INSERT INTO leads (source, name, stage, created_at, updated_at, extra) VALUES "
                 "('t', 'School', 'ready', 'now', 'now', ?)", (_json.dumps({"contact": "mailto:f@x.com|g@x.com"}),))
    conn.execute("INSERT INTO dnc (kind, value, reason, at) VALUES ('host', 'stopped.org', 'said stop', 'now')")
    conn.commit()
    assert warmup_list.is_lead_address(conn, "G@X.com")
    assert warmup_list.is_dnc(conn, "anyone@stopped.org")
    assert not warmup_list.is_safe_recipient(conn, "anyone@stopped.org")
    assert not warmup_list.is_dnc(conn, "me@gmail.com")
