"""Job alerts from up to 10 Gmails (no network, fake IMAP)."""

import imaplib
import json

import pytest

from reachout import config, emailreplies, jobalerts, jobleads, server, vault
from reachout.config import Settings

from test_jobalerts import FakeImap, _raw, conn, added  # noqa: F401  (fixtures + fake)

P1, P2, P3 = "pass-one-1111", "pass-two-2222", "pass-three-3333"


def _settings(extra=None, ai_cap=5):
    jobs = {"alerts": {"on": True, "imap_user": "a@gmail.com", "app_password": P1, "ai_cap": ai_cap}}
    jobs.update(extra or {})
    return {"jobs": jobs}


def _slot(user, pw, on=True):
    return {"on": on, "imap_user": user, "app_password": pw}


def _mail(name, mid):
    raw = _raw(name)
    old = [ln for ln in raw.splitlines() if ln.lower().startswith(b"message-id")][0]
    return raw.replace(old, b"Message-ID: <" + mid.encode() + b">")


class Farm:
    """Factory handing out one FakeImap per Gmail (by the address used at login)."""

    def __init__(self, mails_by_user, bad=()):
        self.mails_by_user, self.bad, self.made, self.logins = mails_by_user, set(bad), [], []

    def __call__(self, host, port):
        farm = self

        class One(FakeImap):
            def login(self, user, password):
                farm.logins.append(user)
                self.mails = farm.mails_by_user.get(user, {})
                if user in farm.bad:
                    raise imaplib.IMAP4.error("AUTHENTICATIONFAILED " + password)
                return "OK", [b"ok"]

        one = One({})
        self.made.append(one)
        return one


def test_all_accounts_read(conn, added):  # noqa: F811
    st = _settings({"alerts_2": _slot("b@gmail.com", P2), "alerts_3": _slot("c@gmail.com", P3)})
    farm = Farm({"a@gmail.com": {1: _mail("linkedin.eml", "m-a1")}, "b@gmail.com": {1: _mail("indeed.eml", "m-b1")},
                 "c@gmail.com": {1: _mail("naukri.eml", "m-c1")}})
    res = jobalerts.read_alerts(conn, st, imap_factory=farm)
    assert res["messages"] == 3 and res["errors"] == []
    assert farm.logins == ["a@gmail.com", "b@gmail.com", "c@gmail.com"]
    assert "a@gmail.com 1 mail" in res["text"] and "c@gmail.com 1 mail" in res["text"]
    assert all(k in res for k in ("messages", "jobs", "new", "recruiters", "agencies", "duplicates", "ai_used", "errors", "text"))


def test_single_gmail_text_has_no_per_gmail_part(conn, added):  # noqa: F811
    farm = Farm({"a@gmail.com": {1: _mail("linkedin.eml", "m-a1")}})
    res = jobalerts.read_alerts(conn, _settings(), imap_factory=farm)
    assert res["messages"] == 1 and "a@gmail.com" not in res["text"]


def test_bad_login_does_not_stop_others_and_error_is_clean(conn, added):  # noqa: F811
    st = _settings({"alerts_2": _slot("b@gmail.com", P2), "alerts_3": _slot("c@gmail.com", P3)})
    farm = Farm({"a@gmail.com": {1: _mail("linkedin.eml", "m-a1")}, "c@gmail.com": {1: _mail("naukri.eml", "m-c1")}},
                bad={"b@gmail.com"})
    res = jobalerts.read_alerts(conn, st, imap_factory=farm)
    assert res["messages"] == 2
    assert len(res["errors"]) == 1 and res["errors"][0].startswith("b@gmail.com: ")
    blob = json.dumps(res)
    assert P1 not in blob and P2 not in blob and P3 not in blob


def test_network_error_scrubs_that_accounts_password(conn, added):  # noqa: F811
    st = _settings({"alerts_2": _slot("b@gmail.com", P2)})

    def factory(host, port):
        if factory.n == 1:
            factory.n += 1
            raise OSError("boom " + P2)
        factory.n += 1
        return FakeImap({1: _mail("linkedin.eml", "m-a1")})

    factory.n = 0
    res = jobalerts.read_alerts(conn, st, imap_factory=factory)
    assert res["messages"] == 1 and len(res["errors"]) == 1 and P2 not in res["errors"][0]
    assert res["errors"][0].startswith("a@gmail.com: ") is False and "boom" in res["errors"][0]


def test_ai_cap_shared(conn, added):  # noqa: F811
    st = _settings({"alerts_2": _slot("b@gmail.com", P2)}, ai_cap=1)
    unknown = lambda mid: _mail("unknown.eml", mid)  # noqa: E731
    farm = Farm({"a@gmail.com": {1: unknown("u-a1")}, "b@gmail.com": {1: unknown("u-b1")}})
    calls = []

    def ai(settings, system, user, schema):
        calls.append(1)
        return {"jobs": [{"company": "Acme", "title": "Dev", "location": "Pune, India", "url": ""}]}

    res = jobalerts.read_alerts(conn, st, imap_factory=farm, ai=ai)
    assert len(calls) == 1 and res["ai_used"] == 1


def test_off_or_passwordless_slots_skipped():
    st = _settings({"alerts_2": _slot("b@gmail.com", P2, on=False), "alerts_3": _slot("c@gmail.com", ""),
                    "alerts_4": _slot("", P3), "alerts_5": _slot("e@gmail.com", P3)})
    assert [a["user"] for a in jobalerts.accounts(st)] == ["a@gmail.com", "e@gmail.com"]


def test_no_gmail_1_but_extra_works(conn, added):  # noqa: F811
    st = {"jobs": {"alerts": {"on": True}, "alerts_2": _slot("b@gmail.com", P2)}}
    farm = Farm({"b@gmail.com": {1: _mail("indeed.eml", "m-b1")}})
    assert jobalerts.read_alerts(conn, st, imap_factory=farm)["messages"] == 1


def test_configured_flag():
    base = {"jobs": {"alerts": {"on": True}}}
    assert server._alert_accounts(base["jobs"]) == []
    assert len(server._alert_accounts(_settings({"alerts_2": _slot("b@gmail.com", P2)})["jobs"])) == 2
    assert len(server._alert_accounts(_settings()["jobs"])) == 1


def test_validation():
    server.App._check_alert_slot(_slot("b@gmail.com", "x"), 2)
    with pytest.raises(server.ApiError):
        server.App._check_alert_slot(_slot("nope", "x"), 2)
    with pytest.raises(server.ApiError):
        server.App._check_alert_slot({"on": "yes"}, 3)
    with pytest.raises(server.ApiError):
        server.App._check_alert_settings({"imap_user": "nope"})


def test_defaults_and_secret_paths():
    for n in range(2, 11):
        assert config.DEFAULTS["jobs"][f"alerts_{n}"] == {"on": False, "imap_user": "", "app_password": ""}
        assert ("jobs", f"alerts_{n}", "app_password") in config.SECRETS
    assert "alerts_11" not in config.DEFAULTS["jobs"]


def test_masking_and_keep_on_blank(tmp_path):
    s = Settings(tmp_path / "settings.json")
    s.update({"jobs": {"alerts_2": _slot("b@gmail.com", "secret-BBBB-1234")}})
    masked = s.masked()["jobs"]["alerts_2"]
    assert "secret-BBBB" not in json.dumps(masked) and masked["app_password"].endswith("1234")
    assert masked["imap_user"] == "b@gmail.com"
    s.update({"jobs": {"alerts_2": {"on": True, "app_password": ""}}})
    assert s.load()["jobs"]["alerts_2"]["app_password"] == "secret-BBBB-1234"
    s.update({"jobs": {"alerts_2": {"app_password": masked["app_password"]}}})
    assert s.load()["jobs"]["alerts_2"]["app_password"] == "secret-BBBB-1234"
    s.update({"jobs": {"alerts_2": {"app_password": "new-CCCC-5678"}}})
    assert s.load()["jobs"]["alerts_2"]["app_password"] == "new-CCCC-5678"


@pytest.mark.skipif(not vault.available(), reason="Windows DPAPI only")
def test_extra_password_protected_on_disk(tmp_path):
    p = tmp_path / "settings.json"
    Settings(p).update({"jobs": {"alerts_10": _slot("j@gmail.com", "secret-JJJJ-9999")}})
    text = p.read_text(encoding="utf-8")
    assert "secret-JJJJ-9999" not in text
    assert json.loads(text)["jobs"]["alerts_10"]["app_password"].startswith("dpapi:")
    assert Settings(p).load()["jobs"]["alerts_10"]["app_password"] == "secret-JJJJ-9999"


def test_email_replies_use_gmail_1_only():
    st = _settings({"alerts_2": _slot("b@gmail.com", P2)})
    st["email_replies"] = {"on": True}
    assert emailreplies.reply_address(st) == "a@gmail.com"
    fake = FakeImap({})
    res = emailreplies.test_login(st, imap_factory=lambda h, p: fake)
    assert res["ok"] is True
    assert [e for e in fake.log if e[0] == "login"] == [("login", "a@gmail.com")]


def test_rows_carry_platform_and_gmail(conn, added):  # noqa: F811
    st = _settings({"alerts_2": _slot("b@gmail.com", P2)})
    farm = Farm({"a@gmail.com": {1: _mail("linkedin.eml", "m-a1")}, "b@gmail.com": {1: _mail("indeed.eml", "m-b1")}})
    jobalerts.read_alerts(conn, st, imap_factory=farm)
    rows = [r for call in added for r in call[0]]
    assert rows and {(r["platform"], r["gmail"]) for r in rows} == {("linkedin", "a@gmail.com"), ("indeed", "b@gmail.com")}
