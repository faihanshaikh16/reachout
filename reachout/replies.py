"""Turn replies seen in the WhatsApp Web chat list into stage changes plus an AI suggestion.

Invariant 16: reading replies never opens a chat, types or sends; it only moves a lead OUT of the sending queue
(Replied / Said stop) and never overrides an outcome the user set (``outcome_at``). No auto-approval anywhere.
The AI only suggests (``reply_guess``); the user decides.
"""

import re
import sqlite3
import unicodedata
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any, Callable, Final

from reachout import config, contacts, store, wa_accounts, writer
from reachout.whatsapp import parse_row_time

if TYPE_CHECKING:  # the chat-list reader lives in whatsapp.py; only its shape is used here
    from reachout.whatsapp import ChatRow

REPLY_STAGES_FROM: Final = ("contacted", "followed_up", "check_manually")
STOP_RE: Final = re.compile(
    r"^(unsubscribe|remove me|don'?t message|do not message|dont message|"
    r"stop(?=$|[\s.,!;:]+(?:$|please\b|pls\b|plz\b|it\b|this\b|these\b|that\b|now\b|all\b|messag|send|text|call|spam|"
    r"bother|disturb|contact|whatsapp|\d|don'?t\b|do not\b|dont\b|me\b|us\b)))")
_MIN_PROBE: Final = 15  # shorter text could be a plain "Hi" that merely begins like our message
_SENT_BODIES_SQL: Final = ("SELECT body FROM messages WHERE channel = 'whatsapp' AND status IN ('sent', 'check_manually') "
                           "ORDER BY (lead_id = ?) DESC, id")
_EMAIL_BODIES_SQL: Final = ("SELECT body FROM messages WHERE channel = 'email' AND lead_id = ? "
                            "AND status IN ('sent', 'check_manually') ORDER BY id")


def _clean(text: str) -> str:
    """Comparable form of a chat text: NFC, no invisible format characters (U+202A ...), one space, casefolded."""
    t = unicodedata.normalize("NFC", text or "")
    t = "".join(ch for ch in t if unicodedata.category(ch) != "Cf")
    return " ".join(t.split()).casefold()


def _unellipsis(text: str) -> str:
    """A chat-list preview cuts long messages with an ellipsis: drop it."""
    t = text.rstrip()
    while t.endswith("…") or t.endswith("..."):
        t = t[:-1] if t.endswith("…") else t[:-3]
        t = t.rstrip()
    return t


def is_ours(preview: str, bodies: Any) -> bool:
    """True when a chat-list preview is (the start of) a message we sent this lead on WhatsApp."""
    p = _unellipsis(_clean(preview))
    if not p:
        return False
    for body in bodies or ():
        b = _clean(body)
        if not b:
            continue
        if p == b or (len(p) >= _MIN_PROBE and b.startswith(p)):
            return True
    # Only the whole body or a >=15-character start of it counts: a body is ONE bubble, so a short line of it ("Thank
    # you", "Regards", a name) must never make an identical human reply look like ours.
    return False


# ---- automatic replies (greetings, away messages, system notices) -------------------------------------------------
_THANKS_RE: Final = re.compile(r"^thank(?:s| you) for (?:contacting|visiting)\b")  # "reaching out" is how people answer
_THANKS_MSG_RE: Final = re.compile(r"^thank(?:s| you) for (?:your message|messaging)(?! and\b)")
# a person's words inside an otherwise greeting-like text ("Thank you for contacting, but we are not interested")
_HUMAN_STRONG_RE: Final = re.compile(r"not interested|no need|already have|how much|price|cost|\bstop\b|unsubscribe|"
                                     r"remove|don'?t|do not|\bbut\b|call (?:us|me)\b")
_HUMAN_HINT_RE: Final = re.compile(r"not interested|no need|already have|how much|price|cost|interested|stop|unsubscribe|"
                                   r"remove|don'?t|do not|\?")
_GREETING_RE: Final = re.compile(r"^(?:welcome to|greetings from)\b")
_HELP_RE: Final = re.compile(r"please let us know how (?:we|i) can help")
_NOTICE_RE: Final = re.compile(r"this business is now using a secure service from meta|this business uses a secure service|"
                               r"messages and calls are end-to-end encrypted|this chat is with a business account")
_AWAY_RE: Final = re.compile(r"\bwe(?:'re| are) (?:currently )?(?:unavailable|away|closed)\b|"
                             r"\bwill (?:get back|respond|reply)(?: to you)? (?:as soon as|shortly)\b|"
                             r"\boutside (?:of )?(?:our )?(?:office|working|business) hours\b")


def auto_kind(text: str) -> str:
    """Empty for a message a person wrote; else why it looks automatic (greeting, away message, WhatsApp notice)."""
    t = _clean(text).replace("’", "'")
    i = 0
    while i < len(t) and not t[i].isalnum():  # leading emoji / punctuation
        i += 1
    t = t[i:]
    if not t:
        return ""
    if _NOTICE_RE.search(t):
        return "WhatsApp system notice"
    if _AWAY_RE.search(t):
        return "away message"
    if (_THANKS_RE.match(t) or _GREETING_RE.match(t) or _HELP_RE.search(t)) and not _HUMAN_STRONG_RE.search(t):
        return "automatic greeting"
    if _THANKS_MSG_RE.match(t) and len(t.split()) <= 14 and not _HUMAN_HINT_RE.search(t):
        return "automatic greeting"
    return ""


def _first_messages(conn: sqlite3.Connection, channel: str = "whatsapp") -> dict[int, dict[str, Any]]:
    rows = conn.execute(
        "SELECT lead_id, body, wa_account_id, COALESCE(sent_at, sending_at, created_at) AS at FROM messages "
        "WHERE kind = 'first' AND channel = ? AND status IN ('sent', 'check_manually') ORDER BY id", (channel,)
    ).fetchall()
    return {int(r["lead_id"]): dict(r) for r in rows}


def candidates(conn: sqlite3.Connection, acc_id: int, lowest_acc_id: int) -> tuple[list[dict[str, Any]], date | None]:
    """Leads whose first WhatsApp message left from this number and who may still answer; and the date to read back to."""
    marks = ",".join("?" for _ in REPLY_STAGES_FROM)
    leads = conn.execute(
        f"SELECT * FROM leads WHERE stage IN ({marks}) OR "
        "(stage = 'replied' AND reply_channel = 'whatsapp' AND outcome_at IS NULL) ORDER BY id",
        REPLY_STAGES_FROM,
    ).fetchall()
    firsts = _first_messages(conn)
    everyone = [(int(r["lead_id"]), r["body"]) for r in conn.execute(
        "SELECT lead_id, body FROM messages WHERE channel = 'whatsapp' AND status IN ('sent', 'check_manually') ORDER BY id")]
    out: list[dict[str, Any]] = []
    oldest: date | None = None
    for row in leads:
        first = firsts.get(int(row["id"]))
        if first is None:
            continue
        owner = first["wa_account_id"]
        if not (owner == acc_id or (owner is None and acc_id == lowest_acc_id)):
            continue
        lead = store.lead_dict(row)
        lead["digits"] = contacts.wa_digits(lead.get("phone_e164") or "")
        lead["our_text"] = first["body"]
        lead["bodies"] = ([b for i, b in everyone if i == lead["id"]] + [b for i, b in everyone if i != lead["id"]])
        lead["sent_day"] = None
        out.append(lead)
        try:
            day = date.fromisoformat(str(first["at"])[:10])  # stored as IST ISO text
        except ValueError:
            continue
        lead["sent_day"] = day
        oldest = day if oldest is None or day < oldest else oldest
    return out, (oldest - timedelta(days=1) if oldest else None)


def _digits(text: str) -> str:
    return "".join(ch for ch in text if ch.isdigit())


def match(rows: Any, leads: list[dict[str, Any]]) -> list[tuple[Any, dict[str, Any]]]:
    """Pair chat rows with leads: by phone digits in the title, else by a unique saved-contact name. First row wins.
    Each paired lead gets ``via`` = "phone" or "name" (a name match is weaker: it never puts a lead on Do-Not-Contact)."""
    by_digits: dict[str, dict[str, Any]] = {}
    for lead in leads:
        if lead.get("digits"):
            by_digits.setdefault(lead["digits"], lead)
    out: list[tuple[Any, dict[str, Any]]] = []
    claimed: set[int] = set()
    for row in rows:
        title = (row.title or "").strip()
        digits = _digits(title)
        lead: dict[str, Any] | None = None
        if len(digits) >= 8:
            lead = by_digits.get(digits)
            via = "phone"
        elif len(digits) < 3 and title:
            key = title.casefold()
            hits = [ld for ld in leads
                    if key in ({str(ld.get("name") or "").strip().casefold(),
                                str(ld.get("short_name") or "").strip().casefold()} - {""})]
            lead = hits[0] if len(hits) == 1 else None
            via = "name"
        if lead is None or lead["id"] in claimed:
            continue
        claimed.add(lead["id"])
        lead["via"] = via
        out.append((row, lead))
    return out


# ---- call rows ("Missed voice call", "Voice call"): not a text the lead wrote ------------------------------------
# Whole icon-name tokens only: "ic-microphone" (a voice note = a real reply) must not count as "phone".
_CALL_TOKENS: Final = frozenset({"phone", "call", "callback", "missed", "voicecall", "videocall"})
_MISSED_CALL_RE: Final = re.compile(r"(?:missed|silenced) (?:group )?(?:voice|video) call")
# for the start-up clean-up of already-stored snippets (a call row stored when its symbol was not read)
_CALL_TEXT_RE: Final = re.compile(r"(?:(?:missed|silenced|incoming|outgoing) )?(?:group )?(?:voice|video) call"
                                  r"(?: ?[•·,-] ?[\d:]+(?: ?(?:secs?|seconds?|mins?|minutes?))?)?")


def _is_call_row(row: Any) -> bool:
    for name in (*(getattr(row, "status_icons", ()) or ()), *(getattr(row, "symbol_icons", ()) or ())):
        if _CALL_TOKENS & set(re.split(r"[-_\s.]+", str(name).lower())):
            return True
    return bool(_MISSED_CALL_RE.fullmatch(_clean(getattr(row, "preview", "") or "")))


def is_reply(row: "ChatRow", lead: dict[str, Any], today: date | None = None) -> bool:
    """True when the last message in the chat row is the lead's own (not ours, even if its tick icon was missed)."""
    if row.outgoing or not (row.preview or "").strip():
        return False
    if _is_call_row(row):
        return False  # a (missed) call row: not a text answer
    sent_day = lead.get("sent_day")
    day = parse_row_time(row.time_text or "", today or date.today())
    if sent_day is not None and day is not None and day < sent_day:
        return False  # an older message than our first one: they did not answer it
    return not is_ours(row.preview, lead.get("bodies", ()))


def _is_stop(text: str) -> bool:
    return bool(STOP_RE.match(" ".join(text.lower().split())))


def _answered(conn: sqlite3.Connection, lead_id: int) -> None:
    conn.execute("UPDATE messages SET status = 'rejected', detail = 'lead answered' "
                 "WHERE lead_id = ? AND status IN ('draft', 'approved')", (lead_id,))


def sent_bodies(conn: sqlite3.Connection, lead_id: int, channel: str = "whatsapp") -> list[str]:
    """Every WhatsApp message we sent (or may have sent): this lead's first, then everyone else's (a chat row can show
    our text to another business when a number was shared or the list row was mixed up). For ``channel="email"`` only
    this lead's own sent emails (an email reply is matched to its lead by the mail headers, never by a chat row)."""
    if channel == "email":
        return [r["body"] for r in conn.execute(_EMAIL_BODIES_SQL, (lead_id,))]
    return [r["body"] for r in conn.execute(_SENT_BODIES_SQL, (lead_id,))]


def prior_stage(conn: sqlite3.Connection, lead_id: int, channel: str = "whatsapp") -> str:
    """The stage a lead had before a (wrong) Replied: followed_up / check_manually / contacted, from its messages."""
    if conn.execute("SELECT 1 FROM messages WHERE lead_id = ? AND kind = 'follow_up' "
                    "AND status IN ('sent', 'check_manually')", (lead_id,)).fetchone():
        return "followed_up"
    first = conn.execute("SELECT status FROM messages WHERE lead_id = ? AND kind = 'first' AND channel = ? "
                         "AND status IN ('sent', 'check_manually') ORDER BY id LIMIT 1", (lead_id, channel)).fetchone()
    return "check_manually" if first and first["status"] == "check_manually" else "contacted"


def _restore_followups(conn: sqlite3.Connection, lead_id: int) -> int:
    """Messages rejected only because of a wrong reply go back to draft (never approved), one per kind."""
    restored = 0
    rows = conn.execute("SELECT id, kind FROM messages WHERE lead_id = ? AND status = 'rejected' "
                        "AND detail = 'lead answered' ORDER BY id DESC", (lead_id,)).fetchall()
    for r in rows:
        busy = conn.execute("SELECT 1 FROM messages WHERE lead_id = ? AND kind = ? AND id != ? AND status IN "
                            "('draft', 'approved', 'sending', 'sent', 'check_manually')",
                            (lead_id, r["kind"], r["id"])).fetchone()
        if busy:
            continue
        conn.execute("UPDATE messages SET status = 'draft', detail = 'restored after reply clean-up' WHERE id = ?",
                     (r["id"],))
        restored += 1
    return restored


def apply(conn: sqlite3.Connection, lead: dict[str, Any], text: str, now: datetime, *, allow_stop: bool = True,
          channel: str = "whatsapp", force_auto: str = "") -> str:
    """Record one reply: "new", "stop", "updated", "auto", "same" or "kept". The caller owns the transaction.
    An automatic reply (greeting, away message) is only noted: the lead keeps its stage and its follow-up.
    With ``allow_stop`` False (a chat found only by its saved name) a stop text is only suggested, never applied."""
    fresh = store.get_lead(conn, int(lead["id"]))
    if fresh is None:
        return "kept"
    text = (text or "").strip()
    stage = fresh["stage"]
    label = "email" if channel == "email" else "WhatsApp"
    scanner = stage == "replied" and fresh.get("reply_channel") == channel and fresh.get("outcome_at") is None
    if stage not in REPLY_STAGES_FROM and not scanner:
        return "kept"
    if is_ours(text, sent_bodies(conn, int(fresh["id"]), channel)):
        return "kept"  # our own message, not a reply
    if scanner and text[:300] == (fresh.get("reply_snippet") or ""):
        return "same"
    why = force_auto or ("" if _is_stop(text) else auto_kind(text))
    if why and scanner:
        old = fresh.get("reply_snippet") or ""
        if old and fresh.get("reply_guess") != "auto_reply" and not auto_kind(old) \
                and not is_ours(old, sent_bodies(conn, int(fresh["id"]), channel)):
            return "kept"  # an earlier real reply stands; a later automatic text does not undo it
    if why:
        if scanner:  # the newest message is automatic: back to the stage the lead had before
            store.set_stage(conn, fresh["id"], prior_stage(conn, int(fresh["id"]), channel))
        elif fresh.get("reply_guess") == "auto_reply" and text[:300] == (fresh.get("reply_snippet") or ""):
            return "same"
        conn.execute("UPDATE leads SET reply_snippet = ?, reply_at = ?, reply_channel = ?, "
                     "reply_guess = 'auto_reply', reply_why = ? WHERE id = ?",
                     (text[:300], config.iso(now), channel, why, fresh["id"]))
        store.log(conn, "info", f"{fresh['name']}: automatic {label} reply (kept in follow-ups)")
        return "auto"
    said_stop = _is_stop(text)
    # an email that merely starts like a stop ("Stop me if you have heard this ...") but runs on is a person writing: only suggest
    stop = said_stop and allow_stop and not (channel == "email" and len(text) > 120)
    conn.execute("UPDATE leads SET reply_snippet = ?, reply_at = ?, reply_channel = ?, reply_guess = ?, "
                 "reply_why = ? WHERE id = ?",
                 (text[:300], config.iso(now), channel, "stop" if said_stop else "",
                  "asked to stop" if stop else ("looks like stop - check the chat" if said_stop else ""), fresh["id"]))
    if stop:
        store.set_stage(conn, fresh["id"], "opted_out")
        _answered(conn, fresh["id"])
        store.add_dnc(conn, fresh, f"asked to stop ({label} reply)")
        store.log(conn, "info", f"{fresh['name']}: asked to stop on {label}")
        return "stop"
    if scanner:
        store.log(conn, "info", f"{fresh['name']}: new {label} reply text")
        return "updated"
    store.set_stage(conn, fresh["id"], "replied")
    _answered(conn, fresh["id"])
    store.log(conn, "info", f"{fresh['name']}: replied on {label}")
    return "new"


def classify_pending(conn_factory: Callable[[], Any], settings: dict[str, Any], limit: int = 10) -> tuple[int, int]:
    """Ask the AI to sort replies that have no suggestion yet. Returns (done, errors). No DB lock is held during a call.
    An ``auto_reply`` guess for a scanner-made Replied lead moves it back to the stage it had before."""
    with conn_factory() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, reply_snippet, reply_channel FROM leads WHERE stage = 'replied' "
            "AND reply_channel IN ('whatsapp', 'email') AND "
            "outcome_at IS NULL AND reply_guess = '' AND reply_snippet != '' ORDER BY reply_at DESC, id DESC LIMIT ?",
            (limit,))]
        firsts = _first_messages(conn)
        email_firsts = _first_messages(conn, "email")
    done = errors = streak = 0
    for row in rows:
        our = ((email_firsts if row["reply_channel"] == "email" else firsts).get(row["id"]) or {}).get("body", "")
        try:
            guess, why = writer.classify_reply(settings, our, row["reply_snippet"])
        except writer.AiError:
            errors += 1
            streak += 1
            if streak >= 2:
                break
            continue
        streak = 0
        with conn_factory() as conn, conn:
            if guess == "auto_reply":
                cur = conn.execute("UPDATE leads SET reply_guess = 'auto_reply', reply_why = ?, stage = ?, "
                                   "skip_reason = '', updated_at = ? WHERE id = ? AND stage = 'replied' "
                                   "AND reply_guess = '' AND reply_snippet = ? AND outcome_at IS NULL",
                                   (why or "automatic reply", prior_stage(conn, row["id"], row["reply_channel"]), config.iso(), row["id"],
                                    row["reply_snippet"]))
                if cur.rowcount:
                    _restore_followups(conn, row["id"])
                    store.log(conn, "info", f"lead {row['id']}: the AI says the reply is automatic (back in follow-ups)")
            else:
                conn.execute("UPDATE leads SET reply_guess = ?, reply_why = ? WHERE id = ? AND reply_guess = '' "
                             "AND reply_snippet = ? AND outcome_at IS NULL", (guess, why, row["id"], row["reply_snippet"]))
        done += 1
    return done, errors


def repair_false_replies(conn: sqlite3.Connection, now: datetime | None = None) -> dict[str, int]:
    """Undo Replied marks the scanner made for our own messages or automatic replies. Idempotent; no AI, no network.
    Leads the user decided (``outcome_at``) are never touched. The caller commits."""
    del now  # kept for a uniform call shape; the clean-up needs no clock
    counts = {"ours": 0, "auto": 0, "real": 0, "followups": 0, "lessons": 0}
    earliest = ""
    rows = conn.execute("SELECT id, reply_snippet, reply_at, reply_guess FROM leads WHERE stage = 'replied' "
                        "AND reply_channel = 'whatsapp' AND outcome_at IS NULL ORDER BY id").fetchall()
    for r in rows:
        snippet = r["reply_snippet"] or ""
        ours = is_ours(snippet, sent_bodies(conn, r["id"]))
        why = "" if ours else (auto_kind(snippet) or ("call, not a text" if _CALL_TEXT_RE.fullmatch(_clean(snippet))
                                                      else ""))
        if not (ours or why):
            counts["real"] += 1
            if r["reply_guess"] == "unclear":  # let the AI sort it again, now with the auto_reply option
                conn.execute("UPDATE leads SET reply_guess = '', reply_why = '' WHERE id = ?", (r["id"],))
            continue
        store.set_stage(conn, r["id"], prior_stage(conn, r["id"]))
        if ours:
            conn.execute("UPDATE leads SET reply_snippet = '', reply_at = NULL, reply_guess = '', reply_why = '', "
                         "reply_channel = '' WHERE id = ?", (r["id"],))
            counts["ours"] += 1
        else:
            conn.execute("UPDATE leads SET reply_guess = 'auto_reply', reply_why = ? WHERE id = ?", (why, r["id"]))
            counts["auto"] += 1
        counts["followups"] += _restore_followups(conn, r["id"])
        at = str(r["reply_at"] or "")
        if at and (not earliest or at < earliest):
            earliest = at
    if counts["ours"] + counts["auto"] and earliest:
        cur = conn.execute("UPDATE lessons SET status = 'off' WHERE status = 'on' AND source != 'user' AND created_at >= ?", (earliest,))
        counts["lessons"] = cur.rowcount
    if counts["ours"] + counts["auto"] + counts["followups"] + counts["lessons"]:
        store.log(conn, "info", f"reply clean-up: {counts['ours']} were our own messages, {counts['auto']} automatic "
                                f"replies, {counts['real']} real replies kept, {counts['followups']} follow-ups back to "
                                f"draft, {counts['lessons']} lessons turned off (learned from wrong replies)")
    return counts


def clear_own_reply(conn: sqlite3.Connection, lead: dict[str, Any], preview: str) -> bool:
    """A chat row whose last message is OURS (by its tick icon) and whose text equals the lead's stored "reply" or
    auto-reply note: that stored text was our own message typed on the phone. Clear it (a Replied lead goes back to
    the stage it had). Never for a user-decided lead or a non-WhatsApp reply. The caller commits and checks the icon."""
    fresh = store.get_lead(conn, int(lead["id"]))
    if fresh is None or fresh.get("outcome_at") is not None or fresh.get("reply_channel") != "whatsapp":
        return False
    snippet = (fresh.get("reply_snippet") or "").strip()
    stage = fresh["stage"]
    if not snippet or not (stage in REPLY_STAGES_FROM or stage == "replied") or not is_ours(preview, [snippet]):
        return False
    if stage == "replied":
        store.set_stage(conn, fresh["id"], prior_stage(conn, int(fresh["id"])))
        _restore_followups(conn, int(fresh["id"]))
    conn.execute("UPDATE leads SET reply_snippet = '', reply_at = NULL, reply_guess = '', reply_why = '', "
                 "reply_channel = '' WHERE id = ?", (fresh["id"],))
    store.log(conn, "info", f"{fresh['name']}: earlier reply was our own message - cleared")
    return True


def _read_list(window: Any, stop_before: date | None, today: date | None, restore: bool) -> Any:
    try:
        return window.read_chat_list(stop_before, today=today, restore=restore)
    except TypeError:  # an older reader without the restore option
        return window.read_chat_list(stop_before, today=today)


def scan_number(window: Any, acc: dict[str, Any], settings: dict[str, Any], *, today: date | None = None,
                ai: bool = True, restore: bool = False) -> dict[str, Any]:
    """Read one number's chat list and record the replies. Never opens a chat. ``restore`` (the button only) lets the
    reader un-minimise the window."""
    label = str(acc.get("label") or f"WhatsApp {acc['id']}")
    out: dict[str, Any] = {"screen": "skipped", "chats": 0, "new": 0, "stop": 0, "updated": 0, "already": 0,
                           "auto": 0, "ours": 0, "cleared": 0, "visibility": "", "ai_done": 0, "ai_errors": 0, "outline": "",
                           "text": ""}
    with store.db() as conn:
        lowest = min((a["id"] for a in wa_accounts.list_all(conn)), default=int(acc["id"]))
        leads, stop_before = candidates(conn, int(acc["id"]), lowest)
    if not leads:
        out["text"] = f"{label}: no leads waiting for a reply"
        return out
    chat = _read_list(window, stop_before, today, restore)
    out["screen"] = chat.screen
    out["outline"] = getattr(chat, "outline", "") or ""
    out["visibility"] = getattr(chat, "visibility", "") or ""
    if chat.screen != "ready":
        out["text"] = f"{label}: WhatsApp is not ready ({chat.screen})"
        return out
    rows = list(chat.rows)
    out["chats"] = len(rows)
    now = config.now_ist()
    ours_by_text = outgoing_seen = 0
    status_names: list[str] = []
    for row in rows:
        for name in getattr(row, "status_icons", ()) or ():
            if name not in status_names:
                status_names.append(name)
    for row, lead in match(rows, leads):
        text_ours = is_ours(row.preview, lead.get("bodies", ()))
        outgoing_seen += int(bool(row.outgoing))
        if row.outgoing or text_ours:
            out["ours"] += 1
            ours_by_text += int(text_ours and not row.outgoing)
            if row.outgoing and (lead.get("reply_snippet") or "").strip():  # decided by the icon, never by text alone
                with store.db() as conn, conn:
                    out["cleared"] += int(clear_own_reply(conn, lead, row.preview))
            continue
        if not is_reply(row, lead, today):
            continue
        with store.db() as conn, conn:
            result = apply(conn, lead, row.preview, now, allow_stop=lead.get("via") == "phone")
        if result == "auto" or (result == "same" and auto_kind(row.preview)):
            out["auto"] += 1
        elif result in ("same", "kept"):
            out["already"] += 1
        else:
            out[result] += 1
    noticks = ours_by_text >= 5 and outgoing_seen == 0
    if noticks:
        save = getattr(window, "save_outline", None)
        if callable(save):
            try:
                save("chatlist-noticks", root="#pane-side")
            except Exception:
                pass
    if ai:
        out["ai_done"], out["ai_errors"] = classify_pending(store.db, settings)
    parts = [f"{label}: {out['chats']} chats read", f"{out['ours']} our message last", f"{out['new']} new replies"]
    if out["updated"]:
        parts.append(f"{out['updated']} changed their reply")
    parts += [f"{out['auto']} auto-replies", f"{out['stop']} said stop", f"{out['already']} already marked"]
    if out["visibility"] == "hidden":
        parts.append(f"window minimised - only the top {out['chats']} chats read")
    if out["cleared"]:
        parts.append(f"{out['cleared']} earlier replies were our own messages - cleared")
    if out["ai_errors"]:
        parts.append(f"AI could not sort {out['ai_errors']} replies")
    if noticks:
        seen = f" (icons seen: {', '.join(status_names[:8])})" if status_names else ""
        parts.append(f"tick icons not recognised{seen} - outline saved")
    if not out["chats"] and out["outline"]:
        parts.append("chat list could not be read - outline saved")
    out["text"] = ", ".join(parts)
    return out
