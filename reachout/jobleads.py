"""Hiring brands: find firms that advertise e-commerce / Shopify jobs (Adzuna), find their own website and ONE safe
company e-mail address, and import them as e-mail-only leads.

Lowest bounce rate first: an address is kept only when it sits on the website's own domain, is not a placeholder
or a no-reply box, and its domain has a mail server (MX record). Nothing is ever sent from here.
"""

import html as html_lib
import json
import ipaddress
import re
import socket
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any
from urllib.robotparser import RobotFileParser

from reachout import dbdriver, store
from reachout.config import iso, now_ist, plural
from reachout.contacts import host_of, phone_info

STATUSES = ("new", "recruiter", "agency", "off_topic", "website_needed", "no_website", "site_down", "no_email", "ready", "imported",
            "skipped", "not_brand")
JOBS_DEFAULTS: dict[str, Any] = {
    "adzuna_app_id": "", "adzuna_app_key": "", "countries": ["IN", "US"],
    "keywords": ["shopify", "ecommerce manager", "e-commerce executive", "marketplace manager",
                 "amazon seller central", "d2c growth"],
    "days": 14, "pages": 2, "maps_fallback": True, "maps_daily_cap": 40, "maps_gap_seconds": 25, "mapsscraper_dir": "C:\\MapsScraper",
}
ADZUNA_URL = ("https://api.adzuna.com/v1/api/jobs/{country}/search/{page}?app_id={app_id}&app_key={app_key}"
              "&what={what}&max_days_old={days}&results_per_page=50&content-type=application/json")
BOT_UA = "Mozilla/5.0 (compatible; ReachoutBot/1.0)"
BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
MAX_BYTES = 1_500_000
TIMEOUT = 10
PAGE_BUDGET = 7  # home + up to 6 more pages on an ordinary site
SHOPIFY_BUDGET = 8  # Shopify shows contact details on its policy pages, so read more of them
HOST_DELAY = 1.0  # seconds between two requests to the same site (real network only)

class MapsUnavailable(Exception):
    """Maps cannot be used for a reason that is not about the company (Google check, busy, paused, no browser,
    not installed, timeout). ``process`` leaves the company 'new' and stops using Maps for the rest of the run."""


HttpGet = Callable[[str], tuple[int, str, str]]  # url -> (status, final url, body); (0, url, "") when it failed

_SCHEMA = """
CREATE TABLE IF NOT EXISTS job_candidates (
    id INTEGER PRIMARY KEY,
    company TEXT NOT NULL,
    company_key TEXT NOT NULL UNIQUE,
    country TEXT NOT NULL DEFAULT '',
    job_title TEXT NOT NULL DEFAULT '',
    job_url TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    posted TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    adzuna_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'new',
    reason TEXT NOT NULL DEFAULT '',
    website TEXT NOT NULL DEFAULT '',
    website_source TEXT NOT NULL DEFAULT '',
    maps_name TEXT NOT NULL DEFAULT '',
    maps_url TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    lead_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    maps_tried_at TEXT,
    found_via TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS job_candidates_status ON job_candidates(status);
CREATE TABLE IF NOT EXISTS job_sightings (
    candidate_id INTEGER NOT NULL,
    found_via TEXT NOT NULL,
    platform TEXT NOT NULL DEFAULT '',
    gmail TEXT NOT NULL DEFAULT '',
    country TEXT NOT NULL DEFAULT '',
    job_url TEXT NOT NULL DEFAULT '',
    seen_at TEXT NOT NULL,
    UNIQUE(candidate_id, found_via, platform)
);
CREATE INDEX IF NOT EXISTS job_sightings_candidate ON job_sightings(candidate_id);
CREATE TABLE IF NOT EXISTS job_blocklist (
    company_key TEXT PRIMARY KEY,
    company TEXT NOT NULL DEFAULT '',
    prev_status TEXT NOT NULL DEFAULT '',
    added_at TEXT NOT NULL
);
"""

SOURCE_KEYS = ("adzuna", "jooble", "careerjet", "linkedin", "indeed", "naukri", "alert_other")


def source_key(found_via: str, platform: str = "") -> str:
    """The one source name used everywhere: an alert mail counts under its platform, an API under its own name."""
    via = (found_via or "").strip().lower()
    if via == "alerts":
        plat = (platform or "").strip().lower()
        return plat if plat in ("linkedin", "indeed", "naukri") else "alert_other"
    return via


def source_group(key: str) -> str:
    return "api" if key in ("adzuna", "jooble", "careerjet") else "email"


def _platform_from_url(url: str) -> str:
    host = (urllib.parse.urlparse(url or "").hostname or "").lower()
    if host.endswith("linkedin.com"):
        return "linkedin"
    if "indeed." in host:
        return "indeed"
    if host.endswith("naukri.com"):
        return "naukri"
    return "other"


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(job_candidates)")}
    if "found_via" not in cols:  # an older database: add the column once, existing rows came from Adzuna
        try:
            conn.execute("ALTER TABLE job_candidates ADD COLUMN found_via TEXT NOT NULL DEFAULT ''")
            conn.execute("UPDATE job_candidates SET found_via = 'adzuna'")
        except dbdriver.OperationalError:  # another thread added it a moment ago
            pass
    for col in ("found_platform", "found_gmail"):
        if col not in cols:
            try:
                conn.execute(f"ALTER TABLE job_candidates ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            except dbdriver.OperationalError:  # another thread added it a moment ago
                pass
    for r in conn.execute("SELECT id, job_url FROM job_candidates WHERE found_via = 'alerts' AND found_platform = ''").fetchall():
        conn.execute("UPDATE job_candidates SET found_platform = ? WHERE id = ?", (_platform_from_url(r["job_url"]), r["id"]))
    if not conn.execute("SELECT 1 FROM job_sightings LIMIT 1").fetchone():  # first start: one sighting per candidate
        conn.execute("INSERT OR IGNORE INTO job_sightings (candidate_id, found_via, platform, gmail, country, job_url, seen_at) "
                     "SELECT id, found_via, found_platform, found_gmail, country, job_url, created_at FROM job_candidates")
    conn.commit()
    backfill_lead_sources(conn)


def backfill_lead_sources(conn: sqlite3.Connection) -> int:
    """Job leads imported before sources were recorded get found_via / found_platform / source_key in their extra."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'leads'").fetchone():
        return 0
    rows = conn.execute(
        "SELECT l.id AS lid, l.extra AS extra, c.found_via AS via, c.found_platform AS plat FROM leads l "
        "JOIN job_candidates c ON c.lead_id = l.id WHERE l.source = 'jobs' AND COALESCE(l.extra, '') NOT LIKE '%\"source_key\"%'"
    ).fetchall()
    done = 0
    for r in rows:
        try:
            extra = json.loads(r["extra"] or "{}")
        except (TypeError, ValueError):
            extra = {}
        if not isinstance(extra, dict):
            extra = {}
        extra.update(found_via=r["via"], found_platform=r["plat"], source_key=source_key(r["via"], r["plat"]))
        conn.execute("UPDATE leads SET extra = ? WHERE id = ?", (json.dumps(extra, ensure_ascii=False), r["lid"]))
        done += 1
    if done:
        conn.commit()
    return done


# ----------------------------------------------------------------------------------------------------------------
# names
# ----------------------------------------------------------------------------------------------------------------
_NOISE = frozenset("""pvt private ltd limited llp llc inc incorporated corp corporation co company india indian usa us
the and of technologies technology tech solutions services group global international enterprises industries
retail brands brand store stores online digital design designs labs studio official""".split())
_RECRUITER = re.compile(
    r"\b(staffing|recruit\w*|placements?|manpower|consultan(?:t|ts|cy|cies)|hr solutions?|human resources?|talent|"
    r"jobs?|careers?|hiring|executive search|head ?hunt\w*|employment|workforce|resourcing|search firm|"
    r"outsourc\w*)\b|\bhr\b", re.I)
_AGENCY = re.compile(
    r"\b(digital|infotech|infosystems|infoway|softwares?|softech|webtech|media|agency|marketing|creatives?|"
    r"consulting|consultancy|consultants|it services|interactive)\b", re.I)
_ANON = re.compile(r"^(confidential|company|anonymous|undisclosed|private|unknown|n/?a|none|a company|"
                   r"(a |an |the )?(leading|reputed|top|well[- ]known|fast[- ]growing)\b.*|.*\bconfidential\b.*)$",
                   re.I)


def _tokens(name: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", (name or "").lower())
    return [w for w in words if w not in _NOISE]


def _squash(name: str) -> str:
    return "".join(_tokens(name)) or re.sub(r"[^a-z0-9]", "", (name or "").lower())


def company_key(name: str, country: str) -> str:
    return f"{_squash(name)}|{(country or '').upper()}"


def is_recruiter(name: str, category_tag: str = "", category_label: str = "") -> bool:
    return bool(_RECRUITER.search(name or "")) or category_tag == "hr-jobs" or "recruit" in (category_label or "").lower()


def is_agency(name: str) -> bool:
    """An agency, IT or software firm (they sell the same services, so they are not the pitch's target)."""
    return bool(_AGENCY.search(name or ""))


_ECOM_TITLE = re.compile(
    r"shopify|e[- ]?commerce|\be[- ]?com\b|marketplace|flipkart|myntra|meesho|nykaa|\bd2c\b|\bdtc\b|direct[- ]to[- ]consumer|"
    r"online store|web ?store|catalogu?e|quick[- ]commerce|\bq[- ]commerce|blinkit|zepto|swiggy instamart|instamart|"
    r"performance marketing|digital marketing|growth marketing|woocommerce|magento|bigcommerce", re.I)
_LISTING = re.compile(r"\blisting", re.I)
_REAL_ESTATE = re.compile(r"real[- ]?estate|propert", re.I)
_AMAZON_WORD = re.compile(r"\bamazon\b", re.I)
_AMAZON_ROLE = re.compile(r"\b(ppc|ads?|advertising|sponsored|seller|account|marketplace|listing|catalogu?e|vendor|executive|"
                          r"specialist|category|brand|fba|ebc|store)\b|a\+", re.I)
_PPC = re.compile(r"\bppc\b", re.I)
_PPC_CONTEXT = re.compile(r"e[- ]?commerce|\be[- ]?com\b|marketplace|amazon|flipkart|shopify|d2c|online store", re.I)
_AMAZON_SELF = re.compile(r"^\s*amazon\b", re.I)


def is_amazon_itself(company: str) -> bool:
    """Amazon's own jobs ("Amazon", "Amazon.com", "Amazon Development Centre ...") are not a pitch target."""
    return bool(_AMAZON_SELF.match(company or ""))


def is_relevant_title(title: str, company: str = "") -> bool:
    """True when a job title is about e-commerce / marketplaces / D2C (the work the pitch replaces)."""
    if is_amazon_itself(company):
        return False
    t = title or ""
    if _ECOM_TITLE.search(t):
        return True
    if _AMAZON_WORD.search(t) and _AMAZON_ROLE.search(t):
        return True
    if _PPC.search(t) and _PPC_CONTEXT.search(t):
        return True
    return bool(_LISTING.search(t) and not _REAL_ESTATE.search(t))


def is_anonymous(name: str) -> bool:
    clean = " ".join((name or "").split())
    return len(clean) < 2 or bool(_ANON.match(clean))


def names_match(company: str, other: str) -> bool:
    """True when two business names clearly are the same brand (word sets contain each other, or equal squashed)."""
    a, b = set(_tokens(company)), set(_tokens(other))
    if not a or not b:
        return False
    if _squash(company) == _squash(other):
        return True
    return (a <= b or b <= a) and max(len(w) for w in (a & b) or {""}) >= 3


# ----------------------------------------------------------------------------------------------------------------
# network helpers
# ----------------------------------------------------------------------------------------------------------------
def _public_url(url: str) -> bool:
    """True only for http(s) URLs whose host resolves ONLY to public addresses (no loopback, private, link-local,
    reserved, multicast or unspecified address). Pages from job posts must never reach this PC or its network."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").strip().strip("[]")
        if parts.scheme not in ("http", "https") or not host:
            return False
        infos = socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM)
        if not infos:
            return False
        for info in infos:
            ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
            if getattr(ip, "ipv4_mapped", None):
                ip = ip.ipv4_mapped
            elif getattr(ip, "sixtofour", None):  # 2002:7f00:1:: carries 127.0.0.1
                ip = ip.sixtofour
            # not is_global also refuses 100.64.0.0/10 (carrier NAT) and the other special-purpose ranges
            if (ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_reserved or ip.is_multicast
                    or ip.is_unspecified or not ip.is_global):
                return False
        return True
    except Exception:  # noqa: BLE001 - cannot resolve / odd URL: treat as not fetchable
        return False


class _PublicRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only when the new address is also a public http(s) one."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        if not _public_url(urllib.parse.urljoin(req.full_url, newurl)):
            raise urllib.error.URLError("redirect to a non-public address refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def default_http_get(url: str, ua: str = BOT_UA) -> tuple[int, str, str]:
    """GET with redirects, 10 s timeout and a 1.5 MB cap; never raises. Only public http(s) hosts (checked again on
    every redirect); anything else is "no page"."""
    if not _public_url(url):
        return 0, url, ""
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "text/html,*/*;q=0.8",
                                               "Accept-Language": "en"})
    try:
        opener = urllib.request.build_opener(_PublicRedirects)
        with opener.open(req, timeout=TIMEOUT) as resp:  # noqa: S310 (http/https + public host only, see above)
            body = resp.read(MAX_BYTES)
            charset = resp.headers.get_content_charset() or "utf-8"
            return int(resp.status), str(resp.geturl()), body.decode(charset, "replace")
    except urllib.error.HTTPError as exc:
        return int(exc.code), url, ""
    except Exception:  # noqa: BLE001 - any network problem simply means "no page"
        return 0, url, ""


class AdzunaRefused(RuntimeError):
    """Adzuna refused the key or the call limit is used up: asking again for the next word would only fail again."""


def _default_adzuna(url: str) -> dict[str, Any]:
    status, _final, body = default_http_get(url, BROWSER_UA)
    if status in (401, 403):
        raise AdzunaRefused(f"Adzuna refused the app id / app key (HTTP {status}) - check them in Search settings")
    if status == 429:
        raise AdzunaRefused("Adzuna says the call limit is used up (HTTP 429) - try again later")
    if status != 200:
        raise RuntimeError(f"Adzuna answered {status or 'nothing'}")
    return json.loads(body)


def _default_mx(domain: str) -> bool:
    """True when the domain has a real mail server (an MX record; a 'null MX' does not count)."""
    try:
        import dns.resolver

        answers = dns.resolver.resolve(domain, "MX", lifetime=5)
        return any(str(r.exchange).strip(".") for r in answers)
    except Exception:  # noqa: BLE001 - no answer, timeout, no DNS: not safe
        return False


class _Fetcher:
    """GETs pages politely: robots.txt, one request a second per host."""

    def __init__(self, http_get: HttpGet | None) -> None:
        self.real = http_get is None
        self.get: HttpGet = http_get or default_http_get
        self._last: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser | None] = {}

    def fetch(self, url: str) -> tuple[int, str, str]:
        host = urllib.parse.urlsplit(url).netloc
        if self.real:
            wait = self._last.get(host, 0) + HOST_DELAY - time.monotonic()
            if wait > 0:
                time.sleep(wait)
        result = self.get(url)
        self._last[host] = time.monotonic()
        return result

    def allowed(self, url: str) -> bool:
        parts = urllib.parse.urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            status, _final, body = self.fetch(base + "/robots.txt")
            parser: RobotFileParser | None = None
            if status == 200 and body.strip():
                parser = RobotFileParser()
                parser.parse(body.splitlines())
            self._robots[base] = parser
        parser = self._robots[base]
        return True if parser is None else parser.can_fetch("ReachoutBot", url)


# ----------------------------------------------------------------------------------------------------------------
# Adzuna search
# ----------------------------------------------------------------------------------------------------------------
def _jobs(settings: dict[str, Any]) -> dict[str, Any]:
    return {**JOBS_DEFAULTS, **(settings.get("jobs") or {})}


def _first_part(location: str) -> str:
    return (location or "").split(",")[0].strip()


def search(conn: sqlite3.Connection, settings: dict[str, Any], *, http: Callable[[str], dict[str, Any]] | None = None,
           should_stop: Callable[[], bool] | None = None, progress: Callable[[str], None] | None = None
           ) -> dict[str, Any]:
    """Ask Adzuna for e-commerce jobs in each country, keep one candidate per company."""
    cfg = _jobs(settings)
    app_id, app_key = str(cfg["adzuna_app_id"]).strip(), str(cfg["adzuna_app_key"]).strip()
    if not app_id or not app_key:
        raise ValueError("Add your Adzuna app_id and app_key in Settings > Hiring brands")
    call = http or _default_adzuna
    ensure_schema(conn)
    stats = {"found": 0, "new": 0, "recruiters": 0, "agencies": 0, "duplicates": 0, "no_country": 0, "off_topic": 0,
             "errors": 0}
    stopped = False
    refused = ""
    for country in cfg["countries"]:
        code = str(country).upper()
        for keyword in cfg["keywords"]:
            for page in range(1, int(cfg["pages"]) + 1):
                if should_stop and should_stop():
                    stopped = True
                    break
                url = ADZUNA_URL.format(country=code.lower(), page=page, app_id=urllib.parse.quote(app_id),
                                        app_key=urllib.parse.quote(app_key), what=urllib.parse.quote(keyword),
                                        days=int(cfg["days"]))
                if progress:
                    progress(f"Searching {code}: {keyword} (page {page})")
                try:
                    data = call(url)
                except AdzunaRefused as exc:  # the key / limit is the problem: stop instead of failing on every word
                    stats["errors"] += 1
                    store.log(conn, "warn", f"Adzuna search stopped: {exc}")
                    refused = str(exc)
                    stopped = True
                    break
                except Exception as exc:  # noqa: BLE001
                    stats["errors"] += 1
                    store.log(conn, "warn", f"Adzuna search failed ({code} {keyword}): {exc}")
                    break
                results = data.get("results") or []
                rows = []
                for job in results:
                    cat = job.get("category") or {}
                    rows.append({
                        "company": (job.get("company") or {}).get("display_name") or "",
                        "job_title": job.get("title") or "",
                        "location": (job.get("location") or {}).get("display_name") or "", "country": code,
                        "job_url": job.get("redirect_url") or "", "posted": job.get("created") or "",
                        "source_id": str(job.get("id") or ""), "category": cat.get("label") or "",
                        "category_tag": cat.get("tag") or ""})
                got = add_candidates(conn, rows, "adzuna")
                for k in ("found", "new", "recruiters", "agencies", "duplicates", "no_country", "off_topic"):
                    stats[k] += got[k]
                if len(results) < 50:
                    break
            if stopped:
                break
        if stopped:
            break
    conn.commit()
    text = (f"{plural(stats['found'], 'job')} read: {plural(stats['new'], 'new company', 'new companies')}, "
            f"{plural(stats['recruiters'], 'recruiter')} and {plural(stats['agencies'], 'agency', 'agencies')} left out, "
            f"{stats['duplicates']} already known"
            + (f", {plural(stats['off_topic'], 'off-topic job')} set aside" if stats["off_topic"] else "")
            + (f", {plural(stats['errors'], 'search', 'searches')} failed" if stats["errors"] else "")
            + (" (stopped early)" if stopped else "") + "." + (f" {refused}." if refused else ""))
    return {**stats, "text": text}


# ----------------------------------------------------------------------------------------------------------------
# one way in for every job source
# ----------------------------------------------------------------------------------------------------------------
_IN_PLACES = frozenset("""india andhra pradesh arunachal assam bihar chhattisgarh goa gujarat haryana himachal jharkhand
karnataka kerala madhya maharashtra manipur meghalaya mizoram nagaland odisha orissa punjab rajasthan sikkim tamil nadu
telangana tripura uttar uttarakhand bengal delhi ncr mumbai pune bangalore bengaluru hyderabad chennai kolkata
ahmedabad surat jaipur lucknow kanpur nagpur indore bhopal noida gurgaon gurugram faridabad ghaziabad chandigarh
coimbatore kochi cochin thane vadodara visakhapatnam patna ludhiana agra nashik vijayawada mysore mysuru
thiruvananthapuram trivandrum bhubaneswar dehradun ranchi raipur guwahati jodhpur amritsar
mohali gandhinagar zirakpur panchkula bhiwandi vapi rajkot navi kalyan vasai virar pimpri chinchwad aurangabad
solapur kolhapur jalandhar meerut varanasi allahabad prayagraj howrah madurai tiruchirappalli trichy salem tiruppur
erode vellore thoothukudi tirunelveli hubli dharwad mangalore mangaluru belgaum belagavi gulbarga kalaburagi davangere
bellary ballari shimoga tumkur warangal nellore guntur kakinada rajahmundry tirupati kurnool kozhikode calicut thrissur
kollam palakkad malappuram ujjain gwalior jabalpur sagar ratlam bilaspur durg bhilai korba jamshedpur dhanbad bokaro
asansol durgapur siliguri cuttack rourkela berhampur gaya muzaffarpur bhagalpur darbhanga srinagar jammu leh udaipur
kota ajmer bikaner alwar bhilwara sikar jhansi aligarh moradabad bareilly gorakhpur saharanpur mathura firozabad
rohtak hisar panipat karnal sonipat ambala yamunanagar bhatinda patiala amravati akola latur nanded sangli satara
ahmednagar jalgaon dhule bhavnagar jamnagar junagadh anand nadiad morbi mehsana puducherry pondicherry silvassa daman
shillong imphal aizawl kohima agartala itanagar gangtok dimapur panaji margao""".split())
_US_PLACES = frozenset("""usa america alabama alaska arizona arkansas california colorado connecticut delaware florida
georgia hawaii idaho illinois indiana iowa kansas kentucky louisiana maine maryland massachusetts michigan minnesota
mississippi missouri montana nebraska nevada ohio oklahoma oregon pennsylvania tennessee texas utah vermont virginia
washington wisconsin wyoming carolina dakota hampshire chicago houston philadelphia dallas austin jacksonville
charlotte indianapolis seattle denver boston nashville detroit memphis louisville baltimore milwaukee albuquerque
tucson fresno sacramento atlanta omaha raleigh miami oakland minneapolis tulsa bakersfield tampa wichita cleveland""".split())
_US_PHRASES = ("united states", "new york", "new jersey", "new hampshire", "new mexico", "north carolina",
               "south carolina", "north dakota", "south dakota", "rhode island", "west virginia", "district of columbia",
               "san francisco", "los angeles", "las vegas", "san diego", "san jose", "san antonio", "fort worth",
               "el paso", "oklahoma city", "kansas city", "colorado springs", "long beach", "virginia beach",
               "new orleans", "washington dc", "washington, d.c.")
_US_CODES = frozenset("""AL AK AZ AR CA CO CT DE FL GA HI ID IL IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND
OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC""".split())  # "IN" left out: it is also India's code


def country_from_location(text: str) -> str:
    """'IN' for an Indian place, 'US' for an American one, '' when it cannot be told."""
    raw = text or ""
    low = raw.lower()
    words = set(re.findall(r"[a-z]+", low))
    if "india" in words or (words & _IN_PLACES and not words & _US_PLACES):
        return "IN"
    if words & _US_PLACES or any(p in low for p in _US_PHRASES) or {"us", "usa"} & words:
        return "US"
    # a state code counts only in "City, TX" / "(TX)" / "TX 78701" form: "Remote OR Hybrid" is not Oregon
    codes = re.findall(r"(?:,|\()\s*([A-Z]{2})\b", raw) + re.findall(r"\b([A-Z]{2})\s+\d{5}\b", raw)
    if raw.strip() in _US_CODES or any(t in _US_CODES for t in codes):
        return "US"
    return ""


def web_url(url: Any, limit: int = 500) -> str:
    """The address only when it is a plain http(s) link (job pages come from e-mails and APIs: never javascript: etc)."""
    text = str(url or "").strip()
    return text if len(text) <= limit and re.match(r"https?://[^\s<>\"']+$", text, re.I) else ""


def _sighting(conn: sqlite3.Connection, cid: int, found_via: str, platform: str, gmail: str, country: str,
              url: str) -> None:
    conn.execute("INSERT OR IGNORE INTO job_sightings (candidate_id, found_via, platform, gmail, country, job_url, seen_at)"
                 " VALUES (?,?,?,?,?,?,?)", (int(cid), found_via, platform, gmail, country, url, iso()))


def sightings_for(conn: sqlite3.Connection, candidate_ids: list[int]) -> dict[int, list[str]]:
    """Which sources saw each candidate: distinct source keys, in SOURCE_KEYS order."""
    ids = [int(i) for i in candidate_ids]
    out: dict[int, list[str]] = {i: [] for i in ids}
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        marks = ",".join("?" for _ in part)
        for r in conn.execute(f"SELECT candidate_id, found_via, platform FROM job_sightings WHERE candidate_id IN ({marks})", part):
            key = source_key(r["found_via"], r["platform"])
            if key not in out[r["candidate_id"]]:
                out[r["candidate_id"]].append(key)
    order = {k: n for n, k in enumerate(SOURCE_KEYS)}
    for keys in out.values():
        keys.sort(key=lambda k: order.get(k, len(order)))
    return out


def add_candidates(conn: sqlite3.Connection, rows: list[dict[str, Any]], found_via: str) -> dict[str, Any]:
    """The one way a job source adds companies: names cleaned, duplicates / recruiters / agencies handled the same."""
    ensure_schema(conn)
    known = {_squash(r["name"]) for r in conn.execute("SELECT name FROM leads")}
    stats: dict[str, Any] = {"found": 0, "new": 0, "recruiters": 0, "agencies": 0, "duplicates": 0, "no_country": 0,
                        "off_topic": 0, "not_brand": 0}
    for job in rows:
        name = " ".join(str(job.get("company") or "").split())[:150]
        stats["found"] += 1
        if is_anonymous(name):
            continue
        title = str(job.get("job_title") or "")[:200]
        relevant = is_relevant_title(title, name)
        country = str(job.get("country") or "").upper() or country_from_location(str(job.get("location") or ""))
        if country not in ("IN", "US"):
            stats["no_country" if relevant else "off_topic"] += 1
            continue
        key = company_key(name, country)
        if conn.execute("SELECT 1 FROM job_blocklist WHERE company_key = ?", (key,)).fetchone():
            stats["not_brand"] += 1
            continue
        existing = conn.execute("SELECT id, status FROM job_candidates WHERE company_key = ?", (key,)).fetchone()
        platform = str(job.get("platform") or "")[:40]
        gmail = str(job.get("gmail") or "")[:200]
        if _squash(name) in known or (existing and not (existing["status"] == "off_topic" and relevant)):
            stats["duplicates"] += 1
            if existing:
                _sighting(conn, existing["id"], found_via, platform, gmail, country, web_url(job.get("job_url")))
            continue
        category = str(job.get("category") or "")
        if not relevant:
            if existing:  # already set aside for the same reason
                stats["duplicates"] += 1
                _sighting(conn, existing["id"], found_via, platform, gmail, country, web_url(job.get("job_url")))
                continue
            status, reason, bucket = "off_topic", f"job title not about e-commerce: {title}"[:260], "off_topic"
        elif is_recruiter(name, str(job.get("category_tag") or ""), category):
            status, reason, bucket = "recruiter", "looks like a recruiter / staffing firm", "recruiters"
        elif is_agency(name):
            status, reason, bucket = "agency", "looks like an agency or IT firm", "agencies"
        else:
            status, reason, bucket = "new", "", "new"
        now = iso()
        if existing:  # set aside earlier because of its title; a relevant job has now appeared
            conn.execute(
                "UPDATE job_candidates SET job_title=?, job_url=?, location=?, posted=?, category=?, adzuna_id=?, status=?,"
                " reason=?, found_via=?, found_platform=?, found_gmail=?, updated_at=? WHERE id=?",
                (title, web_url(job.get("job_url")), str(job.get("location") or "")[:150], str(job.get("posted") or ""),
                 category, str(job.get("source_id") or ""), status, reason, found_via, platform, gmail, now, existing["id"]))
            _sighting(conn, existing["id"], found_via, platform, gmail, country, web_url(job.get("job_url")))
            stats[bucket] += 1
            continue
        cur = conn.execute(
            "INSERT INTO job_candidates (company, company_key, country, job_title, job_url, location, posted, category,"
            " adzuna_id, status, reason, found_via, found_platform, found_gmail, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (name, key, country, title, web_url(job.get("job_url")),
             str(job.get("location") or "")[:150], str(job.get("posted") or ""), category, str(job.get("source_id") or ""),
             status, reason, found_via, platform, gmail, now, now))
        _sighting(conn, cur.lastrowid, found_via, platform, gmail, country, web_url(job.get("job_url")))
        stats[bucket] += 1
    conn.commit()
    stats["text"] = (f"{plural(stats['found'], 'job')} read: {plural(stats['new'], 'new company', 'new companies')}, "
                     f"{plural(stats['recruiters'], 'recruiter')} and {plural(stats['agencies'], 'agency', 'agencies')} "
                     f"left out, {stats['duplicates']} already known"
                     + (f", {plural(stats['off_topic'], 'off-topic job')} set aside" if stats["off_topic"] else "")
                     + (f", {plural(stats['not_brand'], 'company', 'companies')} skipped (marked not a brand)" if stats["not_brand"] else "")
                     + (f", {stats['no_country']} skipped (country unknown)" if stats["no_country"] else "") + ".")
    return stats


# ----------------------------------------------------------------------------------------------------------------
# website finder: guess the company's own domain (no search engine), check the page really is the company
# ----------------------------------------------------------------------------------------------------------------
_TLDS = {"IN": (".in", ".com", ".co.in"), "US": (".com", ".co", ".us")}
_LEGAL = frozenset("pvt private ltd limited llp llc inc incorporated corp corporation co".split())
_TAIL = frozenset(("brands", "brand", "design", "designs", "home", "store", "stores", "official", "india", "online",
                   "retail", "labs", "studio", "co"))
_SUB_PREFIXES = ("stores.", "store.", "shop.", "locations.", "locator.")
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
MAX_GUESSES = 8


def _title_of(page: str) -> str:
    m = _TITLE_RE.search(page or "")
    return " ".join(html_lib.unescape(m.group(1)).split()) if m else ""


def _default_dns_ok(domain: str) -> bool:
    """True when the domain has an A or AAAA record."""
    import dns.resolver

    for kind in ("A", "AAAA"):
        try:
            if len(dns.resolver.resolve(domain, kind, lifetime=5)):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def guess_domains(company: str, country: str) -> list[str]:
    """Up to 8 likely domains, best first: every name variant with the country's usual endings."""
    words = [w for w in re.findall(r"[a-z0-9]+", (company or "").lower()) if w not in _LEGAL]
    if not words:
        return []
    slugs = ["".join(words)]
    if words[0] == "the" and len(words) > 1:
        slugs.append("".join(words[1:]))
    if 2 <= len(words) <= 4:
        slugs.append("-".join(words))
    trimmed = list(words)
    while len(trimmed) > 1 and trimmed[-1] in _TAIL:
        trimmed.pop()
    if trimmed != words:
        slugs.append("".join(trimmed))
        if trimmed[0] == "the" and len(trimmed) > 1:
            slugs.append("".join(trimmed[1:]))
    out: list[str] = []
    for slug in dict.fromkeys(slugs):
        for tld in _TLDS.get(country.upper(), _TLDS["US"]):
            if len(out) < MAX_GUESSES:
                out.append(slug + tld)
    return out


def clean_site(url: str) -> str:
    """scheme://host/ plus the path only when it is not '/': no tracking (utm_*, gclid ...) or other query."""
    text = (url or "").strip()
    if "://" not in text:
        text = "https://" + text
    parts = urllib.parse.urlsplit(text)
    host = (parts.hostname or "").lower()
    path = parts.path if parts.path not in ("", "/") else "/"
    return f"{parts.scheme or 'https'}://{host}{path}"


def prefer_bare_domain(url: str, fetch: "_Fetcher") -> str:
    """A Maps link on stores. / shop. / locations. is replaced by the bare domain's home page when that is live."""
    from mapsscraper.enrich.extractors import registrable_domain

    host = host_of(url)
    rd = registrable_domain(host) or ""
    if rd and host != rd and host.startswith(_SUB_PREFIXES):
        bare = f"https://{rd}/"
        if not _live_check(bare, fetch)[2]:
            return bare
    return url


_PARK_PHRASES = ("domain is for sale", "this domain is for sale", "buy this domain", "this domain may be for sale",
                 "domain may be for sale", "domain for sale", "is for sale!", "this domain name is for sale",
                 "domain has expired", "parked free", "domain parking")
_PARK_TOKENS = ("godaddy.com/domainsearch", "afternic", "sedo.com", "sedoparking", "dan.com", "hugedomains",
                "namecheap.com/domains", "parkingcrew", "bodis.com", "above.com", "domainmarket")
_JS_GO = re.compile(r"""(?:window\.|document\.|top\.)?location(?:\.href|\.replace\(|\.assign\()?\s*=?\s*\(?\s*["'](https?://[^"']+)""",
                    re.I)


def parked_reason(final_url: str, body: str, site_host: str = "") -> str:
    """Why a page is a parked / for-sale / redirect-away page ('' when it looks like a real site)."""
    from mapsscraper.enrich.crawl import is_parking_host
    from mapsscraper.enrich.extractors import page_signals, registrable_domain

    fhost = host_of(final_url) or ""
    if is_parking_host(fhost):
        return "the address leads to a parked page"
    low = (body or "")[:60_000].lower()
    if any(p in low for p in _PARK_PHRASES):
        return "the page says the domain is for sale"
    if len(body or "") < 30_000 and any(t in low for t in _PARK_TOKENS):
        return "the page is a domain-seller's parking page"
    own = registrable_domain(site_host or fhost) or ""
    targets: list[str] = []
    try:
        sig = page_signals(body, final_url)
    except Exception:  # noqa: BLE001
        sig = None
    if sig is not None:
        if sig.parked:
            return "the site is a parked / default page"
        if sig.meta_refresh:
            targets.append(str(sig.meta_refresh))
    if len(body or "") < 20_000:
        targets += _JS_GO.findall(body or "")
    for t in targets:
        th = host_of(urllib.parse.urljoin(final_url, t))
        if th and registrable_domain(th) != own:
            return "the page sends visitors to another domain" + (" (a parking page)" if is_parking_host(th) else "")
    return ""


def find_website(company: str, country: str, fetch: "_Fetcher", dns_ok: Callable[[str], bool] | None = None
                 ) -> tuple[str, str]:
    """(site, reason) from a domain guess whose home page clearly belongs to the company; ("", "") if none.

    The plain name + the country's first ending (.in / .com) may be accepted on the domain alone; every other guess
    needs the company name in the page title."""
    from mapsscraper.enrich.extractors import public_suffix_info, registrable_domain

    check = dns_ok or _default_dns_ok
    cands = guess_domains(company, country)
    for i, domain in enumerate(cands):
        if not check(domain):
            continue
        status, final, body = fetch.fetch(f"https://{domain}/")
        fhost = host_of(final) or ""
        if status != 200 or not body or registrable_domain(fhost) != registrable_domain(domain):
            continue
        if parked_reason(final, body, domain):
            continue
        label = public_suffix_info(fhost)[1]
        by_domain = i == 0 and bool(label) and label == cands[0].split(".")[0]
        if names_match(company, _title_of(body)) or by_domain:
            return f"https://{domain}/", f"website guessed from the name: {domain}"
    return "", ""


# ----------------------------------------------------------------------------------------------------------------
# e-mail finder + bounce rules
# ----------------------------------------------------------------------------------------------------------------
_BLOCKED_LOCALS = frozenset("""noreply no-reply donotreply do-not-reply no_reply postmaster abuse webmaster privacy
legal dpo unsubscribe mailer-daemon bounce bounces sentry wix example test testing your you yourname name email user
username someone firstname lastname first.last john.doe johndoe domain mail@mail admin@admin root hostmaster
security grievance compliance""".split())
_BUSINESS = ("contact", "hello", "info", "business", "partnerships", "partnership", "partner", "sales", "marketing",
             "ecommerce", "founder", "founders", "hi", "team", "office", "mail", "enquiry", "enquiries", "inquiry",
             "inquiries", "orders", "brand", "growth")
_SUPPORT = ("support", "help", "care", "customercare", "customersupport", "wecare", "reachus", "press", "media", "pr",
            "service", "feedback", "customerservice", "cs")
_TIER2 = ("hr", "career", "careers", "job", "jobs", "recruit", "recruitment", "talent", "hiring", "people", "apply")
_PLACEHOLDER_RE = re.compile(r"^(your|name|email|user|example|test|you|someone|xxx+|abc|demo|sample|yourname|"
                             r"firstname|lastname)(@|$)", re.I)


def _squashed_local(local: str) -> str:
    return local.lower().replace(".", "").replace("-", "").replace("_", "")


def _local_tier(local: str) -> int:
    """0 business boxes and person names, 1 support / press, 2 hr / careers (a hiring pitch fits 0 best)."""
    low = _squashed_local(local)
    if low in _TIER2 or any(low.startswith(t) and len(low) <= len(t) + 3 for t in ("hr", "career", "job", "recruit")):
        return 2
    return 1 if low in _SUPPORT else 0


def safe_email(address: str, website_host: str, mx: Callable[[str], bool], mx_cache: dict[str, bool]) -> str:
    """'' when the address is safe to use, else the reason it was rejected."""
    from mapsscraper.enrich.extractors import email_junk_reason, normalize_email, registrable_domain

    addr = normalize_email(address or "") or ""
    if not addr:
        return "not an address"
    local, _, domain = addr.rpartition("@")
    site_rd = registrable_domain(website_host) or ""
    if not site_rd or registrable_domain(domain) != site_rd:
        return "not on the site's own domain"
    base = local.lower().split("+", 1)[0]
    if base in _BLOCKED_LOCALS or _PLACEHOLDER_RE.match(addr) or re.search(r"\.(png|jpe?g|gif|svg|webp|css|js)$", addr):
        return "placeholder or no-reply address"
    if email_junk_reason(addr, frozenset({site_rd})) is not None:
        return "junk address"
    if domain not in mx_cache:
        mx_cache[domain] = bool(mx(domain))
    return "" if mx_cache[domain] else "the domain has no mail server"


_SHOPIFY_PAGES = ("contact", "policies/privacy-policy", "policies/refund-policy", "policies/terms-of-service",
                  "pages/contact", "pages/contact-us")
_PLAIN_PAGES = ("contact", "contact-us", "about", "careers", "privacy-policy", "privacy")


def is_shopify(body: str) -> bool:
    """True when the home page HTML shows a Shopify store."""
    low = (body or "")[:400_000].lower()
    if "cdn.shopify.com" in low or "shopify.theme" in low or "myshopify.com" in low:
        return True
    return bool(re.search(r"<meta[^>]+generator[^>]+shopify", low))


def _page_urls(home: str, links: list[Any], shopify: bool = False) -> list[str]:
    base = home if home.endswith("/") else home + "/"
    found = [lk.url for lk in links if getattr(lk, "same_site", False)
             and re.search(r"contact|about", f"{lk.text} {lk.url}", re.I)][:2]
    if shopify:  # contact + policy pages come first: Shopify must show the business contact there
        first = [urllib.parse.urljoin(base, p) for p in _SHOPIFY_PAGES]
        order = first + found + [urllib.parse.urljoin(base, p) for p in ("contact-us", "about", "careers")]
    else:
        order = found + [urllib.parse.urljoin(base, p) for p in _PLAIN_PAGES]
    out: list[str] = []
    for u in order:
        if u.rstrip("/") not in (x.rstrip("/") for x in out) and u.rstrip("/") != home.rstrip("/"):
            out.append(u)
    return out


def find_email(home_url: str, home_body: str, fetch: _Fetcher, mx: Callable[[str], bool],
               mx_cache: dict[str, bool]) -> tuple[str, str]:
    """(email, "") or ("", reason): the best safe address from up to 7 pages of the site (8 for Shopify)."""
    from mapsscraper.enrich.extractors import PageContext, extract_page

    host = host_of(home_url)
    found: dict[str, tuple[int, float]] = {}  # address -> (page order, score)
    rejected: dict[str, int] = {}
    fetched = 0
    budget = PAGE_BUDGET
    queue: list[tuple[str, str | None]] = [(home_url, home_body)]
    seen_urls: set[str] = set()
    while queue and fetched < budget:
        url, body = queue.pop(0)
        if url in seen_urls:
            continue
        seen_urls.add(url)
        if not fetch.allowed(url):
            rejected["robots.txt does not allow reading the site"] = 1
            continue
        if body is None:
            status, _f, body = fetch.fetch(url)
            if status != 200 or not body:
                fetched += 1
                continue
        fetched += 1
        try:
            page = extract_page(body, PageContext(page_url=url))
        except Exception:  # noqa: BLE001 - a broken page is just skipped
            continue
        for em in page.emails:
            why = safe_email(em.address, host, mx, mx_cache)
            if why:
                rejected[why] = rejected.get(why, 0) + 1
            elif em.address.lower() not in found:
                found[em.address.lower()] = (len(seen_urls), float(em.score))
        if url == home_url:
            shop = is_shopify(body)
            budget = SHOPIFY_BUDGET if shop else PAGE_BUDGET
            queue = [(u, None) for u in _page_urls(home_url, list(page.links), shop)]
        if any(_squashed_local(a.rpartition("@")[0]) in _BUSINESS for a in found):
            break
    if found:
        best = sorted(found, key=lambda a: (_local_tier(a.rpartition("@")[0]), found[a][0], -found[a][1]))[0]
        return best, ""
    if not rejected:
        return "", "no e-mail address found on the site"
    top = max(rejected, key=lambda k: rejected[k])
    if top == "not on the site's own domain":
        return "", "emails found but none on the site's own domain"
    return "", f"only unsafe addresses found ({top})"


# ----------------------------------------------------------------------------------------------------------------
# process
# ----------------------------------------------------------------------------------------------------------------
def _set_in(conn: sqlite3.Connection, table: str, cid: int, **fields: Any) -> None:
    fields["updated_at"] = iso()
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE {table} SET {sets} WHERE id = ?", (*fields.values(), cid))
    conn.commit()


def _set(conn: sqlite3.Connection, cid: int, **fields: Any) -> None:
    _set_in(conn, "job_candidates", cid, **fields)


def maps_used_today(conn: sqlite3.Connection) -> int:
    """Maps lookups done today by Hiring brands and E-commerce together (one shared daily cap)."""
    today = now_ist().date().isoformat()
    n = int(conn.execute("SELECT COUNT(*) FROM job_candidates WHERE substr(maps_tried_at, 1, 10) = ?",
                         (today,)).fetchone()[0])
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ecom_candidates'").fetchone():
        cols = {r[1] for r in conn.execute("PRAGMA table_info(ecom_candidates)")}
        if "maps_tried_at" in cols:
            n += int(conn.execute("SELECT COUNT(*) FROM ecom_candidates WHERE substr(maps_tried_at, 1, 10) = ?",
                                  (today,)).fetchone()[0])
    return n


class MapsRun:
    """One run's Maps lookups: shared daily cap, ``gap`` seconds between two lookups, stoppable, never raises.
    ``lookup`` returns (kind, place): kind is 'done' (place may be None), 'cap', 'stop' or 'unavailable'."""

    def __init__(self, conn: sqlite3.Connection, table: str, cap: int, gap: float, *,
                 should_stop: Callable[[], bool] | None = None, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.conn, self.table, self.cap, self.gap = conn, table, cap, gap
        self.should_stop, self.clock, self.sleep = should_stop, clock, sleep
        self.off = ""
        self.used = 0
        self.last: float | None = None

    def lookup(self, cid: int, maps: Callable[[str, str, str], dict[str, Any] | None], name: str, city: str,
               country: str) -> tuple[str, dict[str, Any] | None]:
        if self.off:
            return "unavailable", None
        if maps_used_today(self.conn) >= self.cap:
            return "cap", None
        while self.last is not None and self.clock() - self.last < self.gap:  # polite pause, can be stopped
            if self.should_stop and self.should_stop():
                break
            self.sleep(min(1.0, self.gap - (self.clock() - self.last)))
        if self.should_stop and self.should_stop():
            return "stop", None
        place: dict[str, Any] | None = None
        try:
            self.last = self.clock()
            place = maps(name, city, country)
        except MapsUnavailable as exc:
            self.off = str(exc) or "Maps could not be used"
            store.log(self.conn, "warn", f"Maps lookups paused for this run: {self.off}")
            return "unavailable", None  # not about the company: no Maps try used
        except Exception as exc:  # noqa: BLE001
            store.log(self.conn, "warn", f"Maps lookup failed for {name}: {exc}")
        self.last = self.clock()
        _set_in(self.conn, self.table, cid, maps_tried_at=iso())
        self.used += 1
        if place is None and self.should_stop and self.should_stop():
            return "stop", None  # stopped during the look-up
        return "done", place


def _live_check(url: str, fetch: _Fetcher) -> tuple[str, str, str, str]:
    """(final home url, body, "", "") when the site is up, else ("", "", status, reason)."""
    from mapsscraper.enrich.crawl import WebClass, classify_website, is_google_link_host

    wc = classify_website(url)
    if wc.web_class is not WebClass.SITE or not wc.url:
        return "", "", "no_website", "the website is not a usable site (social page, Google link or invalid)"
    status, final, body = fetch.fetch(wc.url)
    fhost = host_of(final) or ""
    if status in (403, 429, 503):
        return "", "", "site_down", "site blocks automatic visits (HTTP 403/429/503)"
    if status != 200 or not body:
        return "", "", "site_down", "site did not open" + (f" (HTTP {status})" if status else "")
    if is_google_link_host(fhost):
        return "", "", "site_down", "the address leads to Google"
    why = parked_reason(final, body, host_of(wc.url) or "")
    if why:
        return "", "", "site_down", why
    return final, body, "", ""


def process(conn: sqlite3.Connection, settings: dict[str, Any], *,
            maps: Callable[[str, str, str], dict[str, Any] | None] | None = None, limit: int | None = None,
            should_stop: Callable[[], bool] | None = None, progress: Callable[[str], None] | None = None,
            http_get: HttpGet | None = None, mx: Callable[[str], bool] | None = None,
            dns_ok: Callable[[str], bool] | None = None, clock: Callable[[], float] = time.monotonic,
            sleep: Callable[[float], None] = time.sleep, ids: list[int] | None = None) -> dict[str, Any]:
    """Website + safe e-mail for every 'new' candidate (or, with ``ids``, only those candidates that are still open). Maps look-ups are spaced ``maps_gap_seconds`` apart."""
    from mapsscraper.enrich.crawl import WebClass, classify_website

    cfg = _jobs(settings)
    ensure_schema(conn)
    fetch = _Fetcher(http_get)
    mx_fn = mx or _default_mx
    mx_cache: dict[str, bool] = {}
    run = MapsRun(conn, "job_candidates", int(cfg["maps_daily_cap"]), float(cfg.get("maps_gap_seconds", 25) or 0),
                  should_stop=should_stop, clock=clock, sleep=sleep)
    out = {"done": 0, "ready": 0, "website_needed": 0, "no_website": 0, "site_down": 0, "no_email": 0,
           "maps_used": 0, "phone_only": 0}
    if ids is None:
        rows = conn.execute("SELECT * FROM job_candidates WHERE status = 'new' ORDER BY id").fetchall()
    else:
        marks = ",".join("?" for _ in ids)
        rows = conn.execute("SELECT * FROM job_candidates WHERE status IN ('new','website_needed','no_email','site_down')"
                            f" AND id IN ({marks}) ORDER BY id", [int(i) for i in ids]).fetchall() if ids else []
    for row in rows[: limit or None]:
        if should_stop and should_stop():
            break
        cid, company, country = int(row["id"]), row["company"], row["country"]
        if progress:
            progress(f"Checking {company} ({out['done'] + 1} of {min(len(rows), limit or len(rows))})")
        website, source, note = row["website"], row["website_source"], ""
        looked = False  # did this run already ask Maps about this company
        if not website:
            website, why = find_website(company, country, fetch, dns_ok)
            if website:
                source, note = "guess", why
                _set(conn, cid, website=website, website_source=source, reason=why)
        maps_wanted = bool(cfg["maps_fallback"] and maps is not None)
        if not website and maps_wanted and run.off:
            continue  # Maps is paused for this run: this company stays 'new' for the next run
        if not website and maps_wanted:
            kind, place = run.lookup(cid, maps, company, _first_part(row["location"]), country)
            if kind == "stop":
                break  # stopped during the pause / look-up: leave this company 'new'
            if kind == "unavailable":
                continue  # stays 'new', no Maps try used
            if kind == "done":
                looked = True
                if place:
                    store_place(conn, cid, place)
                    if names_match(company, str(place.get("name") or "")):
                        site = str(place.get("website") or "").strip()
                        if site and classify_website(site).web_class is WebClass.SITE:
                            website, source = clean_site(prefer_bare_domain(clean_site(site), fetch)), "maps"
                            _set(conn, cid, website=website, website_source="maps")
                        elif phone_only(conn, cid, company, country, out):
                            continue
                        else:
                            _finish(conn, cid, out, "no_website", "found on Google Maps, but it lists no website")
                            continue
        if not website:
            reason = ("no website found by guessing the domain or on Maps" if row["maps_tried_at"] or run.used
                      else "no website found by guessing the domain")
            _finish(conn, cid, out, "website_needed", reason + " (type one in)")
            continue
        home, body, status, reason = _live_check(website, fetch)
        email = ""
        if not status:
            email, why = find_email(home, body, fetch, mx_fn, mx_cache)
            if not email:
                status, reason = "no_email", why
        if status:
            # no safe email: a Maps phone is the next best contact (WhatsApp)
            if not phone_only(conn, cid, company, country, out, check_only=True) and maps_wanted and not looked                     and not row["maps_tried_at"] and not run.off:
                kind, place = run.lookup(cid, maps, company, _first_part(row["location"]), country)
                if kind == "stop":
                    break
                if kind == "done" and place:
                    store_place(conn, cid, place)
            if phone_only(conn, cid, company, country, out):
                continue
            _finish(conn, cid, out, status, reason)
            continue
        _set(conn, cid, email=email, status="ready", reason=note)
        out["ready"] += 1
        out["done"] += 1
    out["maps_used"] = run.used
    out["text"] = (f"{out['done']} checked: {out['ready']} ready, {out['website_needed']} need a website, "
                   f"{out['no_website']} have no website, {out['site_down']} sites down, {out['no_email']} without "
                   f"a safe email" + (f"; {out['maps_used']} Maps lookups." if out["maps_used"] else ".")
                   + (f" Maps lookups paused for this run: {run.off}." if run.off else ""))
    out["maps_paused"] = run.off
    return out


def store_place(conn: sqlite3.Connection, cid: int, place: dict[str, Any], table: str = "job_candidates") -> None:
    """Keep what Google Maps showed for a company: its listed name, link and phone."""
    _set_in(conn, table, cid, maps_name=str(place.get("name") or ""), maps_url=str(place.get("maps_url") or ""),
            phone=str(place.get("phone") or ""))


_PHONE_FILLER = frozenset("pvt private ltd limited llp inc co company india official store the brand".split())


def _phone_name_match(company: str, maps_name: str) -> bool:
    """names_match, but a one-word brand needs the Maps name to be that word plus only filler words (Pvt, Ltd, India ...)."""
    if not names_match(company, maps_name):
        return False
    if len(_tokens(company)) > 1:
        return True
    words = [w for w in re.findall(r"[a-z0-9]+", (maps_name or "").lower()) if w not in _PHONE_FILLER]
    return "".join(words) == _squash(company)


def usable_phone(row: Any, company: str, country: str) -> str:
    """The Maps phone, only when Maps listed the same company and the number is a real one."""
    phone = str(row["phone"] or "")
    if not phone or not row["maps_name"] or not _phone_name_match(company, row["maps_name"]):
        return ""
    return phone if phone_info(phone, country or "IN")[0] else ""


def phone_only(conn: sqlite3.Connection, cid: int, company: str, country: str, out: dict[str, Any], *,
               check_only: bool = False, table: str = "job_candidates") -> bool:
    """No safe email but a usable Maps phone: the company becomes 'ready' on WhatsApp. True when it did."""
    row = conn.execute(f"SELECT phone, maps_name FROM {table} WHERE id = ?", (cid,)).fetchone()
    if row is None or not usable_phone(row, company, country):
        return False
    if check_only:
        return True
    _set_in(conn, table, cid, status="ready", reason="phone only (WhatsApp)")
    out["ready"] += 1
    out["phone_only"] = out.get("phone_only", 0) + 1
    out["done"] += 1
    return True


def _finish(conn: sqlite3.Connection, cid: int, out: dict[str, Any], status: str, reason: str) -> None:
    _set(conn, cid, status=status, reason=reason)
    out[status] += 1
    out["done"] += 1


# ----------------------------------------------------------------------------------------------------------------
# user actions + listing
# ----------------------------------------------------------------------------------------------------------------
def set_website(conn: sqlite3.Connection, cid: int, url: str) -> dict[str, Any]:
    host = host_of(url)
    if not host:
        raise ValueError("That does not look like a website address")
    clean = clean_site(url)
    row = conn.execute("SELECT status FROM job_candidates WHERE id = ?", (cid,)).fetchone()
    if row is None or row["status"] == "imported":  # already a lead: its website is changed in Leads, not here
        raise ValueError("this company is already imported as a lead")
    _set(conn, cid, website=clean, website_source="user", status="new", reason="")
    return {"ok": True, "website": clean}


def restore(conn: sqlite3.Connection, cid: int) -> None:
    conn.execute("UPDATE job_candidates SET status = 'new', reason = '', updated_at = ? WHERE id = ? "
                 "AND status IN ('recruiter', 'agency', 'skipped', 'off_topic')", (iso(), cid))
    conn.commit()


def skip(conn: sqlite3.Connection, cid: int) -> None:
    conn.execute("UPDATE job_candidates SET status = 'skipped', reason = 'skipped by you', updated_at = ? "
                 "WHERE id = ? AND status NOT IN ('imported', 'not_brand')", (iso(), cid))  # not-a-brand: use Undo, never orphan the blocklist row
    conn.commit()


def set_aside_many(conn: sqlite3.Connection, ids: list[int]) -> int:
    """Same effect as the per-row 'Skip' for the given candidate ids only (not imported / not-a-brand rows); returns the count."""
    n = 0
    for cid in {int(i) for i in ids}:
        cur = conn.execute("UPDATE job_candidates SET status = 'skipped', reason = 'skipped by you', updated_at = ? "
                           "WHERE id = ? AND status NOT IN ('imported', 'not_brand', 'skipped')", (iso(), cid))
        n += cur.rowcount
    conn.commit()
    return n


def mark_not_brand(conn: sqlite3.Connection, cid: int) -> bool:
    """Set the company aside for good: its key goes on the blocklist so no source adds it again. Idempotent."""
    row = conn.execute("SELECT company, company_key, status FROM job_candidates WHERE id = ?", (int(cid),)).fetchone()
    if row is None or row["status"] in ("imported", "not_brand"):
        return False
    conn.execute("INSERT OR REPLACE INTO job_blocklist (company_key, company, prev_status, added_at) VALUES (?,?,?,?)",
                 (row["company_key"], row["company"], row["status"], iso()))
    conn.execute("UPDATE job_candidates SET status = 'not_brand', reason = 'Marked not a brand', updated_at = ? WHERE id = ?",
                 (iso(), int(cid)))
    conn.commit()
    return True


def undo_not_brand(conn: sqlite3.Connection, cid: int) -> bool:
    row = conn.execute("SELECT company_key, status FROM job_candidates WHERE id = ?", (int(cid),)).fetchone()
    if row is None or row["status"] != "not_brand":
        return False
    bl = conn.execute("SELECT prev_status FROM job_blocklist WHERE company_key = ?", (row["company_key"],)).fetchone()
    prev = bl["prev_status"] if bl and bl["prev_status"] in STATUSES and bl["prev_status"] != "not_brand" else "new"
    conn.execute("UPDATE job_candidates SET status = ?, reason = '', updated_at = ? WHERE id = ?", (prev, iso(), int(cid)))
    conn.execute("DELETE FROM job_blocklist WHERE company_key = ?", (row["company_key"],))
    conn.commit()
    return True


_SET_ASIDE = {"agency": "looks like an agency", "recruiter": "looks like a recruiter",
              "off_topic": "job is not e-commerce work"}


def flagged_leads(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Imported hiring-brand leads, not yet contacted, that today's agency / recruiter / off-topic filters would hold."""
    rows = conn.execute(
        "SELECT id, name, stage, extra FROM leads WHERE source = 'jobs' "
        "AND stage IN ('needs_scan', 'ready', 'drafted', 'approved') "
        "AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.lead_id = leads.id "
        "AND m.status IN ('sending', 'sent', 'check_manually'))").fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        try:
            extra = json.loads(row["extra"] or "{}")
        except (TypeError, ValueError):
            extra = {}
        title = str(extra.get("job_title") or "") if isinstance(extra, dict) else ""
        name = row["name"] or ""
        if is_agency(name):
            why = "agency"
        elif is_recruiter(name):
            why = "recruiter"
        elif title.strip() and not is_relevant_title(title, name):
            why = "off_topic"
        else:
            continue
        out.append({"lead_id": row["id"], "name": name, "job_title": title, "stage": row["stage"], "why": why})
    out.sort(key=lambda r: (r["why"], r["name"].lower()))
    return out


def set_aside(conn: sqlite3.Connection, lead_ids: list[int] | None) -> dict[str, int]:
    """Skip the listed leads, but only those that are still flagged right now; an empty list touches nothing."""
    wanted = {int(i) for i in (lead_ids or [])}
    if not wanted:
        return {"skipped": 0, "ignored": 0}
    skipped = 0
    with conn:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")  # take the write lock first, so the sender cannot claim a message mid-way
        flagged = {r["lead_id"]: r["why"] for r in flagged_leads(conn)}
        for lead_id in sorted(wanted & set(flagged)):
            lead = store.get_lead(conn, lead_id)
            if not lead:
                continue
            why = flagged[lead_id]
            store.skip_lead(conn, lead, f"set aside: {_SET_ASIDE[why]}",
                            f"lead set aside ({why.replace('_', ' ')})")
            skipped += 1
    return {"skipped": skipped, "ignored": len(wanted) - skipped}


def list_candidates(conn: sqlite3.Connection, status: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM job_candidates" + (" WHERE status = ?" if status else "") + " ORDER BY id DESC"
    return [dict(r) for r in conn.execute(sql, (status,) if status else ())]


def counts(conn: sqlite3.Connection) -> dict[str, int]:
    out = dict.fromkeys(STATUSES, 0)
    for r in conn.execute("SELECT status, COUNT(*) AS n FROM job_candidates GROUP BY status"):
        out[r["status"]] = int(r["n"])
    return out


# ----------------------------------------------------------------------------------------------------------------
# import
# ----------------------------------------------------------------------------------------------------------------
def import_ready(conn: sqlite3.Connection, ids: list[int] | None = None) -> dict[str, Any]:
    """Every 'ready' candidate (or the given ones) becomes an e-mail-only lead, unless it is already a lead."""
    from reachout import importers

    sql = "SELECT * FROM job_candidates WHERE status = 'ready'"
    args: list[Any] = []
    if ids is not None:
        sql += f" AND id IN ({','.join('?' for _ in ids)})"
        args = [int(i) for i in ids]
    batch = f"jobs-{now_ist().date().isoformat()}"
    stats = {"imported": 0, "already": 0}
    for c in conn.execute(sql + " ORDER BY id", args).fetchall():
        host = host_of(c["website"])
        phone = usable_phone(c, c["company"], c["country"])  # Maps phone, only when Maps listed the same company
        e164 = phone_info(phone, c["country"] or "IN")[0] if phone else ""
        dup = conn.execute("SELECT id FROM leads WHERE (host != '' AND host = ?) OR (email != '' AND lower(email) = ?) "
                           "OR (? != '' AND phone_e164 = ?) ORDER BY id LIMIT 1",
                           (host, c["email"].lower(), e164, e164)).fetchone()
        if dup:
            conn.execute("UPDATE job_candidates SET status='imported', lead_id=?, reason='already a lead', "
                         "updated_at=? WHERE id=?", (dup["id"], iso(), c["id"]))
            stats["already"] += 1
            continue
        lead = importers._base_lead(c["company"], source="jobs", website=c["website"], phone=phone, email=c["email"],
                                    category=c["job_title"], city=_first_part(c["location"]), maps_url=c["maps_url"],
                                    country=c["country"], region=c["country"] or "IN")
        lead.update(stage="ready", pitch="hiring", import_batch=batch, extra={
            "job_title": c["job_title"], "job_url": c["job_url"], "posted": c["posted"], "location": c["location"],
            "adzuna_id": c["adzuna_id"], "website_source": c["website_source"], "maps_name": c["maps_name"],
            "phone": c["phone"], "found_via": c["found_via"], "found_platform": c["found_platform"],
            "source_key": source_key(c["found_via"], c["found_platform"])})
        lead_id = importers._insert(conn, lead)
        conn.execute("UPDATE job_candidates SET status='imported', lead_id=?, updated_at=? WHERE id=?",
                     (lead_id, iso(), c["id"]))
        stats["imported"] += 1
    conn.commit()
    text = f"{stats['imported']} added as leads" + (f", {stats['already']} were already leads" if stats["already"] else "") + "."
    return {**stats, "text": text}

