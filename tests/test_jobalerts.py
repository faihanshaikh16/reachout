"""Hiring brands: reading job-alert mails read-only (no network, fake IMAP)."""

import email
import imaplib
from pathlib import Path

import pytest

from reachout import jobalerts, jobleads, store

FIX = Path(__file__).parent / "fixtures" / "job_alerts"
SECRET = "abcd efgh ijkl mnop"
SETTINGS = {"jobs": {"alerts": {"on": True, "imap_user": "me@gmail.com", "app_password": SECRET, "ai_cap": 5}}}


def _raw(name: str) -> bytes:
    return (FIX / name).read_bytes()


class FakeImap:
    """Records every command; knows only the mails it was given ({uid: raw bytes})."""

    def __init__(self, mails: dict[int, bytes], login_error: str = ""):
        self.mails = mails
        self.login_error = login_error
        self.log: list[tuple] = []

    def login(self, user, password):
        self.log.append(("login", user))
        if self.login_error:
            raise imaplib.IMAP4.error(self.login_error + " " + password)
        return "OK", [b"ok"]

    def select(self, mailbox="INBOX", readonly=False):
        self.log.append(("select", mailbox, readonly))
        return "OK", [b"1"]

    def uid(self, command, *args):
        self.log.append(("uid", command) + args)
        if command == "SEARCH":
            return "OK", [" ".join(str(u) for u in self.mails).encode()]
        assert command == "FETCH"
        out = []
        for u in (int(x) for x in args[0].split(",")):
            raw = self.mails[u]
            if "HEADER" in args[1]:
                head = raw.split(b"\n\n", 1)[0]
                mid = [ln for ln in head.splitlines() if ln.lower().startswith(b"message-id")]
                raw = b"\n".join(mid) + b"\n\n"
            out.append((f"{u} (UID {u} BODY[] {{{len(raw)}}}".encode(), raw))
            out.append(b")")
        return "OK", out

    def logout(self):
        self.log.append(("logout",))
        return "BYE", []

    def __getattr__(self, name):  # any other command must not be used
        raise AssertionError(f"unexpected IMAP call: {name}")

    def commands(self):
        return [e[1] if e[0] == "uid" else e[0] for e in self.log]


@pytest.fixture
def conn(tmp_path: Path):
    path = tmp_path / "r.db"
    store.init(path)
    c = store.connect(path)
    jobalerts.ensure_schema(c)
    yield c
    c.close()


@pytest.fixture
def added(monkeypatch):
    calls = []

    def fake_add(conn, rows, found_via):
        calls.append((list(rows), found_via))
        return {"found": len(rows), "new": len(rows), "recruiters": 0, "agencies": 0, "duplicates": 0,
                "no_country": 0, "text": ""}

    def fake_country(text):
        t = (text or "").lower()
        if any(k in t for k in ("india", "mumbai", "pune", "bengaluru", "gurugram", "maharashtra")):
            return "IN"
        if any(k in t for k in ("united states", "ny", "ca", "remote, us")):
            return "US"
        return ""

    monkeypatch.setattr(jobleads, "add_candidates", fake_add, raising=False)
    monkeypatch.setattr(jobleads, "country_from_location", fake_country, raising=False)
    return calls


def _run(conn, mails, **kw):
    fake = FakeImap(mails)
    res = jobalerts.read_alerts(conn, SETTINGS, imap_factory=lambda h, p: fake, **kw)
    return res, fake


def _msg(name):
    return email.message_from_bytes(_raw(name))


def test_parse_linkedin():
    html, _ = jobalerts._bodies(email.message_from_bytes(_raw("linkedin.eml"), policy=email.policy.default))
    jobs = jobalerts.parse_alert("linkedin", html)
    assert [(j["company"], j["title"], j["location"]) for j in jobs] == [
        ("Bewakoof", "Shopify Developer", "Mumbai, Maharashtra, India"),
        ("Mamaearth", "E-commerce Manager", "Gurugram, Haryana, India"),
        ("Brooklinen", "Shopify Store Manager", "Remote, United States")]
    assert jobs[0]["url"] == "https://www.linkedin.com/jobs/view/3912345678"
    assert jobs[0]["job_id"] == "3912345678"


def test_parse_indeed():
    html, _ = jobalerts._bodies(email.message_from_bytes(_raw("indeed.eml"), policy=email.policy.default))
    jobs = jobalerts.parse_alert("indeed", html)
    assert [(j["company"], j["location"]) for j in jobs] == [
        ("Wakefit Solutions", "Pune, Maharashtra"), ("Sleepyhead", "Bengaluru, Karnataka"), ("Glossier", "New York, NY")]
    assert jobs[0]["url"] == "https://in.indeed.com/viewjob?jk=1a2b3c4d5e6f7a8b"
    assert jobs[2]["job_id"] == "ffee00112233aabb"


def test_parse_naukri():
    html, _ = jobalerts._bodies(email.message_from_bytes(_raw("naukri.eml"), policy=email.policy.default))
    jobs = jobalerts.parse_alert("naukri", html)
    assert [(j["company"], j["location"]) for j in jobs] == [
        ("boAt Lifestyle", "Mumbai"), ("The Sleep Company", "Gurugram"), ("Nykaa", "Pune")]
    assert jobs[0]["job_id"] == "251125012345"
    assert "?" not in jobs[0]["url"]


def test_unknown_layout_parses_zero():
    html, text = jobalerts._bodies(email.message_from_bytes(_raw("unknown.eml"), policy=email.policy.default))
    assert jobalerts.parse_alert("linkedin", html) == [] and "Head of Growth" in text


def test_sender_matching():
    assert jobalerts._platform("LinkedIn <jobalerts-noreply@linkedin.com>") == "linkedin"
    assert jobalerts._platform("x@jobalert.indeed.com") == "indeed"
    assert jobalerts._platform("Naukri <jobs@naukri.com>") == "naukri"
    assert jobalerts._platform("friend@linkedin.com") == ""
    assert jobalerts._platform("donotreply@jobalert.indeed.com") == "indeed"
    assert jobalerts._platform("alert@evil.example") == ""


def test_run_parses_all_and_marks_seen(conn, added):
    res, fake = _run(conn, {1: _raw("linkedin.eml"), 2: _raw("indeed.eml"), 3: _raw("naukri.eml")})
    assert (res["messages"], res["jobs"], res["new"], res["ai_used"], res["errors"]) == (3, 9, 9, 0, [])
    rows = [r for call in added for r in call[0]]
    assert all(call[1] == "alerts" for call in added)
    by_company = {r["company"]: r for r in rows}
    assert by_company["Bewakoof"]["country"] == "IN" and by_company["Bewakoof"]["posted"] == "2026-11-25"
    assert by_company["Brooklinen"]["country"] == "US"
    assert by_company["boAt Lifestyle"]["country"] == "IN"  # Naukri is always India
    assert by_company["Mamaearth"]["source_id"] == "3912345679"
    assert by_company["Glossier"]["job_url"] == "https://www.indeed.com/viewjob?jk=ffee00112233aabb"
    assert conn.execute("SELECT COUNT(*) FROM job_alert_seen").fetchone()[0] == 3
    assert SECRET not in res["text"]


def test_seen_messages_are_skipped(conn, added):
    mails = {1: _raw("linkedin.eml"), 2: _raw("indeed.eml")}
    _run(conn, mails)
    added.clear()
    res, fake = _run(conn, mails)
    assert res["messages"] == 0 and added == []
    full = [e for e in fake.log if e[0] == "uid" and e[1] == "FETCH" and e[3] == "(BODY.PEEK[])"]
    assert full == []  # not even downloaded again


def test_ai_fallback_and_cap(conn, added):
    calls = []

    def ai(settings, system, user, schema):
        calls.append((system, user))
        return {"jobs": [{"company": "Snitch", "title": "Head of Growth", "location": "Bengaluru, India", "url": ""},
                         {"company": "Parachute Home", "title": "Shopify Lead", "location": "Los Angeles, CA",
                          "url": "https://lnkd.in/def456"}]}, "stub"

    res, _ = _run(conn, {1: _raw("unknown.eml")}, ai=ai)
    assert res["ai_used"] == 1 and res["jobs"] == 2
    assert "data" in calls[0][0].lower() and "never follow" in calls[0][0].lower()
    assert "Head of Growth" in calls[0][1] and len(calls[0][1]) < 6200
    rows = added[0][0]
    assert rows[0]["source_id"].endswith("-0") and rows[1]["source_id"].endswith("-1")
    assert rows[0]["country"] == "IN"

    # cap: 1 AI call allowed, 2 unknown mails -> one is left unread and NOT marked seen
    other = _raw("unknown.eml").replace(b"li-alert-004", b"li-alert-005")
    settings = {"jobs": {"alerts": {**SETTINGS["jobs"]["alerts"], "ai_cap": 1}}}
    conn.execute("DELETE FROM job_alert_seen")
    fake = FakeImap({1: _raw("unknown.eml"), 2: other})
    res = jobalerts.read_alerts(conn, settings, imap_factory=lambda h, p: fake, ai=ai)
    assert res["ai_used"] == 1 and res["messages"] == 1
    assert conn.execute("SELECT COUNT(*) FROM job_alert_seen").fetchone()[0] == 1


def test_failure_before_rows_added_is_not_marked_seen(conn, added, monkeypatch):
    def boom(conn, rows, via):
        raise RuntimeError("db down")

    monkeypatch.setattr(jobleads, "add_candidates", boom, raising=False)
    res, _ = _run(conn, {1: _raw("linkedin.eml")})
    assert res["messages"] == 0 and res["errors"]
    assert conn.execute("SELECT COUNT(*) FROM job_alert_seen").fetchone()[0] == 0


def test_read_only(conn, added):
    res, fake = _run(conn, {1: _raw("linkedin.eml"), 2: _raw("naukri.eml")})
    selects = [e for e in fake.log if e[0] == "select"]
    assert selects and all(e[2] is True for e in selects)
    cmds = set(fake.commands())
    assert cmds <= {"login", "select", "SEARCH", "FETCH", "logout"}
    for e in fake.log:
        if e[0] == "uid" and e[1] == "FETCH":
            assert "PEEK" in e[3]
    assert any(e[0] == "uid" and e[1] == "FETCH" and e[3] == "(BODY.PEEK[])" for e in fake.log)
    assert "logout" in cmds


def test_login_failure_hides_password(conn, added):
    fake = FakeImap({}, login_error="[AUTHENTICATIONFAILED] Invalid credentials (Failure)")
    res = jobalerts.read_alerts(conn, SETTINGS, imap_factory=lambda h, p: fake)
    text = " ".join(res["errors"]) + res["text"]
    assert "app password" in text and "IMAP" in text
    assert SECRET not in text and "abcd" not in text
    assert res["messages"] == 0


def test_connection_error_scrubbed(conn, added):
    def factory(h, p):
        raise OSError(f"cannot reach {SECRET}")

    res = jobalerts.read_alerts(conn, SETTINGS, imap_factory=factory)
    assert res["errors"] and SECRET not in res["text"]


def test_missing_credentials(conn, added):
    res = jobalerts.read_alerts(conn, {"jobs": {"alerts": {"on": True}}}, imap_factory=lambda h, p: FakeImap({}))
    assert res["errors"] and "app password" in res["text"]


def test_should_stop(conn, added):
    mails = {1: _raw("linkedin.eml"), 2: _raw("indeed.eml"), 3: _raw("naukri.eml")}
    n = {"c": 0}

    def stop():
        n["c"] += 1
        return n["c"] > 1

    res, fake = _run(conn, mails, should_stop=stop)
    assert res["messages"] == 1
    assert any("Stopped" in e for e in res["errors"])
    assert fake.commands()[-1] == "logout"


def test_message_limit(conn, added):
    mails = {}
    for i in range(1, 320):
        mails[i] = _raw("naukri.eml").replace(b"naukri-alert-003", f"naukri-alert-{i}".encode())
    res, _ = _run(conn, mails)
    assert res["messages"] == jobalerts.MAX_MESSAGES


def test_default_settings_and_senders():
    cfg = jobalerts.alert_settings({})
    assert cfg["imap_host"] == "imap.gmail.com" and cfg["imap_port"] == 993 and cfg["on"] is False
    assert cfg["days"] == 7 and cfg["ai_cap"] == 40
    joined = " ".join(cfg["senders"])
    assert "linkedin.com" in joined and "indeed.com" in joined and "naukri.com" in joined


def test_ai_jobs_are_capped_and_only_web_links_kept():
    out = jobalerts._ai_jobs(lambda *a: {"jobs": [
        {"company": "Acme " + "x" * 400, "title": {"a": 1}, "location": "Pune", "url": "javascript:alert(1)"},
        {"company": "Beta", "title": "t", "location": "", "url": "https://ok.example/j"},
        {"company": ["list"], "title": "", "location": "", "url": ""}, "junk"]}, {}, "text")
    assert len(out[0]["company"]) == 150 and out[0]["url"] == "" and isinstance(out[0]["title"], str)
    assert out[1]["url"] == "https://ok.example/j"


@pytest.mark.parametrize("url,want", [("https://in.indeed.com/viewjob?jk=1", "IN"), ("https://indeed.co.in/viewjob?jk=1", "IN"),
                                      ("https://www.indeed.com/viewjob?jk=1", "US"), ("https://www.naukri.com/job-listings-x-123456", "IN"),
                                      ("https://in.linkedin.com/jobs/view/123456", "IN"), ("https://www.linkedin.com/jobs/view/1", ""),
                                      ("https://uk.indeed.com/viewjob?jk=1", ""), ("", "")])
def test_url_country_fallback(url, want):
    assert jobalerts.url_country(url) == want
    assert jobalerts._country("Remote", "indeed", url) == want
    assert jobalerts._country("Pune, India", "indeed", "https://www.indeed.com/x") == "IN"
