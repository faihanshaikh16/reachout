"""The WhatsApp page scripts (finding our bubble by its text, our tick icons, the outline) on small fake chat pages
in headless Chromium. Skipped when no Playwright browser is available."""

import threading

import pytest

from reachout import whatsapp

CHAT = """<html><body>
<div id="pane-side"><span>hi happy rootz team, i'm asha from careweb in pune. your site</span></div>
<div id="main"><header><span title="Happy Rootz">Happy Rootz</span></header>
  <div role="application">
    {rows}
  </div>
  <footer><div contenteditable="true" role="textbox">{compose}</div></footer>
</div></body></html>"""
ROW = ('<div role="row"><div data-id="true_x_1"><span><span>{text}</span></span>'
       '<span data-icon="{icon}" aria-label=" {label} "></span></div></div>')
TEXT = "Hi Happy Rootz team, I'm Asha from CareWeb in Pune. Your site opens without the padlock."


@pytest.fixture(scope="module")
def page():
    sync_api = pytest.importorskip("playwright.sync_api")
    try:
        pw = sync_api.sync_playwright().start()
        browser = pw.chromium.launch()
    except Exception as exc:  # no browser installed on this machine
        pytest.skip(f"no Playwright browser: {exc}")
    pg = browser.new_page()
    yield pg
    browser.close()
    pw.stop()


def test_bubble_is_found_by_text_outside_chat_list_and_typing_box(page):
    probe = whatsapp._probe(TEXT)
    page.set_content(CHAT.format(rows="", compose=TEXT))  # only in the chat list and the typing box
    assert page.evaluate(whatsapp._JS_FIND, probe)["count"] == 0
    page.set_content(CHAT.format(rows=ROW.format(text=TEXT, icon="msg-dblcheck", label="Delivered"), compose=""))
    info = page.evaluate(whatsapp._JS_FIND, probe)
    assert info["count"] == 1 and "msg-dblcheck" in info["icons"] and "Delivered" in info["labels"]
    assert page.evaluate(whatsapp._JS_TICKS) == 1


def test_pending_bubble_and_outline(page):
    page.set_content(CHAT.format(rows=ROW.format(text=TEXT, icon="msg-time", label="Pending"), compose=""))
    info = page.evaluate(whatsapp._JS_FIND, whatsapp._probe(TEXT))
    assert info["count"] == 1 and "msg-time" in info["icons"]
    assert page.evaluate(whatsapp._JS_TICKS) == 0  # a clock is not a tick
    outline = page.evaluate(whatsapp._JS_OUTLINE)
    assert 'data-icon="msg-time"' in outline and "padlock" not in outline  # structure only, no message text


def test_two_windows_share_one_driver_in_one_thread(tmp_path):
    pytest.importorskip("playwright.sync_api")
    outcome: list[BaseException | str] = []

    def body() -> None:  # its own thread: the module's `page` fixture keeps a driver running in the main one
        first = whatsapp.WhatsApp(tmp_path / "wa-profile-1", browser_channel="", headless=True)
        second = whatsapp.WhatsApp(tmp_path / "wa-profile-2", browser_channel="", headless=True)
        try:
            try:
                page_one = first._ensure_browser()
            except Exception as exc:  # no browser installed on this machine
                outcome.append(f"no Playwright browser: {exc}")
                return
            page_two = second._ensure_browser()
            assert first.is_open and second.is_open and page_one is not page_two
            assert page_one.title() is not None and page_two.title() is not None
            first.close()
            assert not first.is_open and second.is_open
            assert page_two.title() is not None  # closing one window leaves the other (and the driver) working
            first.close()  # twice is fine
        except BaseException as exc:  # noqa: BLE001 - handed to the test thread
            outcome.append(exc)
        finally:
            first.close()
            second.close()
            whatsapp.shutdown()
            whatsapp.shutdown()

    thread = threading.Thread(target=body)
    thread.start()
    thread.join(120)
    if outcome and isinstance(outcome[0], str):
        pytest.skip(outcome[0])
    assert not outcome, outcome


# ------------------------------------------------------------------------------------------------ chat list (read-only)
from datetime import date  # noqa: E402

TODAY = date(2026, 11, 26)  # a Thursday


def test_parse_row_time():
    p = whatsapp.parse_row_time
    assert p("10:42 AM", TODAY) == TODAY and p("22:10", TODAY) == TODAY and p("9:05 pm", TODAY) == TODAY
    assert p("Yesterday", TODAY) == date(2026, 11, 25)
    assert p("Tuesday", TODAY) == date(2026, 11, 24)
    assert p("Thursday", TODAY) == date(2026, 11, 19)  # same weekday = a week ago, never today
    assert p("Friday", TODAY) == date(2026, 11, 20)
    assert p("11/13/2026", TODAY) == date(2026, 11, 13) and p("11/13/26", TODAY) == date(2026, 11, 13)
    for bad in ("", "soon", "13/45/2026", "Typing...", "12"):
        assert p(bad, TODAY) is None


def _time_label(i: int) -> str:
    if i < 5:
        return "10:42 AM"
    if i < 10:
        return "Yesterday"
    if i < 20:
        return "Tuesday"
    return "11/13/2026"


def _chat_list_page(n: int = 40) -> str:
    return """<html><body style="margin:0">
<div id="pane-side" style="height:400px;overflow-y:auto;position:relative"><div id="spacer" style="height:%dpx;position:relative"></div></div>
<script>
(() => {
window.__clicks = 0;
document.addEventListener('click', () => { window.__clicks++; }, true);
const N = %d, H = 72, pane = document.getElementById('pane-side'), spacer = document.getElementById('spacer');
const labels = %s;
function rowHtml(i) {
  const time = labels[i];
  let title = 'Shop ' + i, preview = 'incoming message ' + i, extra = '', icon = '', pv = '<span dir="ltr" title="">%s</span>';
  if (i === 0) { title = '+91 98765 43210'; }
  if (i === 1) { title = 'Asha Kulkarni'; preview = 'we sent this'; icon = '<span data-icon="msg-dblcheck"></span>'; }
  if (i === 2) { preview = 'ok'; extra = '<span aria-label="2 unread messages"><span>2</span></span>'; }
  if (i === 3) { title = 'Pune Sellers Group'; preview = 'Raj: hello all'; }
  if (i === 4) { preview = 'a much longer message that the list only shows cut off'; }
  const shown = i === 4 ? 'a much longer message that the lis...' : preview;
  return '<div role="listitem" style="position:absolute;left:0;right:0;height:' + H + 'px;top:' + (i * H) + 'px">'
    + '<div><span title="' + title + '">' + title + '</span><div>' + time + '</div></div>'
    + '<div>' + icon + '<span dir="ltr" title="' + preview + '">' + shown + '</span>' + extra + '<span data-icon="muted"></span></div></div>';
}
function render() {
  const first = Math.max(0, Math.floor(pane.scrollTop / H) - 1), last = Math.min(N - 1, Math.ceil((pane.scrollTop + pane.clientHeight) / H) + 1);
  let html = '';
  for (let i = first; i <= last; i++) html += rowHtml(i);
  spacer.innerHTML = html;
}
pane.addEventListener('scroll', render); render();
})();
</script></body></html>""" % (n * 72, n, __import__("json").dumps([_time_label(i) for i in range(n)]), "")


def _wa(tmp_path, page) -> "whatsapp.WhatsApp":
    wa = whatsapp.WhatsApp(tmp_path / "wa-profile", browser_channel="", base_url="about:blank", headless=True)
    wa._page = page
    return wa


def test_read_chat_list_reads_virtualised_list_without_clicking(page, tmp_path):
    page.set_content(_chat_list_page())
    result = _wa(tmp_path, page).read_chat_list(today=TODAY)
    assert result.screen == "ready" and result.outline == ""
    assert len(result.rows) == 40 and result.rows[0].title == "+91 98765 43210"  # reached rows past the first view
    by = {r.title: r for r in result.rows}
    assert result.rows[-1].title == "Shop 39" and result.rows[-1].time_text == "11/13/2026"
    assert [r.title for r in result.rows][:4] == ["+91 98765 43210", "Asha Kulkarni", "Shop 2", "Pune Sellers Group"]
    sent = by["Asha Kulkarni"]
    assert sent.outgoing and sent.preview == "we sent this" and sent.unread == 0 and sent.time_text == "10:42 AM"
    got = by["Shop 2"]
    assert not got.outgoing and got.unread == 2 and got.preview == "ok"  # mute icon / badge are not ticks
    assert by["Pune Sellers Group"].preview == "Raj: hello all"
    assert by["Shop 4"].preview == "a much longer message that the list only shows cut off"  # title attribute wins
    assert by["+91 98765 43210"].time_text == "10:42 AM" and by["Shop 7"].time_text == "Yesterday"
    assert page.evaluate("document.getElementById('pane-side').scrollTop") == 0
    assert page.evaluate("window.__clicks") == 0


def test_read_chat_list_stops_at_stop_before(page, tmp_path):
    page.set_content(_chat_list_page())
    result = _wa(tmp_path, page).read_chat_list(date(2026, 11, 24), today=TODAY)  # Tuesday and newer
    titles = [r.title for r in result.rows]
    assert titles[0] == "+91 98765 43210" and "Shop 19" in titles and "Shop 20" not in titles
    assert len(result.rows) == 20
    assert page.evaluate("document.getElementById('pane-side').scrollTop") == 0
    assert page.evaluate("window.__clicks") == 0


def test_read_chat_list_max_steps(page, tmp_path):
    page.set_content(_chat_list_page())
    result = _wa(tmp_path, page).read_chat_list(max_steps=1, today=TODAY)
    assert 0 < len(result.rows) < 40


def test_read_chat_list_login_page_returns_needs_login(page, tmp_path):
    page.set_content('<html><body><canvas aria-label="Scan this QR code" width="200" height="200"></canvas></body></html>')
    result = _wa(tmp_path, page).read_chat_list(today=TODAY)
    assert result.screen == "needs_login" and result.rows == ()


def test_read_chat_list_empty_list_saves_outline(page, tmp_path):
    page.set_content('<html><body><div id="pane-side" style="height:100px"><div role="listitem"><b>x</b></div></div></body></html>')
    result = _wa(tmp_path, page).read_chat_list(today=TODAY)
    assert result.screen == "ready" and result.rows == () and result.outline


# ---------------------------------------------------------------------------------------- real-like chat list
import json  # noqa: E402

LRE, PDF = "\u202a", "\u202c"


def _wrap(text: str) -> str:
    return LRE + text + PDF


def _real_list_page(rows: list[dict], *, delay_ms: int = 0, height: int = 400) -> str:
    """A virtual list with real-like rows: direction-marked texts, status spans with aria-label only."""
    return """<html><body style="margin:0">
<div id="pane-side" style="height:%dpx;overflow-y:auto;position:relative"><div id="spacer" style="height:%dpx;position:relative"></div></div>
<script>
(() => {
const ROWS = %s, H = 72, DELAY = %d, pane = document.getElementById('pane-side'), spacer = document.getElementById('spacer');
function rowHtml(r, i) {
  return '<div role="listitem" style="position:absolute;left:0;right:0;height:' + H + 'px;top:' + (i * H) + 'px">'
    + '<div><span title="' + r.title + '">' + r.title + '</span><div>' + r.time + '</div></div>'
    + '<div>' + (r.status || '') + '<span dir="ltr" title="' + r.preview + '">' + r.preview + '</span>' + (r.extra || '') + '</div></div>';
}
function render() {
  const first = Math.max(0, Math.floor(pane.scrollTop / H) - 1), last = Math.min(ROWS.length - 1, Math.ceil((pane.scrollTop + pane.clientHeight) / H) + 1);
  let html = '';
  for (let i = first; i <= last; i++) html += rowHtml(ROWS[i], i);
  spacer.innerHTML = html;
}
pane.addEventListener('scroll', () => { if (DELAY) setTimeout(render, DELAY); else render(); });
render();
})();
</script></body></html>""" % (height, len(rows) * 72, json.dumps(rows), delay_ms)


def _real_rows() -> list[dict]:
    return [
        {"title": _wrap("+91 98765 43210"), "preview": _wrap("Hi, we help shops grow"), "time": "10:42 AM",
         "status": '<span aria-label=" Sent " data-icon="wds-ic-something"></span>'},
        {"title": _wrap("+91 98765 43211"), "preview": _wrap("Our offer"), "time": "Yesterday",
         "status": '<span aria-label=" Delivered " data-icon="wds-ic-other"></span>'},
        {"title": _wrap("+91 98765 43212"), "preview": _wrap("Please see"), "time": "Tuesday",
         "status": '<span aria-label=" Read " data-icon="wds-ic-third"></span>'},
        {"title": _wrap("+91 98765 43213"), "preview": _wrap("yes interested"), "time": "10:40 AM",
         "extra": '<span aria-label="2 unread messages"><span>2</span></span>'},
        {"title": "Legacy Shop", "preview": "old style", "time": "11/14/2026",
         "status": '<span data-icon="msg-dblcheck"></span>'},
    ]


def test_clean_strips_format_characters():
    assert whatsapp._clean("\u202a+91 98765\u202c") == "+91 98765"
    assert whatsapp._clean("a\u200eb\ufeffc\u00add") == "abcd"
    assert whatsapp._clean("  a \n\t b  ") == "a b"
    assert whatsapp._clean("e\u0301") == "\u00e9"  # NFC
    assert whatsapp._clean(None) == ""  # type: ignore[arg-type]


def test_norm_and_probe_unchanged_for_sending():
    assert whatsapp._norm("\u202aHi\u202c  there\u200e") == "\u202aHi\u202c there"  # only U+200B-U+200F etc. go
    assert whatsapp._norm("Hi\u200b  there\ufeff\n") == "Hi there"
    assert whatsapp._probe("\n\n  Hi \u200eHappy   Rootz team, this is a long first line that is cut\nline2") == \
        "hi happy rootz team, this is a long firs"


def test_real_like_rows_outgoing_unread_and_marks(page, tmp_path):
    page.set_content(_real_list_page(_real_rows()))
    result = _wa(tmp_path, page).read_chat_list(today=TODAY)
    by = {r.title: r for r in result.rows}
    assert len(result.rows) == 5 and result.visibility == "visible"
    assert all(LRE not in r.title + r.preview and PDF not in r.title + r.preview for r in result.rows)
    for title in ("+91 98765 43210", "+91 98765 43211", "+91 98765 43212", "Legacy Shop"):
        assert by[title].outgoing, title
    assert by["+91 98765 43210"].preview == "Hi, we help shops grow" and by["+91 98765 43210"].time_text == "10:42 AM"
    inc = by["+91 98765 43213"]
    assert not inc.outgoing and inc.unread == 2 and inc.preview == "yes interested"
    assert by["+91 98765 43211"].time_text == "Yesterday" and by["+91 98765 43212"].time_text == "Tuesday"
    assert by["Legacy Shop"].time_text == "11/14/2026"


def test_icons_are_populated_and_text_free(page, tmp_path):
    page.set_content(_real_list_page(_real_rows()))
    by = {r.title: r for r in _wa(tmp_path, page).read_chat_list(today=TODAY).rows}
    assert by["+91 98765 43210"].icons == ("wds-ic-something", "Sent")
    assert by["Legacy Shop"].icons == ("msg-dblcheck",)
    assert "2 unread messages" in by["+91 98765 43213"].icons
    for row in by.values():
        assert not any(row.preview and row.preview in x for x in row.icons)


def test_slow_virtual_list_is_read_completely(page, tmp_path):
    rows = [{"title": f"Shop {i}", "preview": f"msg {i}", "time": "10:42 AM"} for i in range(30)]
    page.set_content(_real_list_page(rows, delay_ms=800))
    result = _wa(tmp_path, page).read_chat_list(today=TODAY)
    assert len(result.rows) == 30 and result.rows[-1].title == "Shop 29"


def test_pinned_old_chat_does_not_stop_the_read(page, tmp_path):
    rows = [{"title": "Pinned old", "preview": "x", "time": "11/01/2026"}]
    rows += [{"title": f"Shop {i}", "preview": f"msg {i}", "time": "Yesterday"} for i in range(1, 25)]
    page.set_content(_real_list_page(rows))
    result = _wa(tmp_path, page).read_chat_list(date(2026, 11, 20), today=TODAY)
    titles = [r.title for r in result.rows]
    assert "Pinned old" not in titles and len(titles) == 24 and titles[-1] == "Shop 24"


def test_four_old_rows_stop_the_read(page, tmp_path):
    rows = [{"title": f"New {i}", "preview": "m", "time": "10:42 AM"} for i in range(2)]
    rows += [{"title": f"Old {i}", "preview": "m", "time": "11/01/2026"} for i in range(28)]
    rows += [{"title": f"Late {i}", "preview": "m", "time": "Yesterday"} for i in range(10)]
    page.set_content(_real_list_page(rows))
    result = _wa(tmp_path, page).read_chat_list(date(2026, 11, 20), today=TODAY)
    titles = [r.title for r in result.rows]
    assert titles == ["New 0", "New 1"]
    assert page.evaluate("document.getElementById('pane-side').scrollTop") == 0


def test_restore_on_visible_page_is_harmless(page, tmp_path):
    page.set_content(_real_list_page(_real_rows()))
    result = _wa(tmp_path, page).read_chat_list(today=TODAY, restore=True)  # no context / CDP here: must not raise
    assert len(result.rows) == 5 and result.visibility == "visible"
