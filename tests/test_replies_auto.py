"""Own-text and automatic-reply handling: is_ours, auto_kind, apply, AI auto_reply, repair, scan summary (no network)."""

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from reachout import config, replies, store, wa_accounts, writer

NOW = config.now_ist()
LRM = "‪"
PDF = "‬"
FIRST = ("Hi Sunrise Kids team, I'm Asha from Example Digital in Pune.\n\nI noticed your website loads slowly on phones "
         "and wanted to share two quick ideas.\n\nShall I send them?")
FOLLOW = "Just following up on my earlier message about your website, happy to share the ideas if useful."

AUTO_EXAMPLES = [
    "Thank you for contacting Sunrise Kids! Please let us know how we can help you. Meanwhile please go through our brochure",
    "Thank you for contacting us! Please let us know what services you are interested in ~1. Preschool 2.Daycare",
    "Thank you for contacting Little Oak Preschools! Please let us know how we can help you.",
    "Thank you for contacting The Maple International Preschool Baner\U0001f33b Please let us know how we can help you.\U0001f60a",
    "Welcome to The Cedar International Preschool Thank you for contacting us! \U0001f60a Admissions are OPEN",
    "\U0001f308 Welcome to Brightstar Preschool and Daycare \U0001f308 \U0001f393 Admissions Open Now! ✔️",
    "\U0001f31f Greetings from Moonbeam Learning Hub, Pune! \U0001f49c Thank you for contacting us!",
    "Thank you for visiting Tiny Stars Preschool! Please let us know how we can help you.",
    "Thanks for your message",
    "thanks for your message",
    "Thanks for your message.",
    "Thanks for your message, please whatsapp @ 9900000001 or 9900000002",
    "This business is now using a secure service from Meta to manage this chat. Click to learn more.",
    "We are currently unavailable. We will get back to you as soon as possible.",
    "Our office is closed. We will reply shortly.",
    "Messages and calls are end-to-end encrypted. No one outside of this chat can read them.",
    "Please note we're away, outside our working hours.",
]
HUMAN_EXAMPLES = ["Okay", "Yes please share", "How much?", "Not interested", "stop", "Who is this?",
                  "Thanks, we already have a website", "Thanks", "Thank you", "Thanks for your message, not interested",
                  "Thank you for your message. How much does it cost?", "Send details", ""]


@dataclass(frozen=True)
class Row:
    title: str
    preview: str
    time_text: str = "10:00 AM"
    outgoing: bool = False
    unread: int = 0


@dataclass(frozen=True)
class Chat:
    screen: str
    rows: tuple = ()
    outline: str = ""
    visibility: str = ""


class FakeWindow:
    def __init__(self, chat: Chat) -> None:
        self.chat = chat
        self.calls: list[Any] = []
        self.outlines: list[Any] = []

    def read_chat_list(self, stop_before=None, *, max_steps=80, today=None, restore=False):
        self.calls.append((stop_before, today, restore))
        return self.chat

    def save_outline(self, tag, root=""):
        self.outlines.append((tag, root))
        return "x"


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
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


def lead(conn, n=1, stage="contacted", phone=None, **extra) -> int:
    now = config.iso()
    phone = phone or f"+91980000{n:04d}"
    cur = conn.execute("INSERT INTO leads (source, name, stage, phone_e164, created_at, updated_at) "
                       "VALUES ('t', ?, ?, ?, ?, ?)", (f"Biz {n}", stage, phone, now, now))
    lid = int(cur.lastrowid or 0)
    for col, val in extra.items():
        conn.execute(f"UPDATE leads SET {col} = ? WHERE id = ?", (val, lid))
    conn.commit()
    return lid


def msg(conn, lid, kind="first", status="sent", body=FIRST, detail="") -> int:
    cur = conn.execute(
        "INSERT INTO messages (lead_id, kind, channel, body, source, status, wa_account_id, detail, created_at, sent_at) "
        "VALUES (?, ?, 'whatsapp', ?, 't', ?, 1, ?, ?, '2026-11-20T11:00:00+05:30')",
        (lid, kind, body, status, detail, config.iso()))
    conn.commit()
    return int(cur.lastrowid or 0)


def full(conn, lid) -> dict:
    return store.get_lead(conn, lid)


def status_of(conn, mid) -> tuple[str, str]:
    r = conn.execute("SELECT status, detail FROM messages WHERE id = ?", (mid,)).fetchone()
    return r["status"], r["detail"]


def ld(conn, lid) -> dict:
    return {"id": lid}


# ------------------------------------------------------------------------------------------------ is_ours
def test_is_ours_ignores_invisible_marks_and_ellipsis() -> None:
    assert replies.is_ours(LRM + FIRST.splitlines()[0] + PDF, [FIRST])
    assert replies.is_ours(LRM + "Hi Sunrise Kids team, I'm Asha from Example Dig…", [FIRST])
    assert replies.is_ours("Hi Sunrise Kids team, I'm Asha from Example Dig...", [FIRST])


def test_is_ours_follow_up_and_later_bubble() -> None:
    assert replies.is_ours(FOLLOW, [FIRST, FOLLOW])
    # a body is one bubble: a later line alone is not our preview (only the whole body or its start counts)
    assert not replies.is_ours("I noticed your website loads slowly on phones and wanted to share two quick ideas.", [FIRST])
    assert not replies.is_ours("Shall I send them?", [FIRST])
    assert not replies.is_ours("Shall I?", [FIRST])
    assert replies.is_ours(" ".join(FIRST.split()), [FIRST])


def test_is_ours_short_previews_are_not_ours() -> None:
    assert not replies.is_ours("Hi", [FIRST])
    assert not replies.is_ours("Hi Sunrise", [FIRST])
    assert not replies.is_ours("Okay", [FIRST])
    assert replies.is_ours("Ok", ["Ok"])  # equal to the whole body
    assert not replies.is_ours("anything", [])


# ------------------------------------------------------------------------------------------------ auto_kind
@pytest.mark.parametrize("text", AUTO_EXAMPLES)
def test_auto_examples(text) -> None:
    assert replies.auto_kind(text)


@pytest.mark.parametrize("text", HUMAN_EXAMPLES)
def test_human_replies_are_not_auto(text) -> None:
    assert replies.auto_kind(text) == ""


def test_auto_kind_reasons() -> None:
    assert replies.auto_kind("Thank you for contacting us!") == "automatic greeting"
    assert replies.auto_kind("This business is now using a secure service from Meta") == "WhatsApp system notice"
    assert replies.auto_kind("We are currently unavailable") == "away message"


# ------------------------------------------------------------------------------------------------ apply
def test_auto_reply_keeps_stage_and_drafts(conn) -> None:
    a = lead(conn, 1, stage="followed_up")
    msg(conn, a)
    draft = msg(conn, a, kind="follow_up", status="draft", body="draft text")
    text = AUTO_EXAMPLES[0]
    with conn:
        assert replies.apply(conn, ld(conn, a), text, NOW) == "auto"
    got = full(conn, a)
    assert got["stage"] == "followed_up" and got["reply_guess"] == "auto_reply"
    assert got["reply_snippet"] == text[:300] and got["reply_channel"] == "whatsapp" and got["reply_at"]
    assert got["reply_why"] == "automatic greeting" and got["outcome_at"] is None
    assert status_of(conn, draft)[0] == "draft"
    with conn:
        assert replies.apply(conn, ld(conn, a), text, NOW) == "same"
        assert replies.apply(conn, ld(conn, a), "Thanks for your message", NOW) == "auto"
    assert full(conn, a)["reply_snippet"] == "Thanks for your message"
    assert "automatic WhatsApp reply (kept in follow-ups)" in [r["msg"] for r in conn.execute("SELECT msg FROM log")][0]


def test_auto_then_a_real_reply_becomes_replied(conn) -> None:
    a = lead(conn, 1)
    msg(conn, a)
    draft = msg(conn, a, kind="follow_up", status="draft", body="draft text")
    with conn:
        replies.apply(conn, ld(conn, a), AUTO_EXAMPLES[1], NOW)
        assert replies.apply(conn, ld(conn, a), "Yes please share", NOW) == "new"
    got = full(conn, a)
    assert got["stage"] == "replied" and got["reply_guess"] == "" and got["reply_snippet"] == "Yes please share"
    assert status_of(conn, draft) == ("rejected", "lead answered")


def test_own_text_is_never_a_reply_even_with_outgoing_false(conn) -> None:
    a = lead(conn, 1)
    msg(conn, a)
    with conn:
        assert replies.apply(conn, ld(conn, a), LRM + FIRST[:60] + PDF, NOW) == "kept"
    assert full(conn, a)["stage"] == "contacted"


def test_scanner_replied_lead_with_new_auto_text_goes_back(conn) -> None:
    # the stored reply was our own text / an automatic one (a leftover of the old scanner): the newest auto text moves it back
    a = lead(conn, 1, stage="replied", reply_channel="whatsapp", reply_snippet=AUTO_EXAMPLES[7], reply_guess="unclear")
    msg(conn, a)
    msg(conn, a, kind="follow_up", body=FOLLOW)
    with conn:
        assert replies.apply(conn, ld(conn, a), AUTO_EXAMPLES[2], NOW) == "auto"
    got = full(conn, a)
    assert got["stage"] == "followed_up" and got["reply_guess"] == "auto_reply" and got["outcome_at"] is None


def test_real_reply_is_not_undone_by_a_later_auto_text(conn) -> None:
    a = lead(conn, 1, stage="replied", reply_channel="whatsapp", reply_snippet="Okay", reply_guess="unclear")
    msg(conn, a)
    with conn:
        assert replies.apply(conn, ld(conn, a), AUTO_EXAMPLES[2], NOW) == "kept"
    got = full(conn, a)
    assert got["stage"] == "replied" and got["reply_snippet"] == "Okay"


def test_stop_text_beats_auto_patterns(conn) -> None:
    a = lead(conn, 1)
    msg(conn, a)
    with conn:
        assert replies.apply(conn, ld(conn, a), "stop", NOW) == "stop"
    assert full(conn, a)["stage"] == "opted_out"


@pytest.mark.parametrize("text", ["Thank you for contacting, but we are not interested", "Welcome to call us at 5pm",
                                  "Thanks for your message, please send the price", "Thanks for reaching out",
                                  "Thank you for your message and the offer", "If you'd rather not hear from me, just reply"])
def test_more_human_replies_are_not_auto(text) -> None:
    assert replies.auto_kind(text) == ""


def test_short_line_of_our_body_does_not_make_a_human_reply_ours() -> None:
    body = "Hi A team,\n\nThank you for your time\n\nRegards\nAsha\n\n" + FIRST
    for t in ("Thank you for your time", "Regards", "Asha", "Thank you", "stop"):
        assert not replies.is_ours(t, [body])


def test_user_decided_lead_is_untouched(conn) -> None:
    a = lead(conn, 1, stage="interested", reply_channel="whatsapp", outcome_at=config.iso())
    msg(conn, a)
    with conn:
        assert replies.apply(conn, ld(conn, a), AUTO_EXAMPLES[0], NOW) == "kept"
    assert full(conn, a)["stage"] == "interested"


# ------------------------------------------------------------------------------------------------ prior_stage
def test_prior_stage(conn) -> None:
    a = lead(conn, 1, stage="replied")
    msg(conn, a)
    assert replies.prior_stage(conn, a) == "contacted"
    msg(conn, a, kind="follow_up", status="check_manually", body=FOLLOW)
    assert replies.prior_stage(conn, a) == "followed_up"
    b = lead(conn, 2, stage="replied")
    msg(conn, b, status="check_manually")
    assert replies.prior_stage(conn, b) == "check_manually"
    c = lead(conn, 3, stage="replied")
    msg(conn, c)
    msg(conn, c, kind="follow_up", status="draft", body=FOLLOW)
    assert replies.prior_stage(conn, c) == "contacted"


# ------------------------------------------------------------------------------------------------ AI auto_reply
def test_ai_auto_reply_moves_scanner_lead_back_and_restores_followup(conn, monkeypatch) -> None:
    a = lead(conn, 1, stage="replied", reply_channel="whatsapp", reply_snippet="तुमच्या Admissions open")
    msg(conn, a)
    fu = msg(conn, a, kind="follow_up", status="rejected", body=FOLLOW, detail="lead answered")
    b = lead(conn, 2, stage="replied", reply_channel="whatsapp", reply_snippet="Okay")
    msg(conn, b)
    c = lead(conn, 3, stage="replied", reply_channel="whatsapp", reply_snippet="decided", outcome_at=config.iso())
    msg(conn, c)
    answers = {"Okay": ("interested", "agrees")}
    monkeypatch.setattr(writer, "classify_reply", lambda s, o, r: answers.get(r, ("auto_reply", "admissions blast")))
    done, errors = replies.classify_pending(lambda: store.connect(store.DB_PATH), {})
    assert (done, errors) == (2, 0)
    got = full(conn, a)
    assert got["stage"] == "contacted" and got["reply_guess"] == "auto_reply" and got["reply_why"] == "admissions blast"
    assert status_of(conn, fu) == ("draft", "restored after reply clean-up")
    assert full(conn, b)["stage"] == "replied" and full(conn, b)["reply_guess"] == "interested"
    assert full(conn, c)["stage"] == "replied"


def test_ai_auto_reply_does_not_override_a_changed_snippet(conn, monkeypatch) -> None:
    a = lead(conn, 1, stage="replied", reply_channel="whatsapp", reply_snippet="first text")
    msg(conn, a)

    def late(s, o, r):
        conn.execute("UPDATE leads SET reply_snippet = 'newer text' WHERE id = ?", (a,))
        conn.commit()
        return "auto_reply", "x"

    monkeypatch.setattr(writer, "classify_reply", late)
    replies.classify_pending(lambda: store.connect(store.DB_PATH), {})
    assert full(conn, a)["stage"] == "replied" and full(conn, a)["reply_guess"] == ""


# ------------------------------------------------------------------------------------------------ repair
def seeded(conn) -> dict:
    ids: dict[str, int] = {}
    ours = lead(conn, 1, stage="replied", reply_channel="whatsapp", reply_snippet=LRM + FIRST[:100],
                reply_at="2026-11-27T11:17:00+05:30", reply_guess="unclear", reply_why="greeting")
    ids["ours"] = ours
    msg(conn, ours)
    ids["ours_fu"] = msg(conn, ours, kind="follow_up", status="rejected", body=FOLLOW, detail="lead answered")
    ids["ours_sent"] = msg(conn, ours, kind="follow_up", status="rejected", body="old", detail="rejected by you")
    ours2 = lead(conn, 2, stage="replied", reply_channel="whatsapp", reply_snippet=FOLLOW,
                 reply_at="2026-11-28T09:00:00+05:30")
    ids["ours2"] = ours2
    msg(conn, ours2)
    msg(conn, ours2, kind="follow_up", body=FOLLOW)
    auto = lead(conn, 3, stage="replied", reply_channel="whatsapp", reply_snippet=AUTO_EXAMPLES[2],
                reply_at="2026-11-28T10:00:00+05:30")
    ids["auto"] = auto
    msg(conn, auto, status="check_manually")
    real = lead(conn, 4, stage="replied", reply_channel="whatsapp", reply_snippet="Okay", reply_guess="unclear",
                reply_at="2026-11-28T10:00:00+05:30")
    ids["real"] = real
    msg(conn, real)
    decided = lead(conn, 5, stage="replied", reply_channel="whatsapp", reply_snippet=AUTO_EXAMPLES[0],
                   outcome_at="2026-11-29T10:00:00+05:30")
    ids["decided"] = decided
    msg(conn, decided)
    email = lead(conn, 6, stage="replied", reply_channel="email", reply_snippet=AUTO_EXAMPLES[0])
    ids["email"] = email
    # a lead whose follow-up already has a fresh draft: the rejected one stays rejected
    busy = lead(conn, 7, stage="replied", reply_channel="whatsapp", reply_snippet=FIRST[:60],
                reply_at="2026-11-29T10:00:00+05:30")
    msg(conn, busy)
    ids["busy_old"] = msg(conn, busy, kind="follow_up", status="rejected", body=FOLLOW, detail="lead answered")
    ids["busy_new"] = msg(conn, busy, kind="follow_up", status="draft", body="newer draft")
    ids["busy"] = busy
    conn.execute("INSERT INTO lessons (id, market, text, status, created_at) VALUES (1, 'india', 'wrong', 'on', "
                 "'2026-11-27T14:20:45')")
    conn.execute("INSERT INTO lessons (id, market, text, status, created_at) VALUES (2, 'india', 'older', 'on', "
                 "'2026-11-20T14:20:45')")
    conn.execute("INSERT INTO lessons (id, market, text, status, created_at) VALUES (3, 'india', 'user off', 'off', "
                 "'2026-11-28T14:20:45')")
    conn.commit()
    return ids


def test_repair_exact_counts_and_idempotent(conn) -> None:
    ids = seeded(conn)
    sent_before = conn.execute("SELECT id, status, body FROM messages WHERE status = 'sent' ORDER BY id").fetchall()
    out = replies.repair_false_replies(conn, NOW)
    conn.commit()
    assert out == {"ours": 3, "auto": 1, "real": 1, "followups": 1, "lessons": 1}
    g = full(conn, ids["ours"])
    assert g["stage"] == "contacted" and g["reply_snippet"] == "" and g["reply_at"] is None
    assert g["reply_guess"] == "" and g["reply_why"] == "" and g["reply_channel"] == ""
    assert full(conn, ids["ours2"])["stage"] == "followed_up"
    a = full(conn, ids["auto"])
    assert (a["stage"], a["reply_guess"], a["reply_why"], a["reply_snippet"]) == \
        ("check_manually", "auto_reply", "automatic greeting", AUTO_EXAMPLES[2])
    r = full(conn, ids["real"])
    assert (r["stage"], r["reply_guess"], r["reply_snippet"]) == ("replied", "", "Okay")  # unclear cleared for the AI
    assert full(conn, ids["decided"])["stage"] == "replied"
    assert full(conn, ids["email"])["stage"] == "replied"
    assert status_of(conn, ids["ours_fu"]) == ("draft", "restored after reply clean-up")
    assert status_of(conn, ids["ours_sent"]) == ("rejected", "rejected by you")
    assert status_of(conn, ids["busy_old"]) == ("rejected", "lead answered")
    assert status_of(conn, ids["busy_new"])[0] == "draft"
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE status = 'approved'").fetchone()[0] == 0
    assert conn.execute("SELECT id, status, body FROM messages WHERE status = 'sent' ORDER BY id").fetchall() == sent_before
    assert {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM lessons")} == {1: "off", 2: "on", 3: "off"}
    logs = [r["msg"] for r in conn.execute("SELECT msg FROM log WHERE msg LIKE 'reply clean-up:%'")]
    assert logs == ["reply clean-up: 3 were our own messages, 1 automatic replies, 1 real replies kept, "
                    "1 follow-ups back to draft, 1 lessons turned off (learned from wrong replies)"]
    snapshot = [tuple(r) for r in conn.execute("SELECT * FROM leads ORDER BY id")]
    msgs = [tuple(r) for r in conn.execute("SELECT * FROM messages ORDER BY id")]
    again = replies.repair_false_replies(conn, NOW)
    conn.commit()
    assert again == {"ours": 0, "auto": 0, "real": 1, "followups": 0, "lessons": 0}
    assert [tuple(r) for r in conn.execute("SELECT * FROM leads ORDER BY id")] == snapshot
    assert [tuple(r) for r in conn.execute("SELECT * FROM messages ORDER BY id")] == msgs
    assert conn.execute("SELECT COUNT(*) FROM log WHERE msg LIKE 'reply clean-up:%'").fetchone()[0] == 1


def test_repair_does_nothing_and_logs_nothing_when_all_real(conn) -> None:
    a = lead(conn, 1, stage="replied", reply_channel="whatsapp", reply_snippet="Okay", reply_at=config.iso())
    msg(conn, a)
    conn.execute("INSERT INTO lessons (market, text, status, created_at) VALUES ('india', 't', 'on', '2026-11-29T00:00:00')")
    conn.commit()
    assert replies.repair_false_replies(conn, NOW) == {"ours": 0, "auto": 0, "real": 1, "followups": 0, "lessons": 0}
    assert conn.execute("SELECT COUNT(*) FROM log").fetchone()[0] == 0
    assert conn.execute("SELECT status FROM lessons").fetchone()[0] == "on"


def test_repair_does_not_stamp_outcome_at(conn) -> None:
    ids = seeded(conn)
    replies.repair_false_replies(conn, NOW)
    for key in ("ours", "ours2", "auto"):
        assert full(conn, ids[key])["outcome_at"] is None


# ------------------------------------------------------------------------------------------------ scan_number
def scan(conn, rows, *, visibility="", restore=False, ai=False, today=date(2026, 11, 26)):
    acc = wa_accounts.get(conn, 1)
    win = FakeWindow(Chat("ready", tuple(rows), visibility=visibility))
    return replies.scan_number(win, acc, {}, today=today, ai=ai, restore=restore), win


def test_scan_ours_auto_real_and_summary(conn) -> None:
    wa_accounts.add(conn)
    own = lead(conn, 1)
    msg(conn, own)
    typed = lead(conn, 2)
    msg(conn, typed)
    auto = lead(conn, 3)
    msg(conn, auto)
    real = lead(conn, 4)
    msg(conn, real)
    out, win = scan(conn, [
        Row("+91 98000 00001", LRM + FIRST[:70] + "…" + PDF),  # our text, tick missed
        Row("+91 98000 00002", "Something I typed on my phone", outgoing=True),
        Row("+91 98000 00003", AUTO_EXAMPLES[7]),
        Row("+91 98000 00004", "Yes please share"),
    ])
    assert win.calls == [(date(2026, 11, 19), date(2026, 11, 26), False)]
    assert (out["ours"], out["auto"], out["new"], out["already"]) == (2, 1, 1, 0)
    assert out["text"] == ("WhatsApp 1: 4 chats read, 2 our message last, 1 new replies, 1 auto-replies, 0 said stop, "
                           "0 already marked")
    assert [full(conn, i)["stage"] for i in (own, typed, auto, real)] == ["contacted", "contacted", "contacted", "replied"]
    assert full(conn, auto)["reply_guess"] == "auto_reply"
    again, _ = scan(conn, [Row("+91 98000 00003", AUTO_EXAMPLES[7]), Row("+91 98000 00004", "Yes please share")])
    assert (again["auto"], again["new"], again["already"]) == (1, 0, 1)


def test_scan_restore_flag_and_minimised_window(conn) -> None:
    wa_accounts.add(conn)
    a = lead(conn, 1)
    msg(conn, a)
    out, win = scan(conn, [Row("+91 98000 00001", "hello")], visibility="hidden", restore=True)
    assert win.calls[0][2] is True and out["visibility"] == "hidden"
    assert out["text"].endswith("window minimised - only the top 1 chats read")


def test_scan_old_reader_without_restore_option(conn) -> None:
    wa_accounts.add(conn)
    a = lead(conn, 1)
    msg(conn, a)

    class Old:
        def read_chat_list(self, stop_before=None, *, max_steps=80, today=None):
            return Chat("ready", (Row("+91 98000 00001", "hello"),))

    out = replies.scan_number(Old(), wa_accounts.get(conn, 1), {}, today=date(2026, 11, 26), ai=False, restore=True)
    assert out["new"] == 1


def test_scan_tick_icons_not_recognised_saves_outline(conn) -> None:
    wa_accounts.add(conn)
    rows = []
    for n in range(1, 6):
        lid = lead(conn, n)
        msg(conn, lid)
        rows.append(Row(f"+91 98000 0000{n}", LRM + FIRST[:50]))
    out, win = scan(conn, rows)
    assert win.outlines == [("chatlist-noticks", "#pane-side")]
    assert out["ours"] == 5 and out["text"].endswith("tick icons not recognised - outline saved")


def test_scan_no_outline_when_ticks_are_seen(conn) -> None:
    wa_accounts.add(conn)
    rows = []
    for n in range(1, 7):
        lid = lead(conn, n)
        msg(conn, lid)
        rows.append(Row(f"+91 98000 0000{n}", FIRST[:50], outgoing=(n == 1)))
    out, win = scan(conn, rows)
    assert win.outlines == [] and "tick icons" not in out["text"]


def test_our_text_to_another_business_is_not_a_reply(conn) -> None:
    wa_accounts.add(conn)
    a = lead(conn, 1)
    msg(conn, a)
    b = lead(conn, 2)
    msg(conn, b, body="Hi Other Biz team, I'm Asha from Example Digital. A longer message about their listing.")
    assert replies.is_ours("Hi Other Biz team, I'm Asha from Example Digital. A longer m\u2026", replies.sent_bodies(conn, a))
    [cand_a] = [x for x in replies.candidates(conn, 1, 1)[0] if x["id"] == a]
    assert cand_a["bodies"][0] == FIRST and len(cand_a["bodies"]) == 2
    out, _ = scan(conn, [Row("+91 98000 00001", "Hi Other Biz team, I'm Asha from Example Digital. A longer m\u2026")])
    assert out["ours"] == 1 and full(conn, a)["stage"] == "contacted"


def test_repair_moves_back_stored_call_rows_but_not_user_decided_or_real(conn) -> None:
    call = lead(conn, 1, stage="replied", reply_channel="whatsapp", reply_snippet="Missed voice call",
                reply_at="2026-11-29T10:00:00+05:30")
    msg(conn, call)
    fu = msg(conn, call, kind="follow_up", status="rejected", body="follow", detail="lead answered")
    plain = lead(conn, 2, stage="replied", reply_channel="whatsapp", reply_snippet="Voice call",
                 reply_at="2026-11-29T10:00:00+05:30")
    msg(conn, plain)
    decided = lead(conn, 3, stage="replied", reply_channel="whatsapp", reply_snippet="Missed video call",
                   outcome_at=config.iso())
    msg(conn, decided)
    real = lead(conn, 4, stage="replied", reply_channel="whatsapp", reply_snippet="Video call tomorrow at 5?")
    msg(conn, real)
    out = replies.repair_false_replies(conn, NOW)
    conn.commit()
    assert out == {"ours": 0, "auto": 2, "real": 1, "followups": 1, "lessons": 0}
    for lid, text in ((call, "Missed voice call"), (plain, "Voice call")):
        g = full(conn, lid)
        assert (g["stage"], g["reply_guess"], g["reply_why"], g["reply_snippet"]) == \
            ("contacted", "auto_reply", "call, not a text", text)
    assert status_of(conn, fu) == ("draft", "restored after reply clean-up")
    assert full(conn, decided)["stage"] == "replied" and full(conn, decided)["reply_guess"] == ""
    assert full(conn, real)["stage"] == "replied"
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE status = 'approved'").fetchone()[0] == 0
    assert replies.repair_false_replies(conn, NOW)["auto"] == 0  # second start: nothing
