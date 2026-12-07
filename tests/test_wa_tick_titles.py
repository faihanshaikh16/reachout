"""WhatsApp Web's tick icons that carry only an svg <title> (ic-done-all ...): chat-list reading, outline, summary,
self-heal of our own message stored as a reply. Page tests skip when no Playwright browser is available."""

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from reachout import config, helpdesk, replies, store, wa_accounts, whatsapp

TODAY = date(2026, 11, 30)
FIRST = ("Hi Sunrise Kids team, I'm Asha from Example Digital in Pune.\n\nI noticed your website loads slowly on phones "
         "and wanted to share two quick ideas.\n\nShall I send them?")
TYPED = "If you're thinking about getting a website, I'd be happy to share a few ideas for a simple website."


def _svg(title: str) -> str:
    return f'<svg><title>{title}</title><path d="M0 0"/></svg>'


def _row(i: int, title: str, preview: str, *, status: str = "", symbol: str = "", pinned: str = "",
         time: str = "10:42 AM") -> str:
    status_html = ""
    if status or symbol or preview:
        status_html = ('<span data-testid="last-msg-status">'
                       + (f"<div><span>{_svg(status)}</span></div>" if status else "")
                       + (f'<div data-testid="chat-msg-symbol"><span>{_svg(symbol)}</span></div>' if symbol else "")
                       + (f"<span>{preview}</span>" if preview else "") + "</span>")
    return (f'<div role="row" data-testid="list-item-{i}"><div role="gridcell"><div data-testid="cell-frame-container">'
            f'<div data-testid="cell-frame-title"><span title="{title}">{title}</span></div>'
            f'<div data-testid="cell-frame-primary-detail"><span data-testid="chat-list-timestamp"><span>{time}</span></span></div>'
            f'<div data-testid="cell-frame-secondary"><div>{status_html}</div>'
            f'<div role="gridcell">{pinned}</div></div></div></div></div>')


PINNED = f'<div aria-label="Pinned chat"><span>{_svg("ic-push-pin")}</span></div>'
ROWS = [
    _row(0, "Alpha", "we wrote this", status="ic-done-all"),
    _row(1, "Bravo", "second text", status="ic-done"),
    _row(2, "Charlie", "third text", status="ic-schedule"),
    _row(3, "Delta", "their answer"),
    _row(4, "Echo", "a photo", symbol="ic-image"),
    _row(5, "Foxtrot", "pinned answer", pinned=PINNED),
    _row(6, "Golf", "pinned ours", status="ic-done-all", pinned=PINNED),
    _row(7, "Pune Group", "Raj: hello all"),
    _row(8, "Hotel", "photo ours", status="ic-done-all", symbol="ic-image"),
    _row(9, "India", "mystery", status="ic-foo-bar"),
]


@pytest.fixture(scope="module")
def page():
    sync_api = pytest.importorskip("playwright.sync_api")
    try:
        pw = sync_api.sync_playwright().start()
        browser = pw.chromium.launch()
    except Exception as exc:
        pytest.skip(f"no Playwright browser: {exc}")
    pg = browser.new_page()
    yield pg
    browser.close()
    pw.stop()


def _wa(tmp_path: Path, page: Any) -> "whatsapp.WhatsApp":
    wa = whatsapp.WhatsApp(tmp_path / "wa-profile", browser_channel="", base_url="about:blank", headless=True)
    wa._page = page
    return wa


def _load(page: Any, rows: list[str]) -> None:
    page.set_content('<html><body><div id="pane-side"><div role="grid" aria-label="Chat list">'
                     + "".join(rows) + "</div></div></body></html>")


def test_title_only_ticks_are_outgoing_and_noise_is_not(page, tmp_path):
    _load(page, ROWS)
    got = {r.title: r for r in _wa(tmp_path, page).read_chat_list(today=TODAY).rows}
    assert len(got) == 10
    for name in ("Alpha", "Bravo", "Charlie", "Golf", "Hotel"):
        assert got[name].outgoing, name
    for name in ("Delta", "Echo", "Foxtrot", "Pune Group", "India"):
        assert not got[name].outgoing, name
    assert got["Pune Group"].preview == "Raj: hello all" and got["Delta"].preview == "their answer"
    assert got["Alpha"].status_icons == ("ic-done-all",) and "ic-done-all" in got["Alpha"].icons
    assert got["Echo"].status_icons == () and got["Foxtrot"].status_icons == ()  # symbol / pin never count
    assert got["Hotel"].status_icons == ("ic-done-all",)
    assert got["India"].status_icons == ("ic-foo-bar",)


def test_tick_names_match_whole_tokens(page, tmp_path):
    incoming = ["ic-sticker", "ic-checklist", "ic-check-circle", "ic-timer"]
    outgoing = ["ic-done-all", "ic-done", "msg-dblcheck", "ic-schedule", "ic-access-time"]
    _load(page, [_row(i, f"N{i}", "text", status=n) for i, n in enumerate(incoming + outgoing)])
    got = {r.title: r for r in _wa(tmp_path, page).read_chat_list(today=TODAY).rows}
    for i, n in enumerate(incoming):
        assert not got[f"N{i}"].outgoing, n
    for i, n in enumerate(outgoing, start=len(incoming)):
        assert got[f"N{i}"].outgoing, n


def test_wds_ic_status_names(page, tmp_path):
    ours = ["wds-ic-read", "wds-ic-delivered", "wds-ic-sent", "ic-sent", "wds-ic-pending"]
    notours = ["ic-push-pin", "ic-phone-callback-filled", "ic-sticker", "ic-lock", "ic-mute", "ic-checklist",
               "ic-read-circle"]
    _load(page, [_row(i, f"N{i}", "text", status=n) for i, n in enumerate(ours + notours)])
    got = {r.title: r for r in _wa(tmp_path, page).read_chat_list(today=TODAY).rows}
    for i, n in enumerate(ours):
        assert got[f"N{i}"].outgoing, n
    for i, n in enumerate(notours, start=len(ours)):
        assert not got[f"N{i}"].outgoing, n


def test_old_label_rules_still_work(page, tmp_path):
    row = ('<div role="row"><span title="Legacy">Legacy</span><div>10:42 AM</div><div>'
           '<span data-testid="last-msg-status"><span aria-label=" Delivered "></span><span>hello</span></span></div></div>')
    _load(page, [row])
    assert _wa(tmp_path, page).read_chat_list(today=TODAY).rows[0].outgoing


def test_outline_shows_icon_titles_and_masks_text(page):
    _load(page, [_row(0, "Secret Name Ltd", "private words here", status="ic-done-all"),
                 _row(1, "Other", "x", status="Hello, this is a message!")])
    outline = page.evaluate(whatsapp._JS_OUTLINE, "#pane-side")
    assert '[title "ic-done-all"]' in outline
    assert "Secret" not in outline and "private" not in outline
    assert "Hello" not in outline and "[text 25 chars]" in outline  # non-name title text stays masked
    assert "[text 18 chars]" in outline  # preview masked as before


@dataclass(frozen=True)
class R:
    title: str
    preview: str
    time_text: str = "10:00 AM"
    outgoing: bool = False
    unread: int = 0
    icons: tuple = ()
    status_icons: tuple = ()


@dataclass(frozen=True)
class Chat:
    screen: str
    rows: tuple = ()
    outline: str = ""
    visibility: str = ""


class Win:
    def __init__(self, rows) -> None:
        self.chat = Chat("ready", tuple(rows))
        self.outlines: list[Any] = []

    def read_chat_list(self, stop_before=None, *, max_steps=80, today=None, restore=False):
        return self.chat

    def save_outline(self, tag, root=""):
        self.outlines.append(tag)
        return "x"


@pytest.fixture
def conn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("REACHOUT_DATA_DIR", str(tmp_path))
    path = tmp_path / "reachout.db"
    store.init(path)
    monkeypatch.setattr(store, "DB_PATH", path)
    connection = store.connect(path)
    yield connection
    connection.close()


def lead(conn, n, stage="contacted", **extra) -> int:
    now = config.iso()
    cur = conn.execute("INSERT INTO leads (source, name, stage, phone_e164, created_at, updated_at) "
                       "VALUES ('t', ?, ?, ?, ?, ?)", (f"Biz {n}", stage, f"+91980000{n:04d}", now, now))
    lid = int(cur.lastrowid or 0)
    for col, val in extra.items():
        conn.execute(f"UPDATE leads SET {col} = ? WHERE id = ?", (val, lid))
    conn.execute("INSERT INTO messages (lead_id, kind, channel, body, source, status, wa_account_id, detail, created_at, "
                 "sent_at) VALUES (?, 'first', 'whatsapp', ?, 't', 'sent', 1, '', ?, '2026-11-20T11:00:00+05:30')",
                 (lid, FIRST, now))
    conn.commit()
    return lid


def scan(rows):
    with store.db() as c:
        acc = wa_accounts.get(c, 1)
    win = Win(rows)
    return replies.scan_number(win, acc, {}, today=TODAY, ai=False), win


def test_summary_lists_unknown_icons(conn):
    wa_accounts.add(conn)
    for i in range(1, 7):
        lead(conn, i)
    rows = [R(f"+91 98000 0000{i}", FIRST[:70] + "...", status_icons=("ic-foo", "ic-bar") if i < 6 else ("ic-foo",))
            for i in range(1, 7)]
    out, win = scan(rows)
    assert out["text"].endswith("tick icons not recognised (icons seen: ic-foo, ic-bar) - outline saved")
    assert win.outlines == ["chatlist-noticks"]
    hits = [e for e in helpdesk.KNOWN if e["pattern"].search(out["text"])]
    assert any(e["id"] == "wa_chatlist_noticks" for e in hits)


def test_self_heal_clears_own_typed_message(conn):
    wa_accounts.add(conn)
    happy = lead(conn, 1, reply_snippet=TYPED, reply_channel="whatsapp", reply_guess="auto_reply",
                 reply_why="automatic greeting", reply_at=config.iso())
    real = lead(conn, 2, stage="replied", reply_snippet="Yes please share", reply_channel="whatsapp",
                reply_at=config.iso())
    textonly = lead(conn, 3, reply_snippet=FIRST[:60], reply_channel="whatsapp", reply_guess="auto_reply")
    typed_replied = lead(conn, 4, stage="replied", reply_snippet=TYPED, reply_channel="whatsapp", reply_at=config.iso())
    conn.execute("INSERT INTO messages (lead_id, kind, channel, body, source, status, wa_account_id, created_at) "
                 "VALUES (?, 'follow_up', 'whatsapp', 'f', 't', 'sent', 1, ?)", (typed_replied, config.iso()))
    conn.commit()
    out, _ = scan([
        R("+91 98000 00001", TYPED[:60] + "…", outgoing=True, status_icons=("ic-done-all",)),
        R("+91 98000 00002", "Yes please share"),  # incoming real reply: untouched
        R("+91 98000 00003", FIRST[:60] + "…"),  # our text by text match only, NO icon: not cleared
        R("+91 98000 00004", TYPED, outgoing=True),
    ])
    with store.db() as db:
        h = store.get_lead(db, happy)
        assert h["reply_snippet"] == "" and h["reply_guess"] == "" and h["reply_channel"] == "" and h["stage"] == "contacted"
        r = store.get_lead(db, real)
        assert r["stage"] == "replied" and r["reply_snippet"] == "Yes please share"
        t = store.get_lead(db, textonly)
        assert t["reply_snippet"] == FIRST[:60] and t["reply_guess"] == "auto_reply"
        p = store.get_lead(db, typed_replied)
        assert p["stage"] == "followed_up" and p["reply_snippet"] == ""
    assert out["cleared"] == 2 and "2 earlier replies were our own messages - cleared" in out["text"]


def test_self_heal_skips_user_decided_lead(conn):
    wa_accounts.add(conn)
    done = lead(conn, 1, stage="replied", reply_snippet=TYPED, reply_channel="whatsapp", outcome_at=config.iso())
    out, _ = scan([R("+91 98000 00001", TYPED, outgoing=True, status_icons=("ic-done-all",))])
    assert out["cleared"] == 0
    with store.db() as db:
        assert store.get_lead(db, done)["reply_snippet"] == TYPED


def test_call_symbol_is_read_and_call_row_is_not_a_reply(page, tmp_path):
    _load(page, [_row(0, "Call", "Voice call", symbol="ic-phone-callback-filled"),
                 _row(1, "Voice", "0:12", symbol="wds-ic-microphone"),
                 _row(2, "Pic", "Photo", symbol="ic-image")])
    got = {r.title: r for r in _wa(tmp_path, page).read_chat_list(today=TODAY).rows}
    assert got["Call"].symbol_icons == ("ic-phone-callback-filled",) and got["Call"].status_icons == ()
    assert not any(r.outgoing for r in got.values())
    ld = {"bodies": [FIRST]}
    assert not replies.is_reply(got["Call"], ld, TODAY)
    assert replies.is_reply(got["Voice"], ld, TODAY) and replies.is_reply(got["Pic"], ld, TODAY)
