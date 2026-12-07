"""Two more free job APIs (Jooble, Careerjet) next to Adzuna. Rows go to jobleads.add_candidates.

Keys are never written to logs, texts or exceptions. Every HTTP call is counted per IST day in job_api_calls.
"""
from __future__ import annotations

import base64
import json
import re
import sqlite3
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode

from reachout import store
from reachout.config import IST, now_ist

DEFAULTS: dict[str, Any] = {
    "countries": ["IN", "US"], "keywords": ["shopify", "ecommerce manager"], "days": 14, "pages": 2,
    "jooble_key": "", "jooble_daily_cap": 90, "careerjet_key": "", "careerjet_affid": "", "careerjet_daily_cap": 200,
}
JOOBLE_URL = "https://jooble.org/api/{key}"  # POST JSON {keywords, location, page, ResultOnPage}
CAREERJET_URL = "https://search.api.careerjet.net/v4/query"  # GET, HTTP Basic (key = user name, empty password)
_LOCATION = {"IN": "India", "US": "United States"}
_LOCALE = {"IN": "en_IN", "US": "en_US"}
PAGE_SIZE = 20
TIMEOUT = 30
# http(method, url, headers, body) -> (status, text)
Http = Callable[[str, str, dict[str, str], Any], tuple[int, str]]


class SourceRefused(Exception):
    """The key was refused or the call limit is used up: asking again would only fail."""


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS job_api_calls (day TEXT, source TEXT, calls INTEGER NOT NULL DEFAULT 0,"
                 " PRIMARY KEY (day, source))")
    conn.commit()


def _today() -> str:
    return now_ist().date().isoformat()


def calls_today(conn: sqlite3.Connection, source: str) -> int:
    ensure_schema(conn)
    row = conn.execute("SELECT calls FROM job_api_calls WHERE day = ? AND source = ?", (_today(), source)).fetchone()
    return int(row[0]) if row else 0


def _count(conn: sqlite3.Connection, source: str) -> None:
    conn.execute("INSERT INTO job_api_calls (day, source, calls) VALUES (?,?,1) "
                 "ON CONFLICT(day, source) DO UPDATE SET calls = calls + 1", (_today(), source))
    conn.commit()


def default_http(method: str, url: str, headers: dict[str, str], body: Any) -> tuple[int, str]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310 (https only)
            return int(resp.status), resp.read(2_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            return int(exc.code), exc.read(20_000).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            return int(exc.code), ""
    except Exception:  # noqa: BLE001 - network problem: the caller counts it as an error
        return 0, ""


def _cfg(settings: dict[str, Any]) -> dict[str, Any]:
    cfg = {**DEFAULTS, **(settings.get("jobs") or {})}
    if not str(cfg.get("careerjet_key") or "").strip():
        cfg["careerjet_key"] = cfg.get("careerjet_affid") or ""  # older settings
    return cfg


UA = "Mozilla/5.0 (compatible; ReachoutBot/1.0)"
RETRY_WAIT = 3.0


def _wait(seconds: float, should_stop: Callable[[], bool] | None, sleep: Callable[[float], None]) -> bool:
    """Sleep in short steps; True if asked to stop meanwhile."""
    left = seconds
    while left > 0:
        if should_stop and should_stop():
            return True
        step = min(1.0, left)
        sleep(step)
        left -= step
    return bool(should_stop and should_stop())


def _parse_date(text: Any) -> datetime | None:
    s = str(text or "").strip()
    if not s:
        return None
    s = s.replace("Z", "+00:00")
    for cand in (s, s[:19], s[:10]):
        try:
            d = datetime.fromisoformat(cand)
            return d if d.tzinfo else d.replace(tzinfo=IST)
        except ValueError:
            continue
    m = re.match(r"\w{3},\s+(\d{1,2}) (\w{3}) (\d{4})", s)  # "Fri, 21 Nov 2026"
    if m:
        try:
            return datetime.strptime(" ".join(m.groups()), "%d %b %Y").replace(tzinfo=IST)
        except ValueError:
            return None
    return None


def _too_old(posted: Any, days: int) -> bool:
    d = _parse_date(posted)
    return bool(d and d < now_ist() - timedelta(days=days))


def _add(conn: sqlite3.Connection, rows: list[dict[str, Any]], via: str) -> dict[str, Any]:
    from reachout import jobleads  # lazy: add_candidates is added by another change
    return jobleads.add_candidates(conn, rows, via)


def _run(conn: sqlite3.Connection, settings: dict[str, Any], *, source: str, label: str, key_name: str, cap_name: str,
         missing: str, build: Callable[..., tuple[str, str, dict[str, str], Any]],
         parse: Callable[[dict[str, Any], str], list[dict[str, Any]]], refused_msg: str,
         http: Http | None, should_stop: Callable[[], bool] | None, progress: Callable[[str], None] | None,
         sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    cfg = _cfg(settings)
    secret = str(cfg[key_name] or "").strip()
    if not secret:
        raise ValueError(missing)
    call = http or default_http
    ensure_schema(conn)
    cap = int(cfg[cap_name])
    out = {"found": 0, "new": 0, "recruiters": 0, "agencies": 0, "duplicates": 0, "calls": 0, "errors": 0,
           "off_topic": 0, "no_country": 0, "not_brand": 0}
    note = ""
    stopped = False
    for country in cfg["countries"]:
        code = str(country).upper()
        for keyword in cfg["keywords"]:
            for page in range(1, int(cfg["pages"]) + 1):
                if should_stop and should_stop():
                    stopped = True
                    break
                if calls_today(conn, source) >= cap:
                    note = f"{label} daily limit reached ({cap} calls today) - try again tomorrow"
                    stopped = True
                    break
                if progress:
                    progress(f"{label}: {code} {keyword} (page {page})")
                method, url, headers, body = build(cfg, code, keyword, page)
                _count(conn, source)
                out["calls"] += 1
                status, text = call(method, url, headers, body)
                if status == 0:  # transient hang: wait and retry once (counted against the cap)
                    if _wait(RETRY_WAIT, should_stop, sleep) or calls_today(conn, source) >= cap:
                        stopped = True
                        out["errors"] += 1
                        break
                    _count(conn, source)
                    out["calls"] += 1
                    status, text = call(method, url, headers, body)
                if status in (401, 403):
                    store.log(conn, "warn", f"{label} refused the key (HTTP {status})")
                    raise SourceRefused(refused_msg)
                if status == 429:
                    store.log(conn, "warn", f"{label} limit reached (HTTP 429)")
                    raise SourceRefused(f"{label} says the call limit is used up - try again later")
                if status != 200:
                    out["errors"] += 1
                    store.log(conn, "warn", f"{label} search failed ({code} {keyword}): HTTP {status or 'no answer'}")
                    break
                try:
                    data = json.loads(text)
                    if not isinstance(data, dict):
                        raise ValueError("not an object")
                except ValueError:
                    out["errors"] += 1
                    break
                if data.get("error") and not data.get("jobs"):
                    msg = str(data["error"]).lower()
                    if "limit" in msg or "quota" in msg:
                        raise SourceRefused(f"{label} says the call limit is used up - try again later")
                    out["errors"] += 1
                    break
                rows = [r for r in parse(data, code) if not _too_old(r["posted"], int(cfg["days"]))]
                if rows:
                    res = _add(conn, rows, source)
                    out["found"] += int(res.get("found", len(rows)))
                    for k in ("new", "recruiters", "agencies", "duplicates", "off_topic", "no_country", "not_brand"):
                        out[k] += int(res.get(k, 0))
                if len(data.get("jobs") or []) < PAGE_SIZE:
                    break
            if stopped:
                break
        if stopped:
            break
    from reachout.config import plural
    text = (f"{label}: {plural(out['found'], 'job')} read: {plural(out['new'], 'new company', 'new companies')}, "
            f"{plural(out['recruiters'], 'recruiter')} and {plural(out['agencies'], 'agency', 'agencies')} left out, "
            f"{out['duplicates']} already known"
            + (f", {plural(out['off_topic'], 'off-topic job')} set aside" if out["off_topic"] else "")
            + (f", {plural(out['errors'], 'search', 'searches')} failed" if out["errors"] else "")
            + (" (stopped early)" if stopped else "") + "." + (f" {note}." if note else ""))
    return {**out, "text": text}


# ---- Jooble ----------------------------------------------------------------------------------------------------
def _jooble_build(cfg: dict[str, Any], code: str, keyword: str, page: int) -> tuple[str, str, dict[str, str], Any]:
    body = json.dumps({"keywords": keyword, "location": _LOCATION.get(code, code), "page": str(page),
                       "ResultOnPage": PAGE_SIZE}).encode()
    return "POST", JOOBLE_URL.format(key=str(cfg["jooble_key"]).strip()), {"Content-Type": "application/json", "User-Agent": UA}, body


def _jooble_parse(data: dict[str, Any], code: str) -> list[dict[str, Any]]:
    rows = []
    for j in data.get("jobs") or []:
        company = " ".join(str(j.get("company") or "").split())
        if not company:
            continue
        rows.append({"company": company, "job_title": str(j.get("title") or ""), "location": str(j.get("location") or ""),
                     "country": code, "job_url": str(j.get("link") or ""), "posted": str(j.get("updated") or ""),
                     "source_id": str(j.get("id") or ""), "category": str(j.get("type") or "")})
    return rows


def search_jooble(conn: sqlite3.Connection, settings: dict[str, Any], *, http: Http | None = None,
                  should_stop: Callable[[], bool] | None = None, progress: Callable[[str], None] | None = None,
                  sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    return _run(conn, settings, source="jooble", label="Jooble", key_name="jooble_key", cap_name="jooble_daily_cap",
                missing="Add your Jooble key in Settings > Hiring brands", build=_jooble_build, parse=_jooble_parse,
                refused_msg="Jooble refused the key - check it in Settings", http=http, should_stop=should_stop,
                progress=progress, sleep=sleep)


# ---- Careerjet (v4: the partner key is the Basic-auth user name) -----------------------------------------------
def _cj_build(cfg: dict[str, Any], code: str, keyword: str, page: int) -> tuple[str, str, dict[str, str], Any]:
    q = urlencode({"keywords": keyword, "locale_code": _LOCALE.get(code, "en_" + code), "page": page,
                   "page_size": PAGE_SIZE, "sort": "date", "user_ip": "127.0.0.1",
                   "user_agent": UA})
    token = base64.b64encode((str(cfg["careerjet_key"]).strip() + ":").encode()).decode()
    return "GET", f"{CAREERJET_URL}?{q}", {"Authorization": "Basic " + token, "Accept": "application/json", "User-Agent": UA,
                                           "Referer": "https://yaedigital.com/"}, None


def _cj_parse(data: dict[str, Any], code: str) -> list[dict[str, Any]]:
    rows = []
    for j in data.get("jobs") or []:
        company = " ".join(str(j.get("company") or "").split())
        if not company:
            continue
        url = str(j.get("url") or "")
        rows.append({"company": company, "job_title": str(j.get("title") or ""),
                     "location": str(j.get("locations") or ""), "country": code, "job_url": url,
                     "posted": str(j.get("date") or ""), "source_id": url[-60:], "category": ""})
    return rows


def search_careerjet(conn: sqlite3.Connection, settings: dict[str, Any], *, http: Http | None = None,
                     should_stop: Callable[[], bool] | None = None, progress: Callable[[str], None] | None = None,
                     sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    return _run(conn, settings, source="careerjet", label="Careerjet", key_name="careerjet_key",
                cap_name="careerjet_daily_cap", missing="Add your Careerjet key in Settings > Hiring brands",
                build=_cj_build, parse=_cj_parse, refused_msg="Careerjet refused the key - check it in Settings",
                http=http, should_stop=should_stop, progress=progress, sleep=sleep)
