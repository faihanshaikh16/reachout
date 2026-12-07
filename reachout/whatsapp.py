"""WhatsApp Web driver (Playwright, visible browser window with its own login profile).

Only the sender thread may use it (Playwright's sync API is single-threaded). A message only counts as SENT when the
open chat shows one more bubble holding our text (found by the TEXT, not by class names) and its status icon is not
"pending" / "error". Anything in between is "uncertain" and is never resent automatically.

WhatsApp Web changes its page often: selectors and screen texts are in SEL / TEXTS, the page scripts in _JS_FIND /
_JS_TICKS, ``diagnose()`` reports which selectors match, and ``save_outline()`` writes a text-free outline of the chat
to %LOCALAPPDATA%\\Reachout\\logs whenever the check fails.
"""

import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Final

BASE_URL: Final = "https://web.whatsapp.com"

SEL: Final[dict[str, tuple[str, ...]]] = {
    "ready": ("#pane-side", "div[aria-label='Chat list']", "[data-testid='chat-list']", "#side"),
    "qr": ("canvas[aria-label*='QR' i]", "div[data-ref] canvas", "[data-testid='qrcode']"),
    "compose": (
        "footer div[contenteditable='true'][role='textbox']",
        "footer div[contenteditable='true']",
        "div[contenteditable='true'][data-tab='10']",
    ),
    "send_button": (
        "footer button[aria-label='Send']",
        "footer [data-icon='send']",
        "footer [data-icon='wds-ic-send-filled']",
    ),
    "out_rows": ("#main div.message-out", "#main [data-id^='true_']"),
    "dialog": ("div[role='dialog']", "[data-animate-modal-popup='true']"),
    # chat list (read-only scan for replies). On the real site the outgoing tick of a row is found by its aria-label
    # (Sent / Delivered / Read), not by a data-icon name (checked 2026-11-30); the other selectors are still unchecked
    "chat_list": ("#pane-side", "[aria-label='Chat list']"),
    "chat_rows": ("[role='listitem']", "[role='row']"),
}
TEXTS: Final[dict[str, tuple[str, ...]]] = {
    "invalid": ("phone number shared via url is invalid", "isn't on whatsapp", "is not on whatsapp"),
    "fatal": (
        "not allowed to use whatsapp", "has been banned", "is banned", "temporarily banned", "account is restricted",
        "account restricted", "reached the limit", "reached your limit", "message limit",
    ),
    "qr_text": ("scan the qr code", "log into whatsapp", "steps to log in", "link with phone number"),
}
# matched only against data-icon names and short aria-labels (never the message text itself)
_PENDING: Final = re.compile(r"\b(msg-time|time|clock|pending)\b", re.I)
_SENT: Final = re.compile(r"(dbl)?check\b|\bsent\b|\bdelivered\b|\bread\b", re.I)
_ERROR: Final = re.compile(r"\b(error|alert|failed)\b", re.I)

# Finding our own message in the open chat by its TEXT (class names on WhatsApp Web change too often): text nodes
# outside the chat list, header, footer / typing box and dialogs that contain the start of the message. Returns how
# many such bubbles exist and the status icons / short aria-labels of the newest one.
_JS_FIND: Final = r"""
(probe) => {
  const norm = (s) => (s || '').normalize('NFC').replace(/[​-‏⁠﻿]/g, '')
    .replace(/\s+/g, ' ').trim().toLowerCase();
  const p = norm(probe);
  if (!p) return {count: 0, icons: [], labels: []};
  const SKIP = '#pane-side, [aria-label="Chat list"], footer, header, [contenteditable="true"], [role="dialog"], '
    + '[role="navigation"]';
  const hits = [];
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const el = node.parentElement;
    if (!el || el.closest(SKIP)) continue;
    if (norm(node.data).includes(p)) hits.push(el);
  }
  if (!hits.length) {  // text split over several nodes: the deepest elements that hold it
    for (const el of document.querySelectorAll('span, div, p')) {
      if (el.closest(SKIP) || !norm(el.textContent).includes(p)) continue;
      if (Array.from(el.children).some((c) => norm(c.textContent).includes(p))) continue;
      hits.push(el);
    }
  }
  const icons = [], labels = [];
  const last = hits[hits.length - 1];
  if (last) {
    let box = last;
    for (let i = 0; i < 8 && box.parentElement; i++) {
      box = box.parentElement;
      if (box.hasAttribute('data-id') || box.getAttribute('role') === 'row'
          || /message-(out|in)/.test(String(box.className))) break;
    }
    for (const e of box.querySelectorAll('[data-icon]')) icons.push(e.getAttribute('data-icon') || '');
    for (const e of box.querySelectorAll('[aria-label]')) {
      const label = (e.getAttribute('aria-label') || '').trim();
      if (label && label.length <= 24) labels.push(label);
    }
  }
  return {count: hits.length, icons, labels};
}
"""
# Tick icons only sit on messages WE sent: any of them in the open chat means we wrote to this chat before.
_JS_TICKS: Final = r"""
() => Array.from(document.querySelectorAll('[data-icon]')).filter((e) =>
  !e.closest('#pane-side, [aria-label="Chat list"], footer, header') && /check/i.test(e.getAttribute('data-icon') || '')
).length
"""
# A text-free outline of the open chat (tags, ids, classes, roles, icons, short labels) for fixing selectors later.
_JS_OUTLINE: Final = r"""
(rootSel) => {
  const footer = document.querySelector('footer');
  const root = (rootSel && document.querySelector(rootSel)) || document.querySelector('#main') || (footer && footer.parentElement) || document.body;
  const lines = [];
  let count = 0;
  const walk = (el, depth) => {
    if (count >= 700 || depth > 16) return;
    count += 1;
    const bits = [el.tagName.toLowerCase()];
    if (el.id) bits.push('#' + el.id);
    const cls = typeof el.className === 'string' ? el.className.trim() : '';
    if (cls) bits.push('.' + cls.split(/\s+/).slice(0, 3).join('.'));
    for (const key of ['role', 'data-icon', 'aria-label', 'data-testid', 'data-tab']) {
      const value = el.getAttribute(key);
      if (value) bits.push(`${key}="${value.slice(0, 40)}"`);
    }
    const id = el.getAttribute('data-id');
    if (id) bits.push(`data-id="${id.split('_')[0]}_..."`);
    const own = (el.textContent || '').trim();
    if (!el.children.length && own) {
      // an svg <title> holds an icon NAME (ic-done-all ...), never message text: shown as is; all other text stays masked
      if (el.tagName.toLowerCase() === 'title' && /^[A-Za-z0-9 _-]{1,40}$/.test(own)) bits.push(`[title "${own}"]`);
      else bits.push(`[text ${own.length} chars]`);
    }
    lines.push('  '.repeat(depth) + bits.join(' '));
    for (const child of el.children) walk(child, depth + 1);
  };
  walk(root, 0);
  return lines.join('\n');
}
"""


# The chat-list rows that are rendered right now (the list is virtualised). Reads only; never clicks.
_JS_CHATLIST: Final = r"""
([listSels, rowSels]) => {
  const norm = (s) => (s || '').normalize('NFC').replace(/\p{Cf}/gu, '').replace(/\s+/g, ' ').trim();
  let list = null;
  for (const s of listSels) { list = document.querySelector(s); if (list) break; }
  if (!list) return [];
  let rows = [];
  for (const s of rowSels) { rows = Array.from(list.querySelectorAll(s)); if (rows.length) break; }
  const TIME = /^(\d{1,2}:\d{2}(\s?[ap]\.?m\.?)?|yesterday|today|(mon|tues?|wed(nes)?|thu(rs)?|fri|sat(ur)?|sun)(day)?|\d{1,4}[\/.-]\d{1,2}[\/.-]\d{1,4})$/i;
  const out = [];
  for (const row of rows) {
    const titled = Array.from(row.querySelectorAll('span[title]'));
    if (!titled.length) continue;
    const title = norm(titled[0].getAttribute('title') || titled[0].textContent);
    if (!title) continue;
    const leaves = Array.from(row.querySelectorAll('span, div')).filter((e) => !e.children.length && norm(e.textContent));
    let time = '';
    for (const e of leaves) {
      const t = norm(e.textContent);
      if (t !== title && TIME.test(t)) { time = t; break; }
    }
    if (!time) {
      for (const e of leaves) {
        const t = norm(e.textContent);
        if (t !== title && t.length <= 12 && !e.closest('[aria-label*="unread" i]')) { time = t; break; }
      }
    }
    let preview = '';
    const previewEl = titled.length > 1 ? titled[titled.length - 1] : null;
    if (previewEl) {
      preview = norm(previewEl.getAttribute('title') || previewEl.textContent);
    } else {
      const cands = leaves.filter((e) => {
        const t = norm(e.textContent);
        return t !== title && t !== time && !e.closest('[aria-label*="unread" i]') && !/^\d{1,3}$/.test(t);
      });
      if (cands.length) preview = norm(cands[cands.length - 1].textContent);
    }
    // Outgoing = our own message is the last one: a status label (Sent / Delivered / Read ...) or a tick-like icon.
    // Newer WhatsApp Web has no data-icon / aria-label on the tick: its svg <title> holds the icon name (ic-done-all).
    // Only the names INSIDE last-msg-status count, and not the media symbol (chat-msg-symbol); a pin / mute icon or
    // the unread badge sit outside it and never count.
    let outgoing = false;
    const icons = [];
    const statusIcons = [];
    // Tick names are matched as WHOLE TOKENS (split on - _ space and dots), never as substrings: "ic-sticker" holds
    // "tick" and "ic-checklist" holds "check" but neither is a tick. Outgoing = a token check / dblcheck / done / tick /
    // clock / schedule / pending, or the pairs msg-time / status-time / access-time, unless the name also has a
    // circle / list / box / sticker token (ic-check-circle is not a WhatsApp tick).
    const TICK_TOKENS = new Set(['check', 'dblcheck', 'done', 'tick', 'clock', 'schedule', 'pending']);
    const TICK_PAIRS = new Set(['msg-time', 'status-time', 'access-time']);
    const NOT_TICK = new Set(['circle', 'list', 'box', 'sticker']);
    const isTick = (name) => {
      const toks = String(name).toLowerCase().split(/[-_\s.]+/).filter(Boolean);
      if (toks.some((t) => NOT_TICK.has(t))) return false;
      if (toks.some((t) => TICK_TOKENS.has(t))) return true;
      for (let i = 0; i + 1 < toks.length; i++) if (TICK_PAIRS.has(toks[i] + '-' + toks[i + 1])) return true;
      return false;
    };
    const WHOLE = /^(sent|delivered|read|seen|pending)$/i;
    // Newer names (wds-ic-read, wds-ic-delivered, ic-sent ...): an "ic" token directly followed by a status word.
    // Used only inside last-msg-status (ic-phone-callback-filled / ic-push-pin / ic-lock never match).
    const IC_STATUS = new Set(['read', 'delivered', 'sent', 'seen', 'pending']);
    const isStatusTick = (name) => {
      if (isTick(name)) return true;
      const toks = String(name).toLowerCase().split(/[-_\s.]+/).filter(Boolean);
      if (toks.some((t) => NOT_TICK.has(t))) return false;
      for (let i = 0; i + 1 < toks.length; i++) if (toks[i] === 'ic' && IC_STATUS.has(toks[i + 1])) return true;
      return false;
    };
    const SYMBOL = '[data-testid="chat-msg-symbol"]';
    const statusEl = row.querySelector('[data-testid="last-msg-status"]');
    if (statusEl) {
      for (const e of statusEl.querySelectorAll('[data-icon], [aria-label], title')) {
        if (e.closest(SYMBOL)) continue;
        const names = e.tagName.toLowerCase() === 'title' ? [(e.textContent || '').trim()]
          : [e.getAttribute('data-icon') || '', (e.getAttribute('aria-label') || '').trim()];
        for (const name of names) {
          if (!name || name.length > 40) continue;
          if (!statusIcons.includes(name)) statusIcons.push(name);
          if (isStatusTick(name) || WHOLE.test(name)) outgoing = true;
        }
      }
    }
    for (const e of row.querySelectorAll('[data-icon], [aria-label]')) {
      if (e.closest(SYMBOL)) continue;
      const icon = e.getAttribute('data-icon') || '';
      const label = (e.getAttribute('aria-label') || '').trim();
      if (icon) { icons.push(icon); if (isTick(icon)) outgoing = true; }
      if (label && label.length <= 24) {
        icons.push(label);
        if (WHOLE.test(label)) outgoing = true;
      }
    }
    for (const name of statusIcons) if (!icons.includes(name)) icons.push(name);
    // The media / call symbol (ic-image, ic-phone-callback-filled ...): never a tick, but replies.is_reply needs it
    // to tell a call row ("Missed voice call") from a text the lead wrote.
    const symbolIcons = [];
    for (const sym of row.querySelectorAll(SYMBOL)) {
      for (const e of [sym, ...sym.querySelectorAll('[data-icon], [aria-label], title')]) {
        const names = e.tagName.toLowerCase() === 'title' ? [(e.textContent || '').trim()]
          : [e.getAttribute('data-icon') || '', (e.getAttribute('aria-label') || '').trim()];
        for (const name of names) if (name && name.length <= 40 && !symbolIcons.includes(name)) symbolIcons.push(name);
      }
    }
    let unread = 0;
    for (const e of [row, ...row.querySelectorAll('[aria-label]')]) {
      const m = /(\d+)\s+unread/i.exec(e.getAttribute('aria-label') || '');
      if (m) { unread = parseInt(m[1], 10); break; }
    }
    out.push({title, preview, time, outgoing, unread, icons, statusIcons, symbolIcons});
  }
  return out;
}
"""
# Scrolls only the chat-list pane: 'next' = one viewport (90 %) down, 'top' = back to the top.
_JS_CHATSCROLL: Final = r"""
([listSels, action]) => {
  let list = null;
  for (const s of listSels) { list = document.querySelector(s); if (list) break; }
  if (!list) return {moved: false, top: 0};
  let box = list;
  if (box.scrollHeight <= box.clientHeight) {
    const inner = Array.from(list.querySelectorAll('*')).find((e) => e.scrollHeight > e.clientHeight + 4
      && /(auto|scroll)/.test(getComputedStyle(e).overflowY));
    if (inner) box = inner;
  }
  const before = box.scrollTop;
  if (action === 'top') { box.scrollTop = 0; return {moved: before !== 0, top: box.scrollTop}; }
  box.scrollTop = before + box.clientHeight * 0.9;
  return {moved: box.scrollTop > before, top: box.scrollTop};
}
"""


@dataclass(frozen=True, slots=True)
class ChatRow:
    title: str
    preview: str
    time_text: str
    outgoing: bool
    unread: int
    icons: tuple[str, ...] = ()  # data-icon names + short aria-labels of the row (text-free), for diagnosis
    status_icons: tuple[str, ...] = ()  # icon names (svg titles, data-icon, labels) inside the last-message status only
    symbol_icons: tuple[str, ...] = ()  # names inside chat-msg-symbol (media / call symbol; never a tick)


@dataclass(frozen=True, slots=True)
class ChatList:
    screen: str  # "ready" | "needs_login" | "blocked" | "loading"
    rows: tuple[ChatRow, ...]
    outline: str = ""
    visibility: str = ""  # document.visibilityState when read: "visible" | "hidden"


_WEEKDAYS: Final = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def parse_row_time(text: str, today: date) -> date | None:
    """The day a chat-list time label stands for (en-US labels), or None when it cannot be read."""
    t = _norm(text).lower()
    if re.fullmatch(r"\d{1,2}:\d{2}(\s?[ap]\.?m\.?)?", t):
        return today
    if t == "yesterday":
        return today - timedelta(days=1)
    for i, name in enumerate(_WEEKDAYS):
        if t == name:
            return today - timedelta(days=(today.weekday() - i) % 7 or 7)
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})", t)
    if m:
        year = int(m.group(3))
        year += 2000 if year < 100 else 0
        try:
            return date(year, int(m.group(1)), int(m.group(2)))
        except ValueError:
            return None
    return None


@dataclass(frozen=True, slots=True)
class WaResult:
    """result: sent | not_sent | not_on_wa | uncertain | already_in_chat | needs_login | blocked"""

    result: str
    detail: str = ""


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFC", text or "")
    text = re.sub(r"[​-‏⁠﻿]", "", text)
    return " ".join(text.split())


def _clean(text: str) -> str:
    """Chat-list text: NFC, no invisible format characters (direction marks, zero-width, soft hyphen), one-spaced."""
    text = unicodedata.normalize("NFC", text or "")
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return " ".join(text.split())


def _probe(text: str) -> str:
    """The start of the message's first line: how we recognise our bubble in the chat."""
    first = next((line for line in (text or "").splitlines() if line.strip()), "")
    return _norm(first)[:40].lower()


_PW: Any = None  # the one Playwright driver of the sender thread (a second start in the same thread fails)


def _playwright() -> Any:
    """The shared Playwright driver (started on first use)."""
    global _PW
    if _PW is None:
        from playwright.sync_api import sync_playwright

        _PW = sync_playwright().start()
    return _PW


def shutdown() -> None:
    """Stop the shared driver (safe to call twice). Close every WhatsApp window first."""
    global _PW
    driver, _PW = _PW, None
    if driver is not None:
        try:
            driver.stop()
        except Exception:
            pass


class WhatsApp:
    def __init__(self, profile_dir: Path, *, browser_channel: str = "chrome", base_url: str = BASE_URL,
                 headless: bool = False) -> None:
        self.profile_dir = profile_dir
        self.browser_channel = browser_channel
        self.base_url = base_url.rstrip("/")
        self.headless = headless
        self.logs_dir = profile_dir.parent / "logs"
        self._ctx: Any = None
        self._page: Any = None

    @property
    def is_open(self) -> bool:
        """True while this number's browser window exists."""
        return self._page is not None

    # -------------------------------------------------------------------------------------------- browser
    def _ensure_browser(self) -> Any:
        if self._page is not None:
            try:
                self._page.title()
                return self._page
            except Exception:
                self.close()
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        pw = _playwright()
        options = {
            "user_data_dir": str(self.profile_dir),
            "headless": self.headless,
            "locale": "en-US",
            "viewport": None,
            "args": ["--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows",
                     "--disable-renderer-backgrounding"],
        }
        try:
            self._ctx = pw.chromium.launch_persistent_context(channel=self.browser_channel or None, **options)
        except Exception:
            try:
                self._ctx = pw.chromium.launch_persistent_context(**options)  # bundled Chromium
            except Exception:
                shutdown()  # the next attempt starts a clean driver
                raise
        self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        for extra in self._ctx.pages[1:]:
            extra.close()
        return self._page

    def close(self) -> None:
        """Close only this number's window (the shared driver keeps running)."""
        try:
            if self._ctx is not None:
                self._ctx.close()
        except Exception:
            pass
        self._ctx = self._page = None

    # -------------------------------------------------------------------------------------------- page helpers
    def _first(self, key: str) -> Any:
        page = self._page
        for selector in SEL[key]:
            try:
                loc = page.locator(selector).first
                if loc.count() and loc.is_visible():
                    return loc
            except Exception:
                continue
        return None

    def _count(self, key: str) -> int:
        for selector in SEL[key]:
            try:
                n = self._page.locator(selector).count()
                if n:
                    return n
            except Exception:
                continue
        return 0

    def _rows(self) -> Any:
        for selector in SEL["out_rows"]:
            loc = self._page.locator(selector)
            try:
                if loc.count():
                    return loc
            except Exception:
                continue
        return self._page.locator(SEL["out_rows"][0])

    def _dialog_text(self) -> str:
        texts = []
        for selector in SEL["dialog"]:
            try:
                for i in range(min(self._page.locator(selector).count(), 3)):
                    texts.append(self._page.locator(selector).nth(i).inner_text(timeout=1000))
            except Exception:
                continue
        return _norm(" ".join(texts)).lower()

    def _screen(self) -> str:
        """ready | needs_login | blocked | invalid | loading"""
        dialog = self._dialog_text()
        if any(t in dialog for t in TEXTS["fatal"]):
            return "blocked"
        if any(t in dialog for t in TEXTS["invalid"]):
            return "invalid"
        if self._first("compose") is not None:
            return "chat"
        if self._first("ready") is not None:
            return "ready"
        if self._first("qr") is not None:
            return "needs_login"
        try:
            body = _norm(self._page.locator("body").inner_text(timeout=1000)).lower()
        except Exception:
            body = ""
        if any(t in body for t in TEXTS["qr_text"]):
            return "needs_login"
        if self._first("ready") is None and any(t in body for t in TEXTS["fatal"]):
            return "blocked"
        return "loading"

    def _wait_screen(self, wanted: set[str], timeout_s: float) -> str:
        deadline = time.monotonic() + timeout_s
        screen = "loading"
        while time.monotonic() < deadline:
            screen = self._screen()
            if screen in wanted:
                return screen
            self._click_use_here()
            self._page.wait_for_timeout(700)
        return screen

    def _click_use_here(self) -> None:
        try:
            button = self._page.get_by_role("button", name=re.compile(r"^use here$", re.I))
            if button.count():
                button.first.click(timeout=2000)
        except Exception:
            pass

    def _compose_text(self) -> str:
        box = self._first("compose")
        if box is None:
            return ""
        try:
            return _norm(box.inner_text(timeout=2000))
        except Exception:
            return ""

    def _clear_compose(self) -> None:
        box = self._first("compose")
        if box is None:
            return
        box.click()
        self._page.keyboard.press("Control+A")
        self._page.keyboard.press("Delete")

    # -------------------------------------------------------------------------------------------- public
    def status(self, timeout_s: float = 60.0) -> WaResult:
        """Open WhatsApp Web (if needed) and report: ready | needs_login | blocked | loading."""
        page = self._ensure_browser()
        if not page.url.startswith(self.base_url):
            page.goto(self.base_url, wait_until="domcontentloaded", timeout=60_000)
        screen = self._wait_screen({"ready", "chat", "needs_login", "blocked"}, timeout_s)
        if screen == "chat":
            screen = "ready"
        return WaResult(screen)

    def diagnose(self) -> dict[str, Any]:
        """Which selectors and texts match the current page (for the self-test)."""
        self._ensure_browser()
        found: dict[str, Any] = {}
        for key, selectors in SEL.items():
            found[key] = [s for s in selectors if self._safe_count(s)]
        found["screen"] = self._screen()
        return found

    def _safe_count(self, selector: str) -> int:
        try:
            return self._page.locator(selector).count()
        except Exception:
            return 0

    def send(self, digits: str, text: str, *, preflight: bool = True) -> WaResult:
        """Open the chat for ``digits`` (country code + number), type ``text`` and confirm it was sent."""
        if not re.fullmatch(r"\d{8,15}", digits):
            return WaResult("not_sent", f"bad number {digits!r}")
        try:
            prepared = self._prepare(digits, text, preflight)
        except Exception as exc:  # nothing can have been sent before Enter
            self.close()
            return WaResult("not_sent", f"browser problem before sending: {type(exc).__name__}: {exc}"[:300])
        if isinstance(prepared, WaResult):
            return prepared
        before, wanted, probe = prepared
        try:
            return self._press_and_verify(before, wanted, probe)
        except Exception as exc:  # Enter may have been pressed: never guess
            return WaResult("uncertain", f"browser problem after pressing Enter: {type(exc).__name__}: {exc}"[:300])

    def _prepare(self, digits: str, text: str, preflight: bool) -> WaResult | tuple[int, str, str]:
        page = self._ensure_browser()
        page.goto(f"{self.base_url}/send?phone={digits}", wait_until="domcontentloaded", timeout=60_000)
        screen = self._wait_screen({"chat", "invalid", "needs_login", "blocked"}, 60.0)
        if screen == "invalid":
            try:
                page.get_by_role("button", name=re.compile(r"^ok$", re.I)).first.click(timeout=3000)
            except Exception:
                page.keyboard.press("Escape")
            return WaResult("not_on_wa", "WhatsApp says this number is not on WhatsApp")
        if screen in ("needs_login", "blocked"):
            return WaResult(screen)
        if screen != "chat":
            return WaResult("not_sent", "the chat did not open in time")
        page.wait_for_timeout(2500)  # let the chat history render before counting our earlier messages
        probe = _probe(text)
        before = int(self._find(probe).get("count", 0))  # bubbles with this text already in the chat
        if preflight and (self._rows().count() > 0 or self._our_ticks() > 0):
            return WaResult("already_in_chat", "this chat already has messages from you - check it by hand")

        wanted = _norm(text)
        self._clear_compose()
        lines = text.replace("\r\n", "\n").split("\n")
        for i, line in enumerate(lines):
            if line:
                page.keyboard.insert_text(line)
            if i < len(lines) - 1:
                page.keyboard.press("Shift+Enter")
        page.wait_for_timeout(400)
        typed = self._compose_text()
        if typed != wanted:
            self._clear_compose()
            return WaResult("not_sent", "the typed text did not match the approved text")
        return before, wanted, probe

    def _press_and_verify(self, before: int, wanted: str, probe: str) -> WaResult:
        page = self._page
        page.keyboard.press("Enter")
        found = self._wait_bubble(before, probe, 20.0)
        if found is None and self._compose_text():
            button = self._first("send_button")
            if button is not None:
                button.click()
                found = self._wait_bubble(before, probe, 15.0)
            if found is None and self._compose_text():
                self._clear_compose()
                return WaResult("not_sent", "WhatsApp did not take the message")
        if found is None:
            saved = self.save_outline("no-bubble")
            return WaResult("uncertain", "the text left the box but no sent bubble appeared"
                            + (f" (page outline saved: {Path(saved).name})" if saved else ""))
        return self._wait_status(probe, 60.0)

    def _find(self, probe: str) -> dict[str, Any]:
        try:
            return dict(self._page.evaluate(_JS_FIND, probe))
        except Exception:
            return {"count": 0, "icons": [], "labels": []}

    def _our_ticks(self) -> int:
        try:
            return int(self._page.evaluate(_JS_TICKS))
        except Exception:
            return 0

    def _wait_bubble(self, before: int, probe: str, timeout_s: float) -> dict[str, Any] | None:
        """Wait until the typing box is empty and one more bubble with our text is in the chat."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if not self._compose_text():
                info = self._find(probe)
                if int(info.get("count", 0)) > before:
                    return info
            self._page.wait_for_timeout(500)
        return None

    def _wait_status(self, probe: str, timeout_s: float) -> WaResult:
        """The bubble is there: wait for its tick. A recognised clock = still pending; no recognised status icon at all
        after a few seconds = sent (the bubble itself is the proof) and the page outline is saved for later fixes."""
        start = time.monotonic()
        seen = ""
        while time.monotonic() < start + timeout_s:
            info = self._find(probe)
            labels = [x.strip() for x in list(info.get("icons") or []) + list(info.get("labels") or [])
                      if x and x.strip() and x.strip().lower() != "read more"]
            seen = " ".join(labels) or seen
            if any(_ERROR.search(x) for x in labels):
                return WaResult("uncertain", f"WhatsApp shows an error icon ({seen})")
            pending = any(_PENDING.search(x) for x in labels)
            ticks = [x for x in labels if _SENT.search(x) and not _PENDING.search(x)]
            if ticks and not pending:
                return WaResult("sent", ticks[0])
            if not pending and not ticks and time.monotonic() - start > 8:
                self.save_outline("no-tick-icon")
                return WaResult("sent", "message bubble seen in the chat (no tick icon recognised)")
            self._page.wait_for_timeout(1000)
        return WaResult("uncertain", f"still pending after {int(timeout_s)} s ({seen or 'no icon'})")

    def _visibility(self, page: Any) -> str:
        try:
            return str(page.evaluate("document.visibilityState"))
        except Exception:
            return ""

    def _set_window_state(self, page: Any, state: str) -> bool:
        """Change the browser window state through CDP; False when that is not possible (never raises)."""
        try:
            cdp = self._ctx.new_cdp_session(page)
            win = cdp.send("Browser.getWindowForTarget")
            cdp.send("Browser.setWindowBounds", {"windowId": win["windowId"], "bounds": {"windowState": state}})
            return True
        except Exception:
            return False

    def read_chat_list(self, stop_before: date | None = None, *, max_steps: int = 80,
                       today: date | None = None, restore: bool = False) -> ChatList:
        """Read the chat list (newest first) without opening any chat: only scrolls the list pane.

        ``restore``: a minimised window does not draw new list rows, so when the page is hidden the window is brought
        back for the read and minimised again afterwards (only if we restored it; any CDP error = read what is drawn).
        """
        page = self._ensure_browser()
        if not page.url.startswith(self.base_url):
            page.goto(self.base_url, wait_until="domcontentloaded", timeout=60_000)
        screen = self._wait_screen({"ready", "chat", "needs_login", "blocked"}, 30.0)
        if screen == "chat":
            screen = "ready"
        if screen != "ready":
            return ChatList(screen, ())
        today = today or date.today()
        restored = False
        visibility = self._visibility(page)
        if restore and visibility == "hidden":
            restored = self._set_window_state(page, "normal")
            if restored:
                for _ in range(8):
                    visibility = self._visibility(page)
                    if visibility == "visible":
                        break
                    page.wait_for_timeout(250)
        sels = list(SEL["chat_list"])
        args = [sels, list(SEL["chat_rows"])]
        seen: dict[str, ChatRow] = {}
        known: set[str] = set()  # every title met (also old ones)
        old_titles: set[str] = set()  # the ones older than stop_before

        def take(raws: list[Any]) -> int:
            """Add the new rows of one read; returns how many titles were new."""
            fresh = 0
            for raw in raws:
                title = _clean(str(raw.get("title") or ""))
                if not title or title in known:
                    continue
                known.add(title)
                fresh += 1
                row = ChatRow(title, _clean(str(raw.get("preview") or "")), _clean(str(raw.get("time") or "")),
                              bool(raw.get("outgoing")), int(raw.get("unread") or 0),
                              tuple(str(x) for x in (raw.get("icons") or ())),
                              tuple(str(x) for x in (raw.get("statusIcons") or ())),
                              tuple(str(x) for x in (raw.get("symbolIcons") or ())))
                day = parse_row_time(row.time_text, today)
                if stop_before is not None and day is not None and day < stop_before:
                    old_titles.add(title)  # pinned chats at the top can be old: stop only after 4 old rows
                    continue
                seen[title] = row
            return fresh

        try:
            raws = page.evaluate(_JS_CHATLIST, args)
            for _ in range(20):  # the list may still be loading after the ready check
                if raws:
                    break
                page.wait_for_timeout(250)
                raws = page.evaluate(_JS_CHATLIST, args)
            take(raws)
            stale = 0
            for _ in range(max(1, max_steps)):
                if len(old_titles) >= 4 or stale >= 2:
                    break
                moved = page.evaluate(_JS_CHATSCROLL, [sels, "next"])
                if not moved.get("moved"):
                    break
                fresh = 0
                for _ in range(6):  # a virtual list can draw the new rows late
                    page.wait_for_timeout(250)
                    fresh = take(page.evaluate(_JS_CHATLIST, args))
                    if fresh:
                        break
                stale = 0 if fresh else stale + 1
            page.evaluate(_JS_CHATSCROLL, [sels, "top"])
        except Exception:
            pass
        finally:
            if restored:
                self._set_window_state(page, "minimized")
        outline = ""
        if not seen:
            outline = self.save_outline("chatlist", root=SEL["chat_list"][0])
        return ChatList("ready", tuple(seen.values()), outline, visibility)

    def save_outline(self, tag: str, root: str = "") -> str:
        """Write a text-free outline of the open chat (or of ``root``) to the logs folder (keeps the last 10)."""
        try:
            outline = str(self._page.evaluate(_JS_OUTLINE, root) if root else self._page.evaluate(_JS_OUTLINE))
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            for old in sorted(self.logs_dir.glob("wa-dom-*.txt"))[:-9]:
                old.unlink(missing_ok=True)
            path = self.logs_dir / f"wa-dom-{time.strftime('%Y%m%d-%H%M%S')}-{tag}.txt"
            path.write_text(outline, encoding="utf-8")
            return str(path)
        except Exception:
            return ""
