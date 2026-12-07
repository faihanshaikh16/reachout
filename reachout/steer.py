"""Steering the drafts from results: which style to try next, which examples to show the AI, what to avoid.

Everything here is read-only on the database. ``writer`` is imported lazily inside functions (writer imports steer
lazily too, so there is no import cycle).
"""

import random
import re
import sqlite3
from datetime import timedelta
from typing import Any

from reachout import config, market as market_mod
from reachout.segment import segment_clause

NO_SITE_CODE = "no_website"
OUTCOME_STAGES = ("replied", "interested", "not_interested", "opted_out")
MATURE_DAYS = 3
MAX_WINNERS = 2
MAX_EXAMPLES = 3
MAX_AVOID = 2
EDIT_STATUSES = ("approved", "sent", "sending", "check_manually", "draft")


def _market_sql(market: str) -> str:
    return market_mod.MARKET_SQL["intl" if market == "intl" else "india"]


def _pitch_sql(no_site: bool, segment: str = "local") -> str:
    if segment == "ecom":  # one e-commerce pitch at a time (hiring / amazon_audit): the code is the parameter
        return "m.finding_code = ?"
    return "m.finding_code = ?" if no_site else "m.finding_code NOT IN (?, 'hiring', 'amazon_audit')"


def _seg(segment: str) -> tuple[str, tuple[Any, ...]]:
    sql, params = segment_clause("ecom" if segment == "ecom" else "local")
    return f" AND {sql} ", params


def _angles(market: str, no_site: bool) -> list[str]:
    from reachout import writer

    angles = list(writer.NO_SITE_ANGLES if no_site else writer.ANGLES)
    if market == "intl":
        angles = [a for a in angles if a != "local_helper"]
    return angles


def mask(text: str, name: str, short_name: str) -> str:
    """Replace the business's full Maps title and its short name with ``<BUSINESS>``."""
    from reachout import writer

    out = writer.replace_listing(text or "", name or "", "<BUSINESS>")
    for part in sorted({short_name or "", writer.short_business_name(name or "")} - {""}, key=len, reverse=True):
        out = re.sub(re.escape(part), "<BUSINESS>", out, flags=re.I)
    return out


# ----------------------------------------------------------------------------------------------------------------
# angle
# ----------------------------------------------------------------------------------------------------------------
def pick_angle(conn: sqlite3.Connection, channel: str, *, market: str, no_site: bool,
               learning: bool) -> tuple[str, str]:
    """(angle, note). Learning off: the fewest-sent rotation. Learning on: Thompson sampling over the results."""
    from reachout import writer

    if not learning and market != "intl":
        return writer.choose_angle(conn, channel), ""
    angles = _angles(market, no_site)
    if not learning:
        counts = dict.fromkeys(angles, 0)
        for row in conn.execute(
            f"SELECT m.angle, COUNT(*) AS n FROM messages m JOIN leads l ON l.id = m.lead_id "
            f"WHERE m.kind = 'first' AND m.channel = ? AND m.status = 'sent' AND {_market_sql(market)} "
            f"GROUP BY m.angle", (channel,)
        ):
            if row["angle"] in counts:
                counts[row["angle"]] = row["n"]
        fewest = min(counts.values())
        return random.choice([a for a, n in counts.items() if n == fewest]), ""
    cutoff = config.iso(config.now_ist() - timedelta(days=MATURE_DAYS))
    stages = ",".join("?" * len(OUTCOME_STAGES))
    n = dict.fromkeys(angles, 0)
    wins = dict.fromkeys(angles, 0.0)
    rows = conn.execute(
        f"SELECT m.angle, l.stage, l.reply_guess FROM messages m JOIN leads l ON l.id = m.lead_id "
        f"WHERE m.kind = 'first' AND m.channel = ? AND m.status = 'sent' AND l.is_test = 0 "
        f"AND m.source != 'legacy' AND {_pitch_sql(no_site)} AND {_market_sql(market)} "
        f"AND (m.sent_at <= ? OR l.stage IN ({stages}))",
        (channel, NO_SITE_CODE, cutoff, *OUTCOME_STAGES),
    ).fetchall()
    for r in rows:
        if r["angle"] not in n:
            continue
        n[r["angle"]] += 1
        if r["stage"] == "interested":
            wins[r["angle"]] += 1.0
        elif r["stage"] == "replied" and (r["reply_guess"] or "") not in ("stop", "not_interested", "auto_reply"):
            wins[r["angle"]] += 0.5
    scores = {a: random.betavariate(1 + wins[a], 1 + max(n[a] - wins[a], 0)) for a in angles}
    best = max(angles, key=lambda a: scores[a])
    label = best.replace("_", " ")
    if any(n.values()):
        return best, f"style: {label} (picked by results)"
    return best, f"style: {label} (trying styles)"


# ----------------------------------------------------------------------------------------------------------------
# examples
# ----------------------------------------------------------------------------------------------------------------
def pick_examples(conn: sqlite3.Connection, channel: str, language: str, *, market: str, no_site: bool,
                  learning: bool, segment: str = "local", code: str = "") -> list[dict[str, Any]]:
    from reachout import writer

    ecom = segment == "ecom"
    if not ecom and not learning and market != "intl":
        return writer.pick_examples(conn, channel, language, no_site=no_site)
    seg_sql, seg_params = _seg(segment)
    rows = conn.execute(
        f"SELECT m.core, m.core_final, m.angle, l.category, l.name, l.short_name, m.subject "
        f"FROM messages m JOIN leads l ON l.id = m.lead_id "
        f"WHERE m.kind = 'first' AND m.channel = ? AND m.status = 'sent' AND l.is_test = 0 "
        f"AND m.source NOT IN ('template', 'legacy') AND (m.core != '' OR m.core_final != '') "
        f"AND {_pitch_sql(no_site, segment)} AND {_market_sql(market)}{seg_sql}"
        f"AND (l.stage = 'interested' OR (l.stage = 'replied' AND l.reply_guess = 'interested')) "
        f"ORDER BY (l.stage = 'interested') DESC, m.sent_at DESC LIMIT ?",
        (channel, code if ecom else NO_SITE_CODE, *seg_params, MAX_WINNERS),
    ).fetchall()
    winners: list[dict[str, Any]] = []
    for r in rows:
        text = r["core_final"] or r["core"]
        winners.append({"angle": r["angle"], "category": r["category"],
                        "core_en": mask(text, r["name"], r["short_name"])})
    pool = (writer.ecom_gold(code) if ecom else writer.NO_SITE_GOLD if no_site else writer.GOLD_EXAMPLES)
    if market == "intl":  # never the "in person" example abroad: use the other channel's gold if needed
        usable = [e for e in pool if e.get("angle") != "local_helper"]
        gold = [dict(e) for e in usable if e["channel"] == channel] or [dict(e) for e in usable]
    else:
        gold = [dict(e) for e in pool if e["channel"] == channel] or [dict(e) for e in pool]
    if language == "en":
        for example in gold:
            example.pop("core_local", None)
    return (winners + gold)[:MAX_EXAMPLES]


# ----------------------------------------------------------------------------------------------------------------
# avoid / edits / lessons
# ----------------------------------------------------------------------------------------------------------------
def avoid_list(conn: sqlite3.Connection, channel: str, *, market: str, no_site: bool, segment: str = "local",
               code: str = "") -> list[dict[str, Any]]:
    seg_sql, seg_params = _seg(segment)
    pitch = code if segment == "ecom" else NO_SITE_CODE
    base = (f"SELECT m.core, m.core_final, m.reject_reason, l.name, l.short_name FROM messages m "
            f"JOIN leads l ON l.id = m.lead_id WHERE m.kind = 'first' AND m.channel = ? AND l.is_test = 0 "
            f"AND m.core != '' AND {_pitch_sql(no_site, segment)} AND {_market_sql(market)}{seg_sql}")
    out: list[dict[str, Any]] = []
    for r in conn.execute(base + "AND m.detail = 'rejected by you' ORDER BY m.id DESC LIMIT ?",
                          (channel, pitch, *seg_params, MAX_AVOID)):
        why = "you rejected it" + (": " + r["reject_reason"] if r["reject_reason"] else "")
        out.append({"why": why, "core_en": mask(r["core"], r["name"], r["short_name"])})
    for stage, why in (("opted_out", "they asked to stop"), ("not_interested", "not interested")):
        if len(out) >= MAX_AVOID:
            break
        for r in conn.execute(base + "AND m.status = 'sent' AND l.stage = ? ORDER BY m.sent_at DESC LIMIT ?",
                              (channel, pitch, *seg_params, stage, MAX_AVOID - len(out))):
            out.append({"why": why, "core_en": mask(r["core"], r["name"], r["short_name"])})
    return out[:MAX_AVOID]


def user_edits(conn: sqlite3.Connection, channel: str, *, market: str, segment: str = "local",
               code: str = "") -> list[dict[str, Any]]:
    marks = ",".join("?" * len(EDIT_STATUSES))
    seg_sql, seg_params = _seg(segment)
    ecom = segment == "ecom"
    rows = conn.execute(
        f"SELECT m.core, m.core_final, l.name, l.short_name FROM messages m JOIN leads l ON l.id = m.lead_id "
        f"WHERE m.kind = 'first' AND m.channel = ? AND l.is_test = 0 AND m.source = 'edited' "
        f"AND m.status IN ({marks}) AND m.core_final != '' AND m.core_final != m.core "
        f"AND {'m.finding_code = ?' if ecom else 'm.finding_code NOT IN (?, ?)'} "
        f"AND {_market_sql(market)}{seg_sql}"
        f"ORDER BY m.id DESC LIMIT 3",
        (channel, *EDIT_STATUSES, *((code,) if ecom else ("hiring", "amazon_audit")), *seg_params)
    ).fetchall()
    return [{"ai_wrote": mask(r["core"], r["name"], r["short_name"])[:600],
             "you_changed_to": mask(r["core_final"], r["name"], r["short_name"])[:600]} for r in rows]


def lessons_for(conn: sqlite3.Connection, market: str, segment: str = "local") -> list[str]:
    return [r["text"] for r in conn.execute(
        "SELECT text FROM lessons WHERE market = ? AND segment = ? AND status = 'on' "
        "ORDER BY source = 'user' DESC, id DESC LIMIT 8", (market, "ecom" if segment == "ecom" else "local"))]


# ----------------------------------------------------------------------------------------------------------------
# what the user changed
# ----------------------------------------------------------------------------------------------------------------
def core_final(ai_body: str, core: str, new_body: str) -> str:
    """The user's version of the AI core: the part of ``new_body`` between the unchanged text before and after the
    core in ``ai_body``. "" when nothing can be told safely (greeting changed, core not unique, no real change)."""
    if not core or not ai_body or ai_body.count(core) != 1:
        return ""
    prefix, _, suffix = ai_body.partition(core)
    if not (new_body.startswith(prefix) and new_body.endswith(suffix)
            and len(new_body) >= len(prefix) + len(suffix)):
        return ""
    middle = new_body[len(prefix):len(new_body) - len(suffix)].strip()
    return "" if (not middle or middle == core.strip()) else middle
