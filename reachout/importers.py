"""Imports: a MapsScraper export (exactly as MapsScraper saved it), a sitecheck run folder (assessments.jsonl) and
the old Excel workbook (sheet "Leads" only).

Leads are matched to existing ones by Google place id, then phone, then website host, then name, so importing twice
or importing a sitecheck scan of known leads updates them instead of creating duplicates (and never re-contacts
anyone). A MapsScraper row that shares a phone number or website with another place is kept as its own lead but
skipped ("same number as ..."), so one number gets one message and no row is lost.
"""

import csv
import functools
import io
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from reachout import dbdriver, store
from reachout.segment import AMAZON_CODE, segment_of
from reachout.config import IST, iso
from mapsscraper.enrich.extractors import normalize_phone
from reachout.contacts import (clean_email, country_code, country_from_phone, host_of, looks_like_url, phone_info,
                               unformula)

csv.field_size_limit(min(sys.maxsize, 2**31 - 1))  # scraper exports carry review cells of 100,000+ characters
_REPORTABLE = ("high", "medium")
SKIPPED_BY_YOU = "skipped by you"
_DUP_PREFIXES = ("same number as ", "shares website ")
# sitecheck could not check the listed website for these reasons: the lead gets the "no website" message instead
_NO_SITE_REASONS = frozenset(("none", "social", "google_link", "dead_gbp_site", "invalid"))


# ----------------------------------------------------------------------------------------------------------------
# what kind of website a lead has, which message fits it, and its stage
# ----------------------------------------------------------------------------------------------------------------
@functools.lru_cache(maxsize=4096)
def website_kind(url: str) -> str:
    """"site" (a real website sitecheck can check), "google_hosted" (Google Sites / Blogspot), or why there is no
    usable website: "none", "social" (only a Facebook / Instagram ... page), "google_link", "dead_gbp_site",
    "invalid"."""
    from mapsscraper.enrich.crawl import WebClass, classify_website
    from sitecheck.load import is_google_hosted

    if not (url or "").strip():
        return "none"
    wc = classify_website(url)
    if wc.web_class is WebClass.SITE and wc.site_key and wc.url:
        return "google_hosted" if is_google_hosted(wc.host or "") else "site"
    return str(wc.web_class.value) if wc.web_class is not WebClass.SITE else "invalid"


AMAZON_SOURCES = ("amazon", "flipkart", "meesho")  # marketplace sellers: pitch "amazon_audit"


def pitch_for(lead: dict[str, Any]) -> str:
    """"website" (message about a problem sitecheck found on the site), "no_website" (message offering a website:
    none listed, only a social page, or a site sitecheck could not use) or "" (neither fits: a Google-hosted site).
    A lead from the hiring-brands finder (source "jobs") always gets "hiring"."""
    if lead.get("source") == "jobs":
        return "hiring"
    if lead.get("source") in AMAZON_SOURCES:  # marketplace sellers: the listing mini-audit, never a website pitch
        return AMAZON_CODE
    kind = website_kind(lead.get("website") or "")
    if kind == "site":
        return "no_website" if lead.get("pitch") == "no_website" else "website"
    return "" if kind == "google_hosted" else "no_website"


def is_closed(lead: dict[str, Any]) -> bool:
    return "permanently closed" in (lead.get("listing_status") or "").lower()


def stage_for(lead: dict[str, Any]) -> tuple[str, str]:
    """Stage of a lead that has not been contacted yet."""
    if is_closed(lead):
        return "skipped", "permanently closed on Google Maps"
    if segment_of(lead.get("source")) == "ecom":
        # e-commerce brands: an email or a phone is enough; never scanned, never the website pitch
        return ("ready", "") if (lead.get("email") or lead.get("phone_e164")) else ("skipped", "no email or phone")
    if not (lead.get("phone_e164") or lead.get("email")):
        return "skipped", "no phone or email"
    pitch = pitch_for(lead)
    if pitch == "no_website":
        return "ready", ""
    if not pitch:
        return "skipped", "site hosted by Google (Sites / Blogspot)"
    findings = lead.get("findings")
    if findings is None:
        return "needs_scan", ""
    usable = [f for f in findings if f.get("severity") in _REPORTABLE and not f.get("needs_manual_check")]
    if not usable:
        manual = [f for f in findings if f.get("needs_manual_check")]
        return "skipped", ("only findings that need a manual check" if manual else "no real problems found")
    return "ready", ""


def _restageable(lead: dict[str, Any]) -> bool:
    """A lead whose stage the app may recompute: never contacted, not skipped by the user, not a shared-number twin."""
    if lead["stage"] not in ("needs_scan", "ready", "skipped"):
        return False
    reason = lead.get("skip_reason") or ""
    return reason != SKIPPED_BY_YOU and not reason.startswith(_DUP_PREFIXES)


# ----------------------------------------------------------------------------------------------------------------
# matching and writing
# ----------------------------------------------------------------------------------------------------------------
def _same_name(a: str, b: str) -> bool:
    return " ".join((a or "").casefold().split()) == " ".join((b or "").casefold().split())


def _match(conn: sqlite3.Connection, lead: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """(how it matched, the existing lead): "place", "phone", "host" or "name"; ("", None) when it is new."""
    one = lambda sql, *args: conn.execute(sql + " ORDER BY id LIMIT 1", args).fetchone()  # noqa: E731
    if lead.get("place_id"):
        row = one("SELECT * FROM leads WHERE place_id = ?", lead["place_id"])
        if row:
            return "place", store.lead_dict(row)
    if lead.get("phone_e164"):
        row = one("SELECT * FROM leads WHERE phone_e164 = ?", lead["phone_e164"])
        if row:
            return "phone", store.lead_dict(row)
    if lead.get("host") and website_kind(lead.get("website") or "") == "site":  # never "facebook.com" for everyone
        row = one("SELECT * FROM leads WHERE host = ?", lead["host"])
        if row:
            return "host", store.lead_dict(row)
    # by name only when the place id cannot tell (two branches often share a name)
    sql = "SELECT * FROM leads WHERE lower(name) = lower(?)" + (" AND place_id = ''" if lead.get("place_id") else "")
    row = one(sql, lead["name"])
    return ("name", store.lead_dict(row)) if row else ("", None)


def _find_existing(conn: sqlite3.Connection, lead: dict[str, Any]) -> dict[str, Any] | None:
    return _match(conn, lead)[1]


def _insert(conn: sqlite3.Connection, lead: dict[str, Any]) -> int:
    now = iso()
    data = dict(lead)
    data["findings"] = json.dumps(lead["findings"], ensure_ascii=False) if lead.get("findings") is not None else None
    if "extra" in data:
        data["extra"] = json.dumps(data["extra"], ensure_ascii=False, default=str) if data["extra"] else None
    data.setdefault("created_at", now)
    data["updated_at"] = now
    columns = ", ".join(data)
    marks = ", ".join("?" for _ in data)
    return int(conn.execute(f"INSERT INTO leads ({columns}) VALUES ({marks})", tuple(data.values())).lastrowid)


def _update(conn: sqlite3.Connection, lead_id: int, updates: dict[str, Any]) -> None:
    updates = dict(updates, updated_at=iso())
    sets = ", ".join(f"{k} = ?" for k in updates)
    conn.execute(f"UPDATE leads SET {sets} WHERE id = ?", (*updates.values(), lead_id))


_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _text_cell(value: Any) -> str:
    """Free text for a CSV cell that Excel may open: a leading = + - @ (or tab / CR) would run as a formula, so a
    single quote goes in front. Only for name / category / city; ``_plain_cell`` undoes it on the way back."""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_START) else text


def _plain_cell(value: str) -> str:
    text = str(value or "").strip()
    return text[1:] if text.startswith("'") and text[1:].startswith(_FORMULA_START) else text


def _base_lead(name: str, *, source: str, website: str, phone: str, email: str, category: str = "", city: str = "",
               maps_url: str = "", country: str = "", region: str = "IN") -> dict[str, Any]:
    e164, ptype = phone_info(phone, region)
    return {
        "source": source,
        "name": _plain_cell(name),
        "category": _plain_cell(category),
        "city": _plain_cell(city),
        "website": website.strip(),
        "host": host_of(website),
        "phone_raw": unformula(phone),
        "phone_e164": e164,
        "phone_type": ptype,
        "email": clean_email(email),
        "maps_url": maps_url.strip(),
        "country": country or country_from_phone(e164),
    }


# ----------------------------------------------------------------------------------------------------------------
# MapsScraper export (Places sheet / CSV, exactly as exported)
# ----------------------------------------------------------------------------------------------------------------
def _sheet_rows(sheet: Any) -> list[dict[str, Any]]:
    rows = sheet.iter_rows(values_only=True)
    header = [str(h).strip() if h is not None else "" for h in next(rows, ())]
    out = []
    for values in rows:
        if values is None or all(v is None or str(v).strip() == "" for v in values):
            continue
        out.append({header[i]: v for i, v in enumerate(values) if i < len(header) and header[i]})
    return out


_FULL_EXPORT_COLUMNS = frozenset(("title", "link", "complete_address"))  # the scraper's full export (no "name")


def _is_full_header(headers: list[str]) -> bool:
    return _FULL_EXPORT_COLUMNS <= {h.strip().lower() for h in headers if h}


def _is_export_header(headers: list[str]) -> bool:
    from sitecheck.load import column_id

    ids = {column_id(h) for h in headers if h}
    return _is_full_header(headers) or ("name" in ids and bool(ids & {"place_id", "maps_url", "cid", "phone", "website"}))


def _full_row_to_leads_row(row: dict[str, Any]) -> dict[str, Any]:
    """One row of the scraper's full export in the shape of its leads file (the heavy columns are left behind)."""
    get = lambda key: str(row.get(key) or "").strip()  # noqa: E731
    try:
        address = json.loads(get("complete_address") or "{}")
    except ValueError:
        address = {}
    if not isinstance(address, dict):
        address = {}
    place = lambda key: str(address.get(key) or "").strip()  # noqa: E731
    country = place("country")
    phone = get("phone")
    region = country_code(country) or "IN"
    info = normalize_phone(phone, region=region) if phone else None
    return {
        "name": get("title"), "category": get("category"), "address": get("address"), "city": place("city"),
        "postal_code": place("postal_code"), "state": place("state"), "country": country,
        "phone": info.e164 if info is not None else phone, "website": get("website"), "rating": get("review_rating"),
        "reviews_count": get("review_count"), "emails": get("emails"), "maps_url": get("link"),
        "place_id": get("place_id"), "cid": get("cid"), "business_status": get("status"),
        "latitude": get("latitude"), "longitude": get("longitude"),
    }


def read_mapsscraper(path: Path) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """(rows keyed by header, the About sheet as {item: value}) of a MapsScraper .xlsx or .csv export (or the
    scraper's full CSV export, converted to the leads-file shape)."""
    if path.suffix.lower() == ".csv":
        text = path.read_bytes().decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(text, newline=""))
        rows = [dict(r) for r in reader]
        if _is_full_header(list(reader.fieldnames or [])):
            rows = [_full_row_to_leads_row(r) for r in rows]
        return rows, {}
    import openpyxl

    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook["Places"] if "Places" in workbook.sheetnames else workbook.worksheets[0]
        rows = _sheet_rows(sheet)
        about: dict[str, str] = {}
        if "About" in workbook.sheetnames:
            for item in _sheet_rows(workbook["About"]):
                if item.get("Item"):
                    about[str(item["Item"])] = str(item.get("Value") or "")
        return rows, about
    finally:
        workbook.close()


def looks_like_export(path: Path) -> bool:
    """A MapsScraper export: a "Places" sheet, or a first sheet / CSV whose headers are MapsScraper's."""
    if path.suffix.lower() == ".csv":
        text = path.read_bytes().decode("utf-8-sig", errors="replace")
        first = next(csv.reader(io.StringIO(text, newline="")), None)
        return bool(first) and _is_export_header(first)
    import openpyxl

    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        if "Places" in workbook.sheetnames:
            return True
        if "Leads" in workbook.sheetnames:
            return False
        header = next(workbook.worksheets[0].iter_rows(values_only=True, max_row=1), ())
        return _is_export_header([str(h or "").strip() for h in header])
    finally:
        workbook.close()


def _first_email(lead: Any) -> str:
    email = clean_email(lead.email)
    if email:
        return email
    for part in str(lead.extra.get("emails") or "").replace(";", ",").split(","):
        email = clean_email(part)
        if email:
            return email
    return ""


def lead_from_export_row(row: dict[str, Any], batch: str) -> dict[str, Any] | None:
    """A lead dict (not yet staged) from one export row; None when the row has no name."""
    from sitecheck.load import lead_from_row

    lead = lead_from_row(row)
    if lead is None:
        return None
    country = country_code(lead.extra.get("country_code") or lead.extra.get("country"))
    data = _base_lead(lead.name, source="mapsscraper", website=lead.website, phone=lead.phone, email="",
                      category=lead.category, city=lead.city, maps_url=lead.maps_url, country=country,
                      region=country or "IN")
    data["email"] = _first_email(lead)
    extra = {k: v for k, v in lead.extra.items() if v is not None and str(v).strip() != ""}
    for key in ("state", "cid", "search_query"):
        if getattr(lead, key):
            extra[key] = getattr(lead, key)
    data.update(
        address=lead.address, pincode="".join(lead.postal_code.split()), rating=lead.rating,
        reviews=lead.reviews_count, place_id=lead.place_id, listing_status=str(extra.get("business_status") or ""),
        import_batch=batch, extra=extra,
    )
    return data


def import_mapsscraper(conn: sqlite3.Connection, path: Path, batch: str | None = None) -> dict[str, Any]:
    rows, about = read_mapsscraper(path)
    if not rows:
        raise ValueError(f"{path.name}: this file has no places (the scraper job found nothing)"
                         if path.suffix.lower() == ".csv" else f"{path.name}: no places in this file")
    batch_name = (batch or "").strip() or path.stem
    result = import_rows(conn, rows, about, path.name, batch_name)
    try:
        with conn:
            try:
                resolved = str(path.resolve())
            except OSError:
                resolved = str(path)
            store.record_imported_file(conn, path.name, resolved, batch_name)
    except dbdriver.Error:
        pass  # the mark is a convenience; the import itself succeeded
    return result


def import_rows(conn: sqlite3.Connection, rows: list[dict[str, Any]], about: dict[str, str], file_name: str,
                batch: str) -> dict[str, Any]:
    stats: Counter[str] = Counter(rows=0, new=0, updated=0, unchanged=0)
    with conn:
        for row in rows:
            stats["rows"] += 1
            lead = lead_from_export_row(row, batch)
            if lead is None:
                stats["no name (left out)"] += 1
                continue
            kind, existing = _match(conn, lead)
            # same phone / website and same name is the same place unless both rows carry (different) place ids
            same_place = existing is not None and (
                kind in ("place", "name") or (_same_name(existing["name"], lead["name"])
                                              and not (existing["place_id"] and lead["place_id"])))
            if same_place:
                assert existing is not None
                stats[_refresh_from_export(conn, existing, lead)] += 1
                continue
            twin = existing is not None and kind in ("phone", "host") and not (
                existing["stage"] == "skipped" and _restageable(existing))  # a closed / unusable twin does not count
            if twin:
                assert existing is not None
                lead["dup_of"] = existing["dup_of"] or existing["id"]
                lead["stage"] = "skipped"
                lead["skip_reason"] = (f"same number as {existing['name']}" if kind == "phone"
                                       else f"shares website {lead['host']} with {existing['name']}")
            else:
                lead["stage"], lead["skip_reason"] = stage_for(lead)
            _insert(conn, lead)
            stats["new"] += 1
        store.log(conn, "info", f"imported MapsScraper export {file_name} ({about.get('Search', '')} "
                                f"{about.get('Categories', '')}): {dict(stats)}")
    return {"kind": "MapsScraper export", "batch": batch, **stats, "summary": _summary(conn, batch, stats)}


def _refresh_from_export(conn: sqlite3.Connection, existing: dict[str, Any], lead: dict[str, Any]) -> str:
    """Fill a known lead with the export's details; recompute its stage when the app may. Returns the stats key."""
    updates: dict[str, Any] = {}
    for col in ("address", "pincode", "rating", "reviews", "place_id", "listing_status", "maps_url", "category",
                "city", "import_batch", "country"):
        if lead.get(col) not in (None, "") and lead[col] != existing.get(col):
            updates[col] = lead[col]
    for col in ("website", "email"):
        if not existing.get(col) and lead.get(col):
            updates[col] = lead[col]
            if col == "website":
                updates["host"] = lead["host"]
    if not existing.get("phone_e164") and lead.get("phone_e164"):
        updates.update(phone_raw=lead["phone_raw"], phone_e164=lead["phone_e164"], phone_type=lead["phone_type"])
    extra = {**(existing.get("extra") or {}), **(lead.get("extra") or {})}
    if extra != (existing.get("extra") or {}):
        updates["extra"] = json.dumps(extra, ensure_ascii=False, default=str)
    merged = {**existing, **updates, "extra": extra}
    if _restageable(existing):
        stage, reason = stage_for(merged)
        if (stage, reason) != (existing["stage"], existing.get("skip_reason") or ""):
            updates.update(stage=stage, skip_reason=reason)
    if not updates:
        return "unchanged"
    _update(conn, existing["id"], updates)
    return "updated"


def _summary(conn: sqlite3.Connection, batch: str, stats: Counter[str]) -> str:
    """One line for the user: rows read, new / updated, and where the rows of this file ended up."""
    stages = Counter()
    reasons: Counter[str] = Counter()
    for r in conn.execute("SELECT stage, skip_reason FROM leads WHERE import_batch = ?", (batch,)):
        stages[r["stage"]] += 1
        if r["stage"] == "skipped":
            reason = r["skip_reason"] or "?"
            reasons["same number / website as another branch" if reason.startswith(_DUP_PREFIXES) else reason] += 1
    parts = [f"{stats['rows']} rows: {stats['new']} new, {stats['updated']} updated, {stats['unchanged']} unchanged"]
    if stats["no name (left out)"]:
        parts[0] += f", {stats['no name (left out)']} without a name left out"
    parts.append(" · ".join(f"{s.replace('_', ' ')} {n}" for s, n in stages.most_common()))
    if reasons:
        parts.append("skipped because: " + ", ".join(f"{r} {n}" for r, n in reasons.most_common()))
    return ". ".join(parts)


# ----------------------------------------------------------------------------------------------------------------
# sitecheck run folder
# ----------------------------------------------------------------------------------------------------------------
def import_sitecheck(conn: sqlite3.Connection, folder: Path) -> dict[str, int]:
    from sitecheck.export import read_assessments_jsonl, read_skipped_jsonl
    from sitecheck.report import prompt_evidence, report_slug

    stats = {"new": 0, "updated": 0, "unchanged": 0, "skipped_rows": 0}
    path = folder / "assessments.jsonl"
    if not path.exists():
        raise ValueError(f"no assessments.jsonl in {folder}")
    scan_dir = str(folder.resolve())
    with conn:
        for a in read_assessments_jsonl(path):
            first = a.site.leads[0] if a.site.leads else None
            if first is None or not first.name.strip():
                continue
            lead = _base_lead(first.name, source="sitecheck", website=a.site.url, phone=first.phone, email=first.email,
                              category=first.category, city=first.city, maps_url=first.maps_url)
            lead["host"] = host_of(a.site.url) or a.site.host
            lead["place_id"] = first.place_id
            lead["site_key"] = a.site.site_key
            lead["scan_dir"] = scan_dir
            lead["priority"] = a.priority
            lead["findings"] = [
                {
                    "code": f.code.value,
                    "severity": f.severity.value,
                    "title": f.title,
                    "evidence": prompt_evidence(f),
                    "owner_message": f.owner_message,
                    "fix_hint": f.fix_hint,
                    "needs_manual_check": f.needs_manual_check,
                }
                for f in a.reportable
            ]
            report = folder / "reports" / f"{report_slug(a)}.html"
            lead["report_path"] = str(report.resolve()) if report.exists() else ""
            _upsert(conn, lead, stats)
        skipped_path = folder / "skipped.jsonl"
        if skipped_path.exists():
            for s in read_skipped_jsonl(skipped_path):
                if not s.lead.name.strip():
                    continue
                lead = _base_lead(s.lead.name, source="sitecheck", website=s.lead.website, phone=s.lead.phone,
                                  email=s.lead.email, category=s.lead.category, city=s.lead.city,
                                  maps_url=s.lead.maps_url)
                lead["place_id"] = s.lead.place_id
                lead["legacy_findings"] = f"sitecheck skipped it: {s.reason} {s.detail}".strip()
                if s.reason in _NO_SITE_REASONS:  # no usable website: the "no website" message fits instead
                    lead["pitch"] = "no_website"
                    _upsert(conn, lead, stats, no_site=True)
                else:
                    _upsert(conn, lead, stats,
                            skip_reason=_SITECHECK_SKIPS.get(s.reason, f"sitecheck skipped it ({s.reason})"))
                stats["skipped_rows"] += 1
        store.log(conn, "info", f"imported sitecheck run {folder}: {stats}")
    return stats


_SITECHECK_SKIPS = {
    "google_hosted": "site hosted by Google (Sites / Blogspot)",
    "filtered": "left out by the sitecheck filters",
}


def _upsert(conn: sqlite3.Connection, lead: dict[str, Any], stats: dict[str, int], *, skip_reason: str = "",
            no_site: bool = False) -> None:
    existing = _find_existing(conn, lead)
    if existing is None:
        lead["stage"], lead["skip_reason"] = ("skipped", skip_reason) if skip_reason else stage_for(lead)
        _insert(conn, lead)
        stats["new"] += 1
        return
    if lead.get("findings") is None:
        if existing["stage"] == "needs_scan" and (skip_reason or no_site):  # sitecheck looked and could not check it
            updates: dict[str, Any] = {"legacy_findings": lead.get("legacy_findings", "")}
            if no_site:
                updates["pitch"] = "no_website"
                updates["stage"], updates["skip_reason"] = stage_for({**existing, "pitch": "no_website"})
            else:
                updates["stage"], updates["skip_reason"] = "skipped", skip_reason
            _update(conn, existing["id"], updates)
            stats["updated"] += 1
        else:
            stats["unchanged"] += 1
        return
    # a new scan for a known lead: refresh its findings; only re-stage leads that were never contacted
    updates = {
        "findings": json.dumps(lead["findings"], ensure_ascii=False),
        "site_key": lead.get("site_key", ""),
        "report_path": lead.get("report_path", "") or existing.get("report_path", ""),
        "scan_dir": lead.get("scan_dir", "") or existing.get("scan_dir", ""),
        "priority": lead.get("priority", 0),
        "website": existing["website"] or lead["website"],
        "host": existing["host"] or lead["host"],
        "category": existing["category"] or lead["category"],
        "city": existing["city"] or lead["city"],
        "email": existing["email"] or lead["email"],
        "maps_url": existing["maps_url"] or lead["maps_url"],
    }
    if not existing["phone_e164"] and lead.get("phone_e164"):
        updates.update(phone_raw=lead["phone_raw"], phone_e164=lead["phone_e164"], phone_type=lead["phone_type"])
    merged = {**existing, **updates, "findings": lead["findings"]}
    if _restageable(existing):
        updates["stage"], updates["skip_reason"] = stage_for(merged)
    _update(conn, existing["id"], updates)
    stats["updated"] += 1


# ----------------------------------------------------------------------------------------------------------------
# the old workbook
# ----------------------------------------------------------------------------------------------------------------
_LEGACY_COLUMNS = {
    "name": "business name",
    "category": "category",
    "website": "website",
    "phone": "whatsapp phone",
    "email": "email",
    "wa_check": "wa check",
    "findings": "scan findings",
    "message": "custom message",
    "wa_sent": "wa status",
    "email_sent": "email status",
    "sent_at": "sent timestamp",
}


def import_legacy_xlsm(conn: sqlite3.Connection, path: Path) -> dict[str, int]:
    """Only the "Leads" sheet is opened (the Config sheet holds an API key and is never read)."""
    import openpyxl

    workbook = openpyxl.load_workbook(path, read_only=True, data_only=False)
    try:
        if "Leads" not in workbook.sheetnames:
            raise ValueError("this workbook is neither a MapsScraper export (no sheet named 'Places') nor the old "
                             "Excel tool (no sheet named 'Leads')")
        rows = workbook["Leads"].iter_rows(values_only=True)
        header = [str(h or "").strip().lower() for h in next(rows, ())]
        index = {key: header.index(label) for key, label in _LEGACY_COLUMNS.items() if label in header}
        if "name" not in index or "phone" not in index:
            raise ValueError("this workbook is not the old Excel tool (it needs 'Business Name' and 'WhatsApp Phone' "
                             "columns). If it is sitecheck's leads.xlsx, import its whole folder instead; for leads, "
                             "import the MapsScraper export file itself")
        file_time = datetime.fromtimestamp(path.stat().st_mtime, IST)
        stats = {"new": 0, "already_there": 0, "contacted": 0}
        with conn:
            for row in rows:
                cell = lambda key: unformula(row[index[key]]) if key in index and index[key] < len(row) else ""  # noqa: E731
                name = cell("name")
                if not name:
                    continue
                category, website = cell("category"), cell("website")
                if looks_like_url(category):
                    website = website or category
                    category = ""
                lead = _base_lead(name, source="legacy_xlsm", website=website, phone=cell("phone"), email=cell("email"),
                                  category=category)
                if _find_existing(conn, lead) is not None:
                    stats["already_there"] += 1
                    continue
                wa_check = cell("wa_check").upper()
                lead["wa_status"] = {"ON WA": "on_wa", "NOT ON WA": "not_on_wa"}.get(wa_check, "")
                lead["legacy_findings"] = cell("findings")
                lead["findings"] = None
                sent_channel = "whatsapp" if cell("wa_sent").upper() == "SENT" else (
                    "email" if cell("email_sent").upper() == "SENT" else "")
                if sent_channel:
                    lead["stage"], lead["skip_reason"] = "contacted", ""
                else:
                    lead["stage"], lead["skip_reason"] = stage_for(lead)
                lead_id = _insert(conn, lead)
                stats["new"] += 1
                if sent_channel:
                    stats["contacted"] += 1
                    sent_at = _legacy_time(row[index["sent_at"]] if "sent_at" in index else None) or iso(file_time)
                    conn.execute(
                        "INSERT INTO messages (lead_id, kind, channel, body, core, source, status, detail, provider_ref, "
                        "created_at, sent_at) VALUES (?, 'first', ?, ?, '', 'legacy', 'sent', ?, 'legacy', ?, ?)",
                        (lead_id, sent_channel, cell("message"), "sent by the old Excel tool (not verified)",
                         sent_at, sent_at),
                    )
            store.log(conn, "info", f"imported old workbook {path.name}: {stats}")
        return stats
    finally:
        workbook.close()


def _legacy_time(value: object) -> str | None:
    if isinstance(value, datetime):
        return iso(value.replace(tzinfo=IST) if value.tzinfo is None else value)
    text = str(value or "").strip()
    try:
        return iso(datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=IST)) if text else None
    except ValueError:
        return None


# ----------------------------------------------------------------------------------------------------------------
# dispatch + export for sitecheck
# ----------------------------------------------------------------------------------------------------------------
def _scraper_batch(path: Path) -> str:
    """The scraper job's name for a `<job-uuid>[-leads].csv` in the scraper's folder; "" when unknown / scraper off."""
    from reachout import scraper_exports
    from reachout.config import Settings, data_dir

    if not scraper_exports.is_job_file(path):
        return ""
    cfg = Settings(data_dir() / "settings.json").load().get("scraper") or {}
    if not scraper_exports.in_folder(path, str(cfg.get("folder") or "")):
        return ""
    return scraper_exports.job_name_for(path, scraper_exports.fetch_jobs(str(cfg.get("url") or "")))


def import_path(conn: sqlite3.Connection, raw_path: str, batch: str | None = None) -> dict[str, Any]:
    path = Path(os.path.expandvars(raw_path.strip().strip('"')))  # %LOCALAPPDATA%\... works too
    if not path.exists():
        raise ValueError(f"not found: {path}")
    if path.is_dir():
        return {"kind": "sitecheck run", **import_sitecheck(conn, path)}
    if path.name == "assessments.jsonl":
        return {"kind": "sitecheck run", **import_sitecheck(conn, path.parent)}
    suffix = path.suffix.lower()
    if suffix in (".xlsm", ".xlsx", ".csv") and looks_like_export(path):
        return import_mapsscraper(conn, path, (batch or "").strip() or _scraper_batch(path) or None)
    if suffix in (".xlsm", ".xlsx"):
        return {"kind": "old workbook", **import_legacy_xlsm(conn, path)}
    raise ValueError("pick a MapsScraper export (.xlsx / .csv), a sitecheck run folder (with assessments.jsonl) or "
                     "the old .xlsm workbook")


def export_needs_scan(conn: sqlite3.Connection, out_path: Path) -> int:
    """Leads with a website but no findings -> a CSV that `run_sitecheck.bat scan --input` reads."""
    rows = conn.execute(
        "SELECT name, category, city, website, phone_raw, email, maps_url, place_id FROM leads "
        "WHERE stage = 'needs_scan' AND website != ''"
    ).fetchall()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(["name", "category", "city", "website", "phone", "primary_email", "maps_url", "place_id"])
        for r in rows:
            writer.writerow([_text_cell(r["name"]), _text_cell(r["category"]), _text_cell(r["city"]), r["website"],
                             r["phone_raw"], r["email"], r["maps_url"], r["place_id"]])
    return len(rows)
