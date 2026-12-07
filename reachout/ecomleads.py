"""E-commerce sellers found from a marketplace export (Amazon now): score, find contacts, import as leads.

Same finders as Hiring brands (``jobleads.find_website`` / ``find_email`` / Maps lookup with the same spacing and
shared daily cap); nothing here talks to the network except through them.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from reachout import amazon_score, dbdriver, jobleads, store
from reachout.config import iso, now_ist
from reachout.contacts import clean_email, host_of, phone_info

DEFAULT_SKIP = ("Pesco", "iScale", "Tynor")
STATUSES = ("new", "website_needed", "no_contact", "ready", "imported", "not_fit", "skipped")
OPEN_STATUSES = ("new", "website_needed", "no_contact")
TABLE = "ecom_candidates"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ecom_candidates (
    id INTEGER PRIMARY KEY,
    marketplace TEXT NOT NULL DEFAULT 'amazon',
    brand TEXT NOT NULL,
    brand_key TEXT NOT NULL UNIQUE,
    country TEXT NOT NULL DEFAULT '',
    score INTEGER NOT NULL DEFAULT 0,
    fit_band TEXT NOT NULL DEFAULT '',
    findings TEXT NOT NULL DEFAULT '[]',
    sample_asin TEXT NOT NULL DEFAULT '',
    sample_title TEXT NOT NULL DEFAULT '',
    product_url TEXT NOT NULL DEFAULT '',
    monthly_revenue REAL NOT NULL DEFAULT 0,
    website TEXT NOT NULL DEFAULT '',
    website_source TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    maps_name TEXT NOT NULL DEFAULT '',
    maps_url TEXT NOT NULL DEFAULT '',
    maps_tried_at TEXT,
    status TEXT NOT NULL DEFAULT 'new',
    reason TEXT NOT NULL DEFAULT '',
    lead_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ecom_candidates_status ON ecom_candidates(status);
CREATE TABLE IF NOT EXISTS ecom_products (
    id INTEGER PRIMARY KEY,
    candidate_id INTEGER NOT NULL,
    asin TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    revenue REAL NOT NULL DEFAULT 0,
    price REAL,
    rating REAL,
    reviews REAL,
    images REAL,
    fulfillment TEXT NOT NULL DEFAULT '',
    trend REAL,
    s2r REAL,
    score INTEGER NOT NULL DEFAULT 0,
    findings TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS ecom_products_candidate ON ecom_products(candidate_id);
"""

# columns added after the first release (an older database gets them once)
_NEW_COLUMNS = (
    ("asins", "INTEGER NOT NULL DEFAULT 0"), ("category", "TEXT NOT NULL DEFAULT ''"),
    ("seller", "TEXT NOT NULL DEFAULT ''"), ("added_by", "TEXT NOT NULL DEFAULT 'h10'"),
    ("email_source", "TEXT NOT NULL DEFAULT ''"), ("phone_source", "TEXT NOT NULL DEFAULT ''"),
    ("contact_name", "TEXT NOT NULL DEFAULT ''"), ("found_via", "TEXT NOT NULL DEFAULT ''"),
    ("note", "TEXT NOT NULL DEFAULT ''"), ("check_log", "TEXT NOT NULL DEFAULT '[]'"),
)
FOUND_VIA = ("LinkedIn", "Instagram", "Facebook", "Website", "Amazon", "Call", "Other")
CONTACT_KEYS = ("email", "phone", "website", "contact_name", "found_via", "note")
LOG_MAX = 60


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(ecom_candidates)")}
    for col, decl in _NEW_COLUMNS:
        if col not in cols:
            try:
                conn.execute(f"ALTER TABLE ecom_candidates ADD COLUMN {col} {decl}")
            except dbdriver.OperationalError:  # another thread added it a moment ago
                pass
    # rows found before sources were recorded: an email came from the site, a phone from Maps
    conn.execute("UPDATE ecom_candidates SET email_source = 'site' WHERE email != '' AND email_source = ''")
    conn.execute("UPDATE ecom_candidates SET phone_source = 'maps' WHERE phone != '' AND phone_source = ''")
    conn.commit()


def brand_key(brand: str, marketplace: str = "amazon") -> str:
    return f"{jobleads._squash(brand)}|{marketplace}"


def latest_h10_file(folder: str | Path) -> Path | None:
    """The newest Helium 10 Black Box export (.xlsx / .csv) in the folder, or None."""
    p = Path(folder)
    if not p.is_dir():
        return None
    found = [f for f in p.iterdir() if f.is_file() and f.suffix.lower() in (".xlsx", ".csv")
             and "blackbox" in f.name.lower() and not f.name.startswith("~$")]
    return max(found, key=lambda f: f.stat().st_mtime) if found else None


def _initial(b: dict[str, Any]) -> tuple[str, str]:
    if b["fit_band"] != amazon_score.GOOD:
        return "skipped", "revenue " + b["fit_band"].replace("_", " ")
    if b["overseas"]:
        return "skipped", "overseas seller, hard to reach"
    if b["score"] < 2:
        return "skipped", "listing is not weak enough (score under 2)"
    return "new", ""


def score_file(conn: sqlite3.Connection, path: str | Path, skip_brands: Any = DEFAULT_SKIP,
               marketplace: str = "amazon") -> dict[str, Any]:
    """Score the export and store every brand once (re-running updates scores, never resets a worked row)."""
    ensure_schema(conn)
    rows = amazon_score.load_h10(path)
    skipped_names = {r["brand"].strip().casefold() for r in rows
                     if amazon_score.skip_reason(r["brand"], skip_brands) == "on the skip list"}
    brands = amazon_score.score_brands(rows, skip_brands)
    added = updated = too_small = too_big = 0
    now = iso()
    for b in brands:
        key = brand_key(b["brand"], marketplace)
        status, reason = _initial(b)
        country = b["country"] if b["overseas"] else "IN"
        too_small += b["fit_band"] == amazon_score.SMALL
        too_big += b["fit_band"] == amazon_score.BIG
        data = (b["score"], b["fit_band"], json.dumps(b["findings"], ensure_ascii=False), b["sample_asin"],
                b["sample_title"], b["product_url"], float(b["monthly_revenue"]), country)
        more = (int(b.get("asins") or 0), b.get("category") or "", b.get("seller") or "")
        cur = conn.execute("SELECT id, status FROM ecom_candidates WHERE brand_key = ?", (key,)).fetchone()
        if cur is None:
            conn.execute("INSERT INTO ecom_candidates (marketplace, brand, brand_key, score, fit_band, findings, "
                         "sample_asin, sample_title, product_url, monthly_revenue, country, asins, category, seller, "
                         "status, reason, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (marketplace, b["brand"], key, *data, *more, status, reason, now, now))
            cid = int(conn.execute("SELECT id FROM ecom_candidates WHERE brand_key = ?", (key,)).fetchone()["id"])
            added += 1
        else:
            cid = int(cur["id"])
            conn.execute("UPDATE ecom_candidates SET score=?, fit_band=?, findings=?, sample_asin=?, sample_title=?, "
                         "product_url=?, monthly_revenue=?, country=?, asins=?, category=?, seller=?, added_by='h10', "
                         "updated_at=? WHERE id=?", (*data, *more, now, cid))
            if cur["status"] in ("new", "skipped"):
                conn.execute("UPDATE ecom_candidates SET status=?, reason=? WHERE id=?", (status, reason, cur["id"]))
            updated += 1
        _store_products(conn, cid, b.get("listings") or [])
    for name in skipped_names:  # a brand put on the skip list later leaves the open list
        conn.execute("UPDATE ecom_candidates SET status='skipped', reason='on the skip list', updated_at=? "
                     "WHERE brand_key=? AND status IN ('new','website_needed','no_contact','ready')",
                     (now, brand_key(name, marketplace)))
    conn.commit()
    good = sum(1 for b in brands if b["fit_band"] == amazon_score.GOOD)
    text = (f"{len(brands)} brands scored ({good} good fit): {added} new, {updated} updated; "
            f"{too_small} too small, {too_big} too big, {len(skipped_names)} on the skip list.")
    return {"added": added, "updated": updated, "skipped_brands": len(skipped_names), "too_small": too_small,
            "too_big": too_big, "text": text}


def _store_products(conn: sqlite3.Connection, cid: int, listings: list[dict[str, Any]]) -> None:
    """A brand's product rows are replaced by the ones in the latest file."""
    conn.execute("DELETE FROM ecom_products WHERE candidate_id = ?", (cid,))
    for p in listings:
        conn.execute("INSERT INTO ecom_products (candidate_id, asin, title, url, revenue, price, rating, reviews, images, "
                     "fulfillment, trend, s2r, score, findings) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (cid, p["asin"], p["title"], p["url"], float(p["revenue"] or 0), p["price"], p["rating"], p["reviews"],
                      p["images"], p["fulfillment"], p["trend"], p["s2r"], int(p["score"]),
                      json.dumps(p["findings"], ensure_ascii=False)))


def _json_list(text: Any) -> list[Any]:
    try:
        value = json.loads(text or "[]")
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def list_candidates(conn: sqlite3.Connection, status: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM ecom_candidates" + (" WHERE status = ?" if status else "") + " ORDER BY score DESC, id"
    out = []
    for r in conn.execute(sql, (status,) if status else ()):
        d = dict(r)
        d["findings"] = _json_list(d["findings"])
        d.pop("check_log", None)  # only the detail view carries it
        out.append(d)
    return out


def counts(conn: sqlite3.Connection) -> dict[str, int]:
    out = dict.fromkeys(STATUSES, 0)
    for r in conn.execute("SELECT status, COUNT(*) AS n FROM ecom_candidates GROUP BY status"):
        out[r["status"]] = int(r["n"])
    return out


def _set(conn: sqlite3.Connection, cid: int, **fields: Any) -> None:
    jobleads._set_in(conn, TABLE, cid, **fields)


def _region(country: str) -> str:
    return country if len(country or "") == 2 else "IN"


def _add_log(conn: sqlite3.Connection, cid: int, notes: list[str]) -> None:
    """Append plain-words lines to a brand's check log (newest last, the last LOG_MAX kept)."""
    notes = [n for n in notes if n]
    if not notes:
        return
    row = conn.execute("SELECT check_log FROM ecom_candidates WHERE id = ?", (cid,)).fetchone()
    if row is None:
        return
    log = _json_list(row["check_log"])
    at = iso()
    log.extend({"at": at, "text": n[:300]} for n in notes)
    conn.execute("UPDATE ecom_candidates SET check_log = ? WHERE id = ?",
                 (json.dumps(log[-LOG_MAX:], ensure_ascii=False), cid))
    conn.commit()


def _store_maps_place(conn: sqlite3.Connection, cid: int, place: dict[str, Any]) -> None:
    """What Maps showed (name, link, phone); a phone you typed is never replaced by it."""
    row = conn.execute("SELECT phone, phone_source FROM ecom_candidates WHERE id = ?", (cid,)).fetchone()
    jobleads.store_place(conn, cid, place, TABLE)
    if row is not None and row["phone_source"] == "manual":
        _set(conn, cid, phone=row["phone"])
    elif str(place.get("phone") or "").strip():
        _set(conn, cid, phone_source="maps")


def _outcome_detail(row: Any, outcome: str) -> str:
    if outcome == "ready":
        return f"Email {row['email']} found" + (" on the brand's website" if row["email_source"] in ("site", "") else "")
    if outcome == "phone_only":
        return "Only a phone number (from Google Maps) - WhatsApp"
    return str(row["reason"] or "")


def process(conn: sqlite3.Connection, ids: list[int] | None = None, progress: Callable[[str], None] | None = None,
            should_stop: Callable[[], bool] | None = None, maps_on: bool = True, maps_cap: int = 40, *,
            maps: Callable[[str, str, str], dict[str, Any] | None] | None = None, maps_gap: float = 25,
            limit: int | None = None, http_get: jobleads.HttpGet | None = None,
            mx: Callable[[str], bool] | None = None, dns_ok: Callable[[str], bool] | None = None,
            clock: Callable[[], float] | None = None, sleep: Callable[[float], None] | None = None,
            events: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Website -> safe email -> Maps (website / phone) for every 'new' brand (or the open ones in ``ids``).

    ``events`` gets a dict {done, total, brand, step, tally, recent} whenever the brand or the step changes; the steps
    are reported by wrapping the page fetcher, the e-mail check, Maps and the Maps wait (jobleads is not touched)."""
    from mapsscraper.enrich.crawl import WebClass, classify_website

    ensure_schema(conn)
    fetch = jobleads._Fetcher(http_get)
    mx_inner = mx or jobleads._default_mx
    mx_cache: dict[str, bool] = {}
    clk = clock or time.monotonic
    sleep_inner = sleep or time.sleep
    use_maps = bool(maps_on and maps is not None)
    out = {"done": 0, "ready": 0, "website_needed": 0, "no_contact": 0, "maps_used": 0, "phone_only": 0}
    if ids is None:
        rows = conn.execute("SELECT * FROM ecom_candidates WHERE status = 'new' ORDER BY score DESC, id").fetchall()
    elif ids:
        marks = ",".join("?" for _ in ids)
        rows = conn.execute(f"SELECT * FROM ecom_candidates WHERE status IN ('new','website_needed','no_contact') "
                            f"AND id IN ({marks}) ORDER BY score DESC, id", [int(i) for i in ids]).fetchall()
    else:
        rows = []
    rows = rows[: limit or None]
    total = len(rows)
    tally = {"ready": 0, "phone_only": 0, "website_needed": 0, "no_contact": 0}
    recent: list[dict[str, str]] = []
    cur = {"brand": "", "step": "", "done": 0, "phase": ""}

    def emit() -> None:
        if events:
            events({"done": cur["done"], "total": total, "brand": cur["brand"], "step": cur["step"],
                    "tally": dict(tally), "recent": list(recent)})

    def step(text: str) -> None:
        cur["step"] = text
        emit()

    def fetch_logged(url: str, _orig: Any = fetch.fetch) -> tuple[int, str, str]:
        if cur["phase"] != "guess" and not url.endswith("/robots.txt"):
            parts = urllib.parse.urlsplit(url)
            step("Reading " + parts.netloc + (parts.path.rstrip("/") if parts.path not in ("", "/") else ""))
        return _orig(url)

    fetch.fetch = fetch_logged  # type: ignore[method-assign]

    def mx_fn(domain: str) -> bool:
        step("Checking the email can receive mail")
        return mx_inner(domain)

    def sleep_fn(seconds: float) -> None:
        left = (run.gap - (clk() - run.last)) if run.last is not None else seconds
        step(f"Waiting {max(1, round(left))} s before the next Google Maps search")
        sleep_inner(seconds)

    run = jobleads.MapsRun(conn, TABLE, int(maps_cap), float(maps_gap), should_stop=should_stop, clock=clk,
                           sleep=sleep_fn)

    def maps_logged(name: str, city: str, country: str) -> dict[str, Any] | None:
        step("Looking up on Google Maps")
        return maps(name, city, country)  # type: ignore[misc]

    def finish(cid: int, status: str, reason: str) -> None:
        _set(conn, cid, status=status, reason=reason)
        out[status] += 1
        out["done"] += 1

    def handle(row: Any, notes: list[str]) -> bool:
        """One brand. True = stop the whole run."""
        cid, brand = int(row["id"]), row["brand"]
        region = _region(row["country"])
        website = row["website"]
        looked = False
        if not website:
            cur["phase"] = "guess"
            step("Guessing the website")
            website, why = jobleads.find_website(brand, region, fetch, dns_ok)
            if website:
                _set(conn, cid, website=website, website_source="guess", reason=why)
                notes.append(why[0].upper() + why[1:] if why else "Guessed the website from the name")
            else:
                notes.append("Guessed website addresses from the name - no matching site opened")
        cur["phase"] = ""
        if not website and use_maps:
            kind, place = run.lookup(cid, maps_logged, brand, "", region)  # type: ignore[arg-type]
            if kind == "stop":
                return True
            if kind == "unavailable":
                notes.append("Google Maps could not be used (paused for this run) - left for later")
                return False  # stays 'new'
            if kind == "cap":
                notes.append("Google Maps daily limit reached - skipped the lookup")
            if kind == "done":
                looked = True
                if not place:
                    notes.append("Google Maps: no match found")
                else:
                    _store_maps_place(conn, cid, place)
                    matched = jobleads.names_match(brand, str(place.get("name") or ""))
                    notes.append(f"Google Maps: found \"{place.get('name') or ''}\" - "
                                 + ("the name matches" if matched else "the name does not match, so it was ignored"))
                    if matched:
                        site = str(place.get("website") or "").strip()
                        if site and classify_website(site).web_class is WebClass.SITE:
                            website = jobleads.clean_site(jobleads.prefer_bare_domain(jobleads.clean_site(site), fetch))
                            _set(conn, cid, website=website, website_source="maps")
                            notes.append(f"Website taken from Google Maps: {website}")
                        elif jobleads.phone_only(conn, cid, brand, region, out, table=TABLE):
                            notes.append("Google Maps lists no website, but it lists a phone number - WhatsApp only")
                            return False
                        else:
                            notes.append("Google Maps lists no website and no usable phone")
                            finish(cid, "no_contact", "found on Google Maps, but it lists no website")
                            return False
        if not website:
            notes.append("No website found - waiting for you to type one in")
            finish(cid, "website_needed", "no website found (type one in)")
            return False
        cur["phase"] = "live"
        step(f"Opening {jobleads.host_of(website) or website}")
        home, body, status, reason = jobleads._live_check(website, fetch)
        email = ""
        if not status:
            cur["phase"] = "email"
            email, why = jobleads.find_email(home, body, fetch, mx_fn, mx_cache)
            if not email:
                status, reason = "no_email", why
        cur["phase"] = ""
        if status:
            notes.append(f"Website check: {reason}")
            if use_maps and not looked and not row["maps_tried_at"] and not run.off \
                    and not jobleads.phone_only(conn, cid, brand, region, out, check_only=True, table=TABLE):
                kind, place = run.lookup(cid, maps_logged, brand, "", region)  # type: ignore[arg-type]
                if kind == "stop":
                    return True
                if kind == "done" and place:
                    _store_maps_place(conn, cid, place)
                    notes.append(f"Google Maps: found \"{place.get('name') or ''}\"")
            if jobleads.phone_only(conn, cid, brand, region, out, table=TABLE):
                notes.append("No safe email, but a phone number from Google Maps - WhatsApp only")
                return False
            finish(cid, "no_contact", reason)
            return False
        notes.append(f"Email found on the site: {email}")
        _set(conn, cid, email=email, email_source="site", status="ready", reason="")
        out["ready"] += 1
        out["done"] += 1
        return False

    emit()
    for row in rows:
        if should_stop and should_stop():
            break
        cur.update(brand=row["brand"], step="Starting")
        if progress:
            progress(f"Checking {row['brand']} ({cur['done'] + 1} of {total})")
        emit()
        notes: list[str] = []
        halted = handle(row, notes)
        _add_log(conn, int(row["id"]), notes)
        after = conn.execute("SELECT status, reason, email, email_source FROM ecom_candidates WHERE id = ?",
                             (row["id"],)).fetchone()
        outcome = ""
        if after["status"] == "ready":
            outcome = "phone_only" if str(after["reason"]).startswith("phone only") else "ready"
        elif after["status"] in ("website_needed", "no_contact"):
            outcome = after["status"]
        elif not halted:
            outcome = "error"  # still 'new': Maps could not be used, the brand is left for later
        if outcome:
            if outcome != "error":
                tally[outcome] += 1
            cur["done"] += 1
            recent.insert(0, {"brand": row["brand"], "outcome": outcome,
                              "detail": (notes[-1] if outcome == "error" and notes else _outcome_detail(after, outcome))})
            del recent[30:]
        cur.update(brand="", step="")
        emit()
        if halted:
            break
    run_used = run.used
    out["maps_used"] = run_used
    out["maps_paused"] = run.off
    out["text"] = (f"{out['done']} checked: {out['ready']} ready ({out['phone_only']} by phone only), "
                   f"{out['website_needed']} need a website, {out['no_contact']} without a contact"
                   + (f"; {run_used} Maps lookups." if run_used else ".")
                   + (f" Maps lookups paused for this run: {run.off}." if run.off else ""))
    return out


def mark_not_fit(conn: sqlite3.Connection, cid: int) -> bool:
    cur = conn.execute("UPDATE ecom_candidates SET status='not_fit', reason='not a fit (you)', updated_at=? "
                       "WHERE id=? AND status NOT IN ('imported','not_fit')", (iso(), int(cid)))
    conn.commit()
    return cur.rowcount > 0


def undo_not_fit(conn: sqlite3.Connection, cid: int) -> bool:
    """Back to 'ready' if a contact was found, else 'new'."""
    row = conn.execute("SELECT * FROM ecom_candidates WHERE id=? AND status='not_fit'", (int(cid),)).fetchone()
    if row is None:
        return False
    back = "ready" if (row["email"] or usable_phone_of(row)) else "new"
    conn.execute("UPDATE ecom_candidates SET status=?, reason='', updated_at=? WHERE id=?", (back, iso(), int(cid)))
    conn.commit()
    return True


def usable_phone_of(row: Any) -> str:
    """The phone to message: a number you typed always counts; a Maps number only when Maps listed the same brand."""
    try:
        manual = row["phone_source"] == "manual"
    except (IndexError, KeyError):
        manual = False
    if manual:
        phone = str(row["phone"] or "")
        return phone if phone and phone_info(phone, _region(row["country"]))[0] else ""
    return jobleads.usable_phone(row, row["brand"], _region(row["country"]))


def import_ready(conn: sqlite3.Connection, ids: list[int] | None = None) -> dict[str, Any]:
    """Every 'ready' brand (or the given ones) becomes a lead, unless it is already a lead."""
    from reachout import importers

    sql = "SELECT * FROM ecom_candidates WHERE status = 'ready'"
    args: list[Any] = []
    if ids is not None:
        sql += f" AND id IN ({','.join('?' for _ in ids)})"
        args = [int(i) for i in ids]
    batch = f"amazon-{now_ist().date().isoformat()}"
    stats = {"imported": 0, "already": 0}
    for c in conn.execute(sql + " ORDER BY score DESC, id", args).fetchall():
        region = _region(c["country"])
        phone = usable_phone_of(c)
        e164 = phone_info(phone, region)[0] if phone else ""
        host = host_of(c["website"])
        dup = conn.execute("SELECT id FROM leads WHERE (host != '' AND host = ?) OR (email != '' AND lower(email) = ?) "
                           "OR (? != '' AND phone_e164 = ?) ORDER BY id LIMIT 1",
                           (host, c["email"].lower(), e164, e164)).fetchone()
        if dup:
            conn.execute("UPDATE ecom_candidates SET status='imported', lead_id=?, reason='already a lead', "
                         "updated_at=? WHERE id=?", (dup["id"], iso(), c["id"]))
            stats["already"] += 1
            continue
        lead = importers._base_lead(c["brand"], source="amazon", website=c["website"], phone=phone, email=c["email"],
                                    category="Amazon seller", maps_url=c["maps_url"], country=c["country"] or "IN",
                                    region=region)
        if store.is_dnc(conn, lead):  # asked not to be contacted (phone / email / website): never becomes a lead
            conn.execute("UPDATE ecom_candidates SET status='skipped', reason='on the Do-Not-Contact list', "
                         "updated_at=? WHERE id=?", (iso(), c["id"]))
            stats["dnc"] = stats.get("dnc", 0) + 1
            continue
        try:
            findings = json.loads(c["findings"] or "[]")
        except ValueError:
            findings = []
        lead.update(stage="ready", pitch="amazon_audit", import_batch=batch, extra={
            "findings": findings, "sample_asin": c["sample_asin"], "sample_title": c["sample_title"],
            "product_url": c["product_url"], "score": c["score"], "fit_band": c["fit_band"],
            "marketplace": c["marketplace"], "source_key": "amazon", "monthly_revenue": c["monthly_revenue"],
            "contact_name": c["contact_name"], "found_via": c["found_via"], "note": c["note"]})
        lead_id = importers._insert(conn, lead)
        conn.execute("UPDATE ecom_candidates SET status='imported', lead_id=?, updated_at=? WHERE id=?",
                     (lead_id, iso(), c["id"]))
        stats["imported"] += 1
    conn.commit()
    text = (f"{stats['imported']} added as leads" + (f", {stats['already']} were already leads" if stats["already"] else "")
            + (f", {stats['dnc']} on the Do-Not-Contact list" if stats.get("dnc") else "") + ".")
    return {**stats, "batch": batch, "text": text}


# ====================================================================================================================
# typing contacts by hand, adding brands by hand, filled sheets, the detail view
# ====================================================================================================================
_ASIN = re.compile(r"(?:/dp/|/gp/product/|/product/)([A-Z0-9]{10})(?:[/?#]|$)", re.I)
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _txt(value: Any, limit: int) -> str:
    return _CTRL.sub("", " ".join(str(value if value is not None else "").split()))[:limit]


def _clean_contact(conn: sqlite3.Connection, fields: dict[str, Any], region: str,
                   mx: Callable[[str], bool] | None) -> dict[str, Any]:
    """Column updates for the contact fields that were given ("" = clear). Raises ValueError with a plain message."""
    from mapsscraper.enrich.crawl import WebClass, classify_website

    given = {k: fields[k] for k in CONTACT_KEYS if fields.get(k) is not None}
    if not given:
        raise ValueError("Type at least one thing to save: an email, a phone number, a website or a contact person.")
    up: dict[str, Any] = {}
    probe: dict[str, Any] = {}
    if "email" in given:
        text = _txt(given["email"], 200)
        if not text:
            up.update(email="", email_source="")
        else:
            addr = clean_email(text)
            if not addr:
                raise ValueError("That email address does not look right. Check it and try again.")
            domain = addr.rpartition("@")[2]
            if not (mx or jobleads._default_mx)(domain):
                raise ValueError(f"The domain {domain} cannot receive mail, so a message to it would bounce. "
                                 "Check the spelling.")
            up.update(email=addr, email_source="manual")
            probe["email"] = addr
    if "phone" in given:
        text = _txt(given["phone"], 40)
        if not text:
            up.update(phone="", phone_source="")
        else:
            e164 = phone_info(text, region)[0]
            if not e164:
                raise ValueError("That phone number does not look right. Add the country code if it is outside India.")
            up.update(phone=e164, phone_source="manual")
            probe["phone_e164"] = e164
    if "website" in given:
        text = _txt(given["website"], 300)
        if not text:
            up.update(website="", website_source="")
        else:
            site = jobleads.clean_site(text)
            if not host_of(site) or classify_website(site).web_class is not WebClass.SITE:
                raise ValueError("That does not look like the brand's own website. Type an address like www.brand.in "
                                 "(put social pages in the note).")
            up.update(website=site, website_source="manual")
            probe["host"] = host_of(site)
    if "contact_name" in given:
        up["contact_name"] = _txt(given["contact_name"], 80)
    if "found_via" in given:
        text = _txt(given["found_via"], 30)
        match = next((v for v in FOUND_VIA if v.casefold() == text.casefold()), "")
        if text and not match:
            raise ValueError("Found via must be one of: " + ", ".join(FOUND_VIA) + ".")
        up["found_via"] = match
    if "note" in given:
        up["note"] = _txt(given["note"], 500)
    if probe and store.is_dnc(conn, probe):
        raise ValueError("That contact is on your Do-Not-Contact list, so it was not saved.")
    return up


def _has_contact(row: Any) -> bool:
    return bool(row["email"] or usable_phone_of(row))


def _update_lead(conn: sqlite3.Connection, lead_id: int, up: dict[str, Any], region: str) -> bool | None:
    """Copy new contact details to the lead. None = the lead was already messaged (left alone); False = no such lead."""
    from reachout import importers

    lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
    if lead is None:
        return False
    if conn.execute("SELECT 1 FROM messages WHERE lead_id = ? AND status IN ('sending','sent','check_manually')",
                    (lead_id,)).fetchone():
        return None
    changes: dict[str, Any] = {}
    if "email" in up:
        changes["email"] = up["email"]
    if "phone" in up:
        e164, ptype = phone_info(up["phone"], region) if up["phone"] else ("", "")
        changes.update(phone_raw=up["phone"], phone_e164=e164, phone_type=ptype, wa_status="")
    if "website" in up:
        changes.update(website=up["website"], host=host_of(up["website"]))
    try:
        extra = json.loads(lead["extra"] or "{}")
    except (TypeError, ValueError):
        extra = {}
    extra = extra if isinstance(extra, dict) else {}
    for k in ("contact_name", "found_via", "note"):
        if k in up:
            extra[k] = up[k]
    changes["extra"] = json.dumps(extra, ensure_ascii=False)
    importers._update(conn, lead_id, changes)
    return True


def set_contact(conn: sqlite3.Connection, cid: int, fields: dict[str, Any], *,
                mx: Callable[[str], bool] | None = None) -> dict[str, Any]:
    """Save contact details typed by the user. Email / phone saved -> the brand is 'ready'. LookupError if no such brand,
    ValueError (plain words) if a value is refused."""
    ensure_schema(conn)
    row = conn.execute("SELECT * FROM ecom_candidates WHERE id = ?", (int(cid),)).fetchone()
    if row is None:
        raise LookupError("No such brand.")
    up = _clean_contact(conn, fields, _region(row["country"]), mx)
    for k, v in up.items():
        conn.execute(f"UPDATE ecom_candidates SET {k} = ? WHERE id = ?", (v, row["id"]))
    conn.commit()
    after = conn.execute("SELECT * FROM ecom_candidates WHERE id = ?", (row["id"],)).fetchone()
    status = after["status"]
    saved_contact = bool(up.get("email") or up.get("phone"))
    if status not in ("imported", "not_fit"):
        if saved_contact:
            status = "ready"
        elif status == "ready" and not _has_contact(after):  # the contact was cleared
            status = "new"
        elif up.get("website") and status in ("website_needed", "no_contact"):
            status = "new"  # a website to check: Find contacts can run on it
    reason = "" if status != after["status"] else after["reason"]
    if status != after["status"]:
        _set(conn, row["id"], status=status, reason=reason)
    names = {"email": "email", "phone": "phone", "website": "website", "contact_name": "contact person",
             "found_via": "found via", "note": "note"}
    saved = [names[k] for k in CONTACT_KEYS if k in up and (up[k] or k in ("email", "phone", "website"))]
    cleared = [names[k] for k in ("email", "phone", "website") if k in up and not up[k]]
    via = f" (found on {up['found_via']})" if up.get("found_via") else ""
    line = "You saved " + (", ".join(n for n in saved if n not in cleared) or "nothing new") + via
    if cleared:
        line += "; cleared " + ", ".join(cleared)
    _add_log(conn, row["id"], [line])
    lead_updated = False
    message = "Saved."
    if saved_contact or cleared or "website" in up:
        message = "Saved. This brand is now ready to import." if status == "ready" else "Saved."
    if row["status"] == "imported" and row["lead_id"]:
        res = _update_lead(conn, int(row["lead_id"]), up, _region(row["country"]))
        if res is None:
            message = "Saved on the brand, but this lead was already contacted, so the lead itself was not changed."
        elif res:
            lead_updated = True
            message = "Saved. The lead was updated too."
    conn.commit()
    return {"ok": True, "status": status, "message": message, "lead_updated": lead_updated}


def _asin_of(asin: str, url: str) -> str:
    asin = _txt(asin, 20).upper()
    if asin:
        if not re.fullmatch(r"[A-Z0-9]{10}", asin):
            raise ValueError("The ASIN should be 10 letters and numbers, like B0ABCDEFGH.")
        return asin
    m = _ASIN.search(url or "")
    return m.group(1).upper() if m else ""


def _amazon_url(url: str, asin: str, region: str) -> str:
    text = _txt(url, 400)
    if text:
        if "://" not in text:
            text = "https://" + text
        parts = urllib.parse.urlsplit(text)
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("http", "https") or not ("amazon." in host or host.startswith("amzn.")):
            raise ValueError("The Amazon link should start with https:// and be an Amazon address.")
        return text
    if asin:
        return f"https://www.amazon.{'in' if region == 'IN' else 'com'}/dp/{asin}"
    return ""


def add_manual_brand(conn: sqlite3.Connection, fields: dict[str, Any], *,
                     mx: Callable[[str], bool] | None = None) -> dict[str, Any]:
    """A brand that is not in the Helium 10 file, scored from facts typed by the user with the same rules.
    ValueError (plain words) when refused."""
    ensure_schema(conn)
    brand = _txt(fields.get("brand"), 120)
    if not brand:
        raise ValueError("Type the brand name.")
    key = brand_key(brand)
    if conn.execute("SELECT 1 FROM ecom_candidates WHERE brand_key = ?", (key,)).fetchone():
        raise ValueError(f"{brand} is already in the list. Use Edit contact on that brand to add contact details.")
    country = _txt(fields.get("country"), 20).upper() or "IN"
    if not re.fullmatch(r"[A-Z]{2}", country):
        raise ValueError("Country should be a two-letter code, like IN or US.")
    ful = _txt(fields.get("fulfillment"), 10).upper()
    if ful and ful not in ("FBA", "FBM"):
        raise ValueError("Delivery should be FBA or FBM.")
    url_in = _txt(fields.get("amazon_url"), 400)
    asin = _asin_of(fields.get("asin") or "", url_in)
    url = _amazon_url(url_in, asin, country)
    listing = amazon_score.listing_from_facts(
        asin=asin, title=_txt(fields.get("title"), 300), url=url, images=fields.get("images"),
        rating=fields.get("rating"), reviews=fields.get("reviews"), fulfillment=ful, trend=fields.get("trend"),
        revenue=fields.get("monthly_revenue"))
    for k, label in (("images", "photos"), ("rating", "rating"), ("reviews", "reviews"), ("trend", "sales trend"),
                     ("monthly_revenue", "monthly revenue")):
        if str(fields.get(k) if fields.get(k) is not None else "").strip() and amazon_score.parse_num(fields.get(k)) is None:
            raise ValueError(f"The {label} should be a number.")
    row = amazon_score.listing_row(listing)
    if not row["findings"]:
        raise ValueError("The free-audit message needs at least one problem to talk about, for example fewer than 6 "
                         "photos, a rating under 4, a short title, FBM or falling sales.")
    contact_fields = {k: fields.get(k) for k in CONTACT_KEYS if fields.get(k) not in (None, "")}
    up = _clean_contact(conn, contact_fields, _region(country), mx) if contact_fields else {}
    revenue = float(listing["revenue"] or 0)
    now = iso()
    status = "ready" if (up.get("email") or up.get("phone")) else "new"
    cur = conn.execute(
        "INSERT INTO ecom_candidates (marketplace, brand, brand_key, country, score, fit_band, findings, sample_asin, "
        "sample_title, product_url, monthly_revenue, asins, added_by, status, reason, created_at, updated_at) "
        "VALUES ('amazon',?,?,?,?,?,?,?,?,?,?,?,'manual',?,'',?,?)",
        (brand, key, country, row["score"], amazon_score.fit_band(revenue) if revenue else amazon_score.GOOD,
         json.dumps(row["findings"], ensure_ascii=False), asin, listing["title"], url, revenue,
         1 if (asin or listing["title"] or url) else 0, status, now, now))
    cid = int(cur.lastrowid)
    for k, v in up.items():
        conn.execute(f"UPDATE ecom_candidates SET {k} = ? WHERE id = ?", (v, cid))
    _store_products(conn, cid, [row])
    conn.commit()
    _add_log(conn, cid, ["Added by you (not from the Helium 10 file)"])
    return {"ok": True, "id": cid, "score": row["score"], "findings": row["findings"], "status": status,
            "message": f"{brand} was added" + (" and is ready to import." if status == "ready"
                                                else ". Type a contact, or press Find contacts.")}


_LISTING_KEYS = ("amazon_url", "asin", "title", "images", "rating", "reviews", "fulfillment", "trend", "monthly_revenue")


def import_sheet(conn: sqlite3.Connection, path: str | Path, *, mx: Callable[[str], bool] | None = None
                 ) -> dict[str, Any]:
    """A filled template: rows matched by brand name update contacts; unknown brands with listing facts are added.
    Returns {updated, added, refused: [{row, brand, reason}], text}. ValueError when the file cannot be used."""
    from reachout import ecom_export

    ensure_schema(conn)
    rows = ecom_export.read_sheet(Path(path))
    updated = added = 0
    refused: list[dict[str, Any]] = []
    for i, r in enumerate(rows, start=2):
        brand = _txt(r.get("brand"), 120)

        def refuse(reason: str) -> None:
            refused.append({"row": i, "brand": brand, "reason": reason})

        if not brand:
            refuse("No brand name in this row.")
            continue
        contact = {k: r[k] for k in CONTACT_KEYS if str(r.get(k) or "").strip()}
        facts = {k: r[k] for k in _LISTING_KEYS if str(r.get(k) or "").strip()}
        cand = conn.execute("SELECT id FROM ecom_candidates WHERE brand_key = ?", (brand_key(brand),)).fetchone()
        try:
            if cand is not None:
                if not contact:
                    refuse("Nothing to save: no email, phone, website or other contact detail in this row.")
                    continue
                set_contact(conn, int(cand["id"]), contact, mx=mx)
                updated += 1
            elif facts:
                add_manual_brand(conn, {"brand": brand, "country": r.get("country"), **facts, **contact}, mx=mx)
                added += 1
            else:
                refuse("This brand is not in the list, and the row has no listing facts (photos, rating, title...) "
                       "to add it with.")
        except (ValueError, LookupError) as exc:
            refuse(str(exc))
    parts = [f"{updated} updated", f"{added} added", f"{len(refused)} refused"]
    return {"updated": updated, "added": added, "refused": refused, "text": ", ".join(parts) + "."}


# ---------------------------------------------------------------------------------------------------------------- detail
_SOURCE_WORDS = {"guess": "Guessed from the brand name", "maps": "Found on Google Maps",
                 "site": "Found on the brand's website", "manual": "Typed by you", "user": "Typed by you"}


def _source_text(source: str, found_via: str) -> str:
    text = _SOURCE_WORDS.get(source or "", "")
    if text == "Typed by you" and found_via:
        text += f" (found on {found_via})"
    return text


def reason_lines(findings: list[dict[str, Any]]) -> list[str]:
    """The problems in plain words, the same phrases the message uses."""
    from reachout import writer

    out = []
    for f in findings:
        words = writer.finding_words([f], 1)
        if words:
            out.append(words[0][0].upper() + words[0][1:] + (" on the main product" if f.get("code") == "few_images" else ""))
    return out


def brand_detail(conn: sqlite3.Connection, cid: int) -> dict[str, Any] | None:
    """Everything the detail panel shows; None when there is no such brand."""
    ensure_schema(conn)
    row = conn.execute("SELECT * FROM ecom_candidates WHERE id = ?", (int(cid),)).fetchone()
    if row is None:
        return None
    brand = dict(row)
    brand["findings"] = _json_list(brand["findings"])
    log = _json_list(brand.pop("check_log", "[]"))
    brand["check_log"] = log
    products = []
    for p in conn.execute("SELECT * FROM ecom_products WHERE candidate_id = ? ORDER BY score DESC, revenue DESC, id",
                          (row["id"],)):
        d = dict(p)
        d.pop("id", None)
        d.pop("candidate_id", None)
        d["findings"] = _json_list(d["findings"])
        products.append(d)
    via = row["found_via"] if row["added_by"] == "manual" or row["found_via"] else ""
    phone_ok = bool(usable_phone_of(row))
    phone_text = _source_text(row["phone_source"], via)
    if row["phone"] and not phone_ok:
        phone_text = (phone_text + " - not used: " if phone_text else "Not used: ") + "Google Maps listed a different name"
    contact = {
        "website": {"value": row["website"], "source": row["website_source"] if row["website"] else "",
                    "source_text": _source_text(row["website_source"], via) if row["website"] else ""},
        "email": {"value": row["email"], "source": row["email_source"] if row["email"] else "",
                  "source_text": _source_text(row["email_source"], via) if row["email"] else ""},
        "phone": {"value": row["phone"], "source": row["phone_source"] if row["phone"] else "",
                  "source_text": phone_text if row["phone"] else ""},
        "contact_name": row["contact_name"], "found_via": row["found_via"], "note": row["note"]}
    if row["email"]:
        method = "email"
        how = ("found on the brand's website contact page" if row["email_source"] in ("site", "")
               else (lambda t: t[:1].lower() + t[1:])(_source_text(row["email_source"], via)))
        method_text = "Email - " + how
        if row["phone"] and phone_ok:
            method_text += " (the phone is kept as a back-up)"
    elif phone_ok:
        method = "whatsapp"
        method_text = "WhatsApp - phone only (" + ("typed by you" if row["phone_source"] == "manual"
                                                   else "from Google Maps") + ")"
    else:
        method, method_text = "none", "No contact yet"
    reachout = {"method": method, "method_text": method_text, "reason_lines": reason_lines(brand["findings"]),
                "offer": "Free 1-page listing audit"}
    lead = None
    if row["lead_id"]:
        lrow = conn.execute("SELECT id, stage FROM leads WHERE id = ?", (row["lead_id"],)).fetchone()
        if lrow is not None:
            m = conn.execute("SELECT kind, channel, status, sent_at, approved_at, created_at FROM messages "
                             "WHERE lead_id = ? ORDER BY id DESC LIMIT 1", (lrow["id"],)).fetchone()
            lead = {"id": int(lrow["id"]), "stage": lrow["stage"],
                    "last_message": None if m is None else {
                        "kind": m["kind"], "channel": m["channel"], "status": m["status"],
                        "at": m["sent_at"] or m["approved_at"] or m["created_at"]}}
    return {"ok": True, "brand": brand, "products": products, "contact": contact, "reachout": reachout, "lead": lead,
            "log": log}
