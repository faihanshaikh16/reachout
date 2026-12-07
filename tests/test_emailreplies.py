"""Email replies: read-only Gmail reader, matching, quote cutting, apply(channel='email') (fake IMAP, no network)."""

import imaplib
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

import pytest

from reachout import emailreplies, jobalerts, replies, store
from reachout.config import IST, iso

SECRET = "abcd efgh ijkl mnop"
GMAIL = "me.replies@gmail.com"
SETTINGS = {"email_replies": {"on": True},
            "jobs": {"alerts": {"imap_user": GMAIL, "app_password": SECRET}}}
NOW = datetime.now(IST)
FORBIDDEN = {"STORE", "COPY", "MOVE", "EXPUNGE", "APPEND", "DELETE"}


def mail(frm="lead@shop.in", subject="Re: hello", body="Yes please send details", mid="<r1@shop>", irt="", refs="",
         extra=None, kind="plain", date=None):
    m = EmailMessage()
    m["From"] = frm
    m["To"] = GMAIL
    m["Subject"] = subject
    m["Message-ID"] = mid
    m["Date"] = date or (NOW - timedelta(hours=1)).strftime("%a, %d %b %Y %H:%M:%S +0530")
    if irt:
        m["In-Reply-To"] = irt
    if refs:
        m["References"] = refs
    for k, v in (extra or {}).items():
        m[k] = v
    m.set_content(body)
    if kind == "report":
        m.add_alternative("<p>x</p>", subtype="html")
        raw = m.as_bytes().replace(b"multipart/alternative", b"multipart/report")
        return raw
    return m.as_bytes()


class FakeImap:
    def __init__(self, folders, login_error="", spam=True):
        self.folders = folders  # {"INBOX": {uid: raw}}
        self.login_error = login_error
        self.spam = spam
        self.log = []
        self.cur = None

    def login(self, user, password):
        self.log.append(("login", user))
        if self.login_error:
            raise imaplib.IMAP4.error(self.login_error + " " + password)
        return "OK", [b"ok"]

    def select(self, mailbox="INBOX", readonly=False):
        self.log.append(("select", mailbox, readonly))
        name = mailbox.strip('"')
        if name not in self.folders or (name == "[Gmail]/Spam" and not self.spam):
            return "NO", [b"no such folder"]
        self.cur = name
        return "OK", [b"1"]

    def uid(self, command, *args):
        self.log.append(("uid", command) + args)
        mails = self.folders[self.cur]
        if command == "SEARCH":
            return "OK", [" ".join(str(u) for u in mails).encode()]
        assert command == "FETCH"
        out = []
        for u in (int(x) for x in args[0].split(",")):
            raw = mails[u]
            if "PEEK" not in args[1]:
                raise AssertionError("fetch without PEEK")
            if "HEADER" in args[1]:
                raw = raw.split(b"\n\n", 1)[0] + b"\n\n"
            out.append((f"{u} (UID {u} BODY[] {{{len(raw)}}}".encode(), raw))
        out.append(b")")
        return "OK", out

    def logout(self):
        self.log.append(("logout",))
        return "BYE", [b""]

    def commands(self):
        return {e[1] if e[0] == "uid" else e[0].upper() for e in self.log}


@pytest.fixture
def db(tmp_path: Path):
    store.init(tmp_path / "reachout.db")
    return tmp_path


def add_lead(name="Shop", email="lead@shop.in", stage="contacted", phone="+919800000001", outcome=None):
    with store.db() as conn, conn:
        cur = conn.execute("INSERT INTO leads (name, email, phone_e164, stage, source, outcome_at, created_at, updated_at) "
                           "VALUES (?,?,?,?,'t',?,?,?)", (name, email, phone, stage, outcome, iso(), iso()))
        return cur.lastrowid


def add_msg(lead_id, ref="<out1@yae>", kind="first", channel="email", status="sent", body="Hello from YAE about your shop",
            days_ago=1):
    at = iso(NOW - timedelta(days=days_ago))
    with store.db() as conn, conn:
        conn.execute("INSERT INTO messages (lead_id, kind, channel, body, source, status, provider_ref, created_at, sent_at) "
                     "VALUES (?,?,?,?,'t',?,?,?,?)", (lead_id, kind, channel, body, status, ref, at, at))


def lead_row(lead_id):
    with store.db() as conn:
        return dict(conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone())


def run(folders, settings=SETTINGS, **kw):
    fake = FakeImap(folders, **kw)
    res = emailreplies.read_replies(store.db, settings, imap_factory=lambda h, p: fake)
    return res, fake


def seen_rows():
    with store.db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM email_reply_seen")]


def test_match_by_in_reply_to(db):
    lid = add_lead(email="someone.else@x.in")
    add_msg(lid)
    res, fake = run({"INBOX": {1: mail(frm="boss@other.com", irt="<out1@yae>")}})
    assert res["ok"] and res["matched"] == 1 and res["new"] == 1
    row = lead_row(lid)
    assert row["stage"] == "replied" and row["reply_channel"] == "email"
    assert row["reply_snippet"] == "Yes please send details"
    assert seen_rows()[0]["lead_id"] == lid


def test_match_by_references(db):
    lid = add_lead(email="x@x.in")
    add_msg(lid)
    res, _ = run({"INBOX": {1: mail(frm="a@b.com", refs="<zzz@q> <out1@yae>")}})
    assert res["new"] == 1 and lead_row(lid)["stage"] == "replied"


def test_match_by_from_fallback_newest_lead(db):
    old = add_lead(name="Old", email="same@shop.in")
    new = add_lead(name="New", email="same@shop.in")
    add_msg(old, ref="<o@yae>", days_ago=5)
    add_msg(new, ref="<n@yae>", days_ago=1)
    res, _ = run({"INBOX": {1: mail(frm="Same <same@shop.in>")}})
    assert res["new"] == 1
    assert lead_row(new)["stage"] == "replied" and lead_row(old)["stage"] == "contacted"


def test_quoted_text_is_cut(db):
    lid = add_lead()
    add_msg(lid)
    body = ("Sounds good, call me tomorrow.\n\n-- \nSent from my phone\n\nOn Tue, 1 Dec 2026 at 10:00, YAE <o@yae.in> wrote:\n"
            "> Hello from YAE\n> more")
    run({"INBOX": {1: mail(body=body, irt="<out1@yae>")}})
    assert lead_row(lid)["reply_snippet"] == "Sounds good, call me tomorrow."
    lid2 = add_lead(name="B", email="b@b.in")
    add_msg(lid2, ref="<out2@yae>")
    body2 = "Not now.\n> Hello\n> world\n\nthanks"
    run({"INBOX": {2: mail(body=body2, irt="<out2@yae>", mid="<r2@x>")}})
    assert lead_row(lid2)["reply_snippet"] == "Not now. thanks"
    assert emailreplies.cut_reply("Hi\n-----Original Message-----\nFrom: x\nSent: y") == "Hi"
    assert emailreplies.cut_reply("Hi there\nFrom: A <a@b>\nSent: Monday\nTo: c\nSubject: s\nold") == "Hi there"
    assert emailreplies.cut_reply("Ok\nOn Tue, 1 Dec 2026 at 10:00, Some Very Long Name\n<o@yae.in> wrote:\n> q") == "Ok"


def test_only_quote_falls_back_to_subject(db):
    lid = add_lead()
    add_msg(lid)
    run({"INBOX": {1: mail(subject="Re: price list", body="> Hello from YAE", irt="<out1@yae>")}})
    assert lead_row(lid)["reply_snippet"] == "Re: price list"


def test_stop_reply_opts_out_and_dnc(db):
    lid = add_lead()
    add_msg(lid)
    res, _ = run({"INBOX": {1: mail(body="Stop\n\n> Hello", irt="<out1@yae>")}})
    assert res["stops"] == 1
    assert lead_row(lid)["stage"] == "opted_out"
    with store.db() as conn:
        dnc = [dict(r) for r in conn.execute("SELECT * FROM dnc")]
    assert dnc and "email reply" in str(dnc[0])


def test_out_of_office_is_noted_only(db):
    lid = add_lead(stage="followed_up")
    add_msg(lid)
    with store.db() as conn, conn:
        conn.execute("INSERT INTO messages (lead_id, kind, channel, body, source, status, created_at) "
                     "VALUES (?, 'follow_up', 'email', 'nudge', 't', 'draft', ?)", (lid, iso()))
    res, _ = run({"INBOX": {1: mail(body="I am away until Monday. STOP", irt="<out1@yae>",
                                    extra={"Auto-Submitted": "auto-replied"})}})
    assert res["automatic"] == 1 and res["new"] == 0 and res["stops"] == 0
    row = lead_row(lid)
    assert row["stage"] == "followed_up" and row["reply_guess"] == "auto_reply"
    with store.db() as conn:
        assert conn.execute("SELECT status FROM messages WHERE kind='follow_up'").fetchone()[0] == "draft"


def test_precedence_bulk_is_automatic(db):
    lid = add_lead()
    add_msg(lid)
    res, _ = run({"INBOX": {1: mail(irt="<out1@yae>", extra={"Precedence": "bulk"})}})
    assert res["automatic"] == 1 and lead_row(lid)["stage"] == "contacted"


def test_bounce_is_ignored(db):
    lid = add_lead()
    add_msg(lid)
    res, _ = run({"INBOX": {1: mail(frm="MAILER-DAEMON@google.com", irt="<out1@yae>", body="delivery failed"),
                            2: mail(frm="lead@shop.in", kind="report", mid="<r2@x>", irt="<out1@yae>")}})
    assert res["bounces"] == 2 and res["matched"] == 0
    assert lead_row(lid)["stage"] == "contacted"


def test_own_mailbox_and_reply_gmail_ignored(db):
    lid = add_lead(email="own@yae.in")
    add_msg(lid)
    with store.db() as conn, conn:
        conn.execute("INSERT INTO mailboxes (from_email, warmup_start, created_at) VALUES ('own@yae.in', '2026-01-01', '2026-01-01')")
    res, _ = run({"INBOX": {1: mail(frm="own@yae.in", irt="<out1@yae>"),
                            2: mail(frm=GMAIL.upper(), mid="<r2@x>", irt="<out1@yae>")}})
    assert res["own"] == 2 and res["matched"] == 0 and lead_row(lid)["stage"] == "contacted"


def test_unmatched_ignored_and_not_recorded(db):
    lid = add_lead()
    add_msg(lid)
    res, _ = run({"INBOX": {1: mail(frm="stranger@else.com", mid="<s@x>")}})
    assert res["matched"] == 0 and res["ignored"] == 1 and lead_row(lid)["stage"] == "contacted"
    assert seen_rows() == []


def test_second_run_changes_nothing(db):
    lid = add_lead()
    add_msg(lid)
    folders = {"INBOX": {1: mail(irt="<out1@yae>")}}
    first, _ = run(folders)
    before = lead_row(lid)
    second, fake = run(folders)
    assert first["new"] == 1 and second["matched"] == 0 and second["known"] == 1
    assert lead_row(lid) == before
    assert not any(e[:2] == ("uid", "FETCH") and "HEADER" not in e[3] for e in fake.log)  # no body fetched again


def test_read_only_commands_only(db):
    lid = add_lead()
    add_msg(lid)
    _, fake = run({"INBOX": {1: mail(irt="<out1@yae>")}, "[Gmail]/Spam": {5: mail(mid="<sp@x>", irt="<out1@yae>")}})
    assert not (fake.commands() & FORBIDDEN)
    selects = [e for e in fake.log if e[0] == "select"]
    assert [e[1].strip('"') for e in selects] == ["INBOX", "[Gmail]/Spam"] and all(e[2] is True for e in selects)
    assert all("PEEK" in e[3] for e in fake.log if e[:2] == ("uid", "FETCH"))
    assert fake.log[-1] == ("logout",)


def test_missing_spam_folder_is_skipped(db):
    lid = add_lead()
    add_msg(lid)
    res, _ = run({"INBOX": {1: mail(irt="<out1@yae>")}}, spam=False)
    assert res["ok"] and res["new"] == 1 and not res["errors"]


def test_spam_folder_reply_is_read(db):
    lid = add_lead()
    add_msg(lid)
    res, _ = run({"INBOX": {}, "[Gmail]/Spam": {5: mail(irt="<out1@yae>")}})
    assert res["new"] == 1


def test_off_when_no_reply_address(db):
    add_msg(add_lead())
    called = []
    res = emailreplies.read_replies(store.db, {"email_replies": {"on": False}, "jobs": {"alerts": {
        "imap_user": GMAIL, "app_password": SECRET}}}, imap_factory=lambda h, p: called.append(1))
    assert res["ok"] and res["off"] and not called
    res = emailreplies.read_replies(store.db, {}, imap_factory=lambda h, p: called.append(1))
    assert res["off"] and not called


def test_no_sent_email_does_not_connect(db):
    called = []
    res = emailreplies.read_replies(store.db, SETTINGS, imap_factory=lambda h, p: called.append(1))
    assert res["ok"] and not called and "nothing to match" in res["text"]


def test_login_error_is_scrubbed(db):
    add_msg(add_lead())
    res, _ = run({"INBOX": {}}, login_error="AUTHENTICATIONFAILED")
    assert res["ok"] is False and SECRET not in str(res) and "app password" in res["error"]
    res = emailreplies.read_replies(store.db, SETTINGS, imap_factory=lambda h, p: (_ for _ in ()).throw(
        OSError("boom " + SECRET)))
    assert res["ok"] is False and SECRET not in str(res)


def test_unexpected_error_never_raises(db):
    add_msg(add_lead())

    class Broken(FakeImap):
        def uid(self, *a):
            raise RuntimeError("bad " + SECRET)

    res = emailreplies.read_replies(store.db, SETTINGS, imap_factory=lambda h, p: Broken({"INBOX": {1: b""}}))
    assert SECRET not in str(res)


def test_user_set_outcome_not_overridden(db):
    lid = add_lead(stage="replied", outcome=iso())
    with store.db() as conn, conn:
        conn.execute("UPDATE leads SET reply_channel = 'email', reply_snippet = 'old' WHERE id = ?", (lid,))
    add_msg(lid)
    res, _ = run({"INBOX": {1: mail(body="Stop", irt="<out1@yae>")}})
    row = lead_row(lid)
    assert res["unchanged"] == 1 and row["stage"] == "replied" and row["reply_snippet"] == "old"
    won = add_lead(name="W", email="w@w.in", stage="opted_out", outcome=iso())
    add_msg(won, ref="<w@yae>")
    run({"INBOX": {2: mail(irt="<w@yae>", mid="<r9@x>", body="hello")}})
    assert lead_row(won)["stage"] == "opted_out"


def test_whatsapp_replied_lead_not_flipped_by_email(db):
    lid = add_lead(stage="replied")
    with store.db() as conn, conn:
        conn.execute("UPDATE leads SET reply_channel = 'whatsapp', reply_snippet = 'wa text' WHERE id = ?", (lid,))
    add_msg(lid)
    res, _ = run({"INBOX": {1: mail(body="email words", irt="<out1@yae>")}})
    row = lead_row(lid)
    assert res["unchanged"] == 1 and row["reply_channel"] == "whatsapp" and row["reply_snippet"] == "wa text"


def test_email_scanner_updates_own_channel_only(db):
    lid = add_lead(stage="replied")
    with store.db() as conn, conn:
        conn.execute("UPDATE leads SET reply_channel = 'email', reply_snippet = 'first' WHERE id = ?", (lid,))
    add_msg(lid)
    res, _ = run({"INBOX": {1: mail(body="second answer", irt="<out1@yae>")}})
    assert res["new"] == 1 and lead_row(lid)["reply_snippet"] == "second answer"


def test_since_is_capped_at_14_days(db):
    lid = add_lead()
    add_msg(lid, days_ago=40)
    _, fake = run({"INBOX": {}})
    search = next(e for e in fake.log if e[:2] == ("uid", "SEARCH"))
    want = jobalerts._imap_date(datetime.now() - timedelta(days=14))
    assert search[3:5] == ("SINCE", want) or search[2:4] == ("SINCE", want) or want in search


def test_cap_300_newest(db):
    add_msg(add_lead())
    mails = {u: mail(frm=f"x{u}@n.com", mid=f"<m{u}@x>") for u in range(1, 351)}
    res, _ = run({"INBOX": mails})
    assert res["mails"] == 300 and res["ignored"] == 300


# ---- replies.apply with channel='email' directly --------------------------------------------------------------

def test_apply_email_texts_and_stage(db):
    lid = add_lead(stage="followed_up")
    add_msg(lid)
    add_msg(lid, ref="<f@yae>", kind="follow_up")
    with store.db() as conn, conn:
        lead = dict(conn.execute("SELECT * FROM leads WHERE id = ?", (lid,)).fetchone())
        assert replies.apply(conn, lead, "yes interested", NOW, channel="email") == "new"
        assert replies.prior_stage(conn, lid, "email") == "followed_up"
        log = [r[0] for r in conn.execute("SELECT msg FROM log")]
    assert any("replied on email" in m for m in log) and not any("WhatsApp" in m for m in log)


def test_email_prior_stage_uses_email_first(db):
    lid = add_lead()
    add_msg(lid, status="check_manually")
    with store.db() as conn:
        assert replies.prior_stage(conn, lid, "email") == "check_manually"
        assert replies.prior_stage(conn, lid) == "contacted"  # WhatsApp default unchanged


def test_classify_pending_picks_up_email_rows(db, monkeypatch):
    lid = add_lead(stage="replied")
    add_msg(lid, body="our email body")
    with store.db() as conn, conn:
        conn.execute("UPDATE leads SET reply_channel = 'email', reply_snippet = 'send price', reply_guess = '' WHERE id = ?",
                     (lid,))
    seen = []
    monkeypatch.setattr(replies.writer, "classify_reply", lambda s, our, theirs: (seen.append((our, theirs)) or ("interested", "asks")))
    assert replies.classify_pending(store.db, {}) == (1, 0)
    assert seen == [("our email body", "send price")] and lead_row(lid)["reply_guess"] == "interested"


def test_test_login(db):
    fake = FakeImap({"INBOX": {}})
    out = emailreplies.test_login(SETTINGS, imap_factory=lambda h, p: fake)
    assert out["ok"] and not (fake.commands() & FORBIDDEN)
    assert [e for e in fake.log if e[0] == "select"] == [("select", "INBOX", True)]
    bad = emailreplies.test_login(SETTINGS, imap_factory=lambda h, p: FakeImap({}, login_error="NO"))
    assert not bad["ok"] and SECRET not in bad["message"]
    assert not emailreplies.test_login({})["ok"]


def test_reader_one_run_at_a_time(db):
    class S:
        def load(self):
            return SETTINGS

    reader = emailreplies.Reader(S())
    reader.lock.acquire()
    assert reader.run_once()["ok"] is False
    reader.lock.release()


def test_long_email_starting_like_stop_is_only_suggested(db):
    lid = add_lead(); add_msg(lid)
    long_text = "Stop me if you have heard this before, but we are really interested in your offer and would like a call. " * 2
    res, _ = run({"INBOX": {1: mail(body=long_text, irt="<out1@yae>")}})
    row = lead_row(lid)
    assert res["stops"] == 0 and row["stage"] == "replied" and row["reply_guess"] == "stop"
    lid2 = add_lead(name="B", email="b@shop.in"); add_msg(lid2, ref="<out2@yae>")
    res, _ = run({"INBOX": {2: mail(frm="b@shop.in", body="Stop sending me emails please", mid="<r2@shop>", irt="<out2@yae>")}})
    assert res["stops"] == 1 and lead_row(lid2)["stage"] == "opted_out"


# ---- spoofed "stop": matched only by From and from Spam / failing sender checks -> suggestion only
def _no_dnc():
    with store.db() as conn:
        return conn.execute("SELECT COUNT(*) FROM dnc").fetchone()[0] == 0


def test_spoofed_stop_in_spam_is_only_suggested(db):
    lid = add_lead()
    add_msg(lid)
    res, _ = run({"INBOX": {}, "[Gmail]/Spam": {1: mail(body="Stop")}})
    assert res["stops"] == 0 and res["matched"] == 1
    row = lead_row(lid)
    assert row["stage"] != "opted_out" and row["reply_guess"] == "stop"
    assert "check" in row["reply_why"] and _no_dnc()


def test_from_match_with_failing_dmarc_is_only_suggested(db):
    lid = add_lead()
    add_msg(lid)
    hdr = {"Authentication-Results": "mx.google.com; dkim=none; spf=softfail smtp.mailfrom=lead@shop.in; dmarc=fail"}
    res, _ = run({"INBOX": {1: mail(body="Stop", extra=hdr)}})
    assert res["stops"] == 0 and lead_row(lid)["stage"] != "opted_out" and _no_dnc()


def test_foreign_authserv_id_is_not_trusted(db):
    lid = add_lead()
    add_msg(lid)
    hdr = {"Authentication-Results": "evil.example; dmarc=fail"}
    res, _ = run({"INBOX": {1: mail(body="Stop", extra=hdr)}})
    assert res["stops"] == 1 and lead_row(lid)["stage"] == "opted_out"


def test_from_match_inbox_dmarc_pass_applies(db):
    lid = add_lead()
    add_msg(lid)
    hdr = {"Authentication-Results": "mx.google.com; dkim=pass header.i=@shop.in; spf=pass; dmarc=pass"}
    res, _ = run({"INBOX": {1: mail(body="Stop", extra=hdr)}})
    assert res["stops"] == 1 and lead_row(lid)["stage"] == "opted_out"


def test_header_match_in_spam_still_applies(db):
    lid = add_lead()
    add_msg(lid)
    res, _ = run({"INBOX": {}, "[Gmail]/Spam": {1: mail(body="Stop", irt="<out1@yae>")}})
    assert res["stops"] == 1 and lead_row(lid)["stage"] == "opted_out"


# ---- review 2026-12-03: Authentication-Results parsing cannot be steered by the sender
def _ar(value):
    m = EmailMessage()
    m["Authentication-Results"] = value
    return m


def test_auth_results_sender_text_cannot_mask_a_dmarc_fail():
    # the envelope address is chosen by the sender: "dmarc=pass" inside it must not hide Google's dmarc=fail
    assert emailreplies._auth_failed(_ar("mx.google.com; dkim=none; spf=pass smtp.mailfrom=dmarc=pass@evil.example; "
                                         "dmarc=fail (p=NONE sp=NONE dis=NONE) header.from=shop.in"))
    assert emailreplies._auth_failed(_ar("mx.google.com; spf=softfail smtp.mailfrom=dkim=pass@evil.example; dmarc=none"))


def test_auth_results_forged_lower_pass_does_not_undo_google_fail():
    m = EmailMessage()
    m["Authentication-Results"] = "mx.google.com; dkim=none; spf=fail smtp.mailfrom=x@shop.in; dmarc=fail"
    m["Authentication-Results"] = "mx.google.com; dkim=pass; spf=pass; dmarc=pass"  # added by the sender
    assert emailreplies._auth_failed(m)
    assert not emailreplies._auth_failed(_ar("mx.google.com; dkim=pass header.i=@shop.in; spf=softfail; dmarc=pass"))
    assert not emailreplies._auth_failed(EmailMessage())


def test_auth_results_odd_header_does_not_crash():
    class Odd:
        def get_all(self, name):
            raise ValueError("bad header")

    assert emailreplies._auth_failed(Odd()) is True  # unreadable -> only a suggestion
    assert not emailreplies._auth_failed(_ar(";;; = ;"))
