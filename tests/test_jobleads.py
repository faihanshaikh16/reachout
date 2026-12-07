"""Hiring brands: Adzuna search, website + safe e-mail finder, import (no network)."""

import json
from pathlib import Path

import pytest

from reachout import importers, jobleads, store
from reachout.jobleads import (counts, import_ready, list_candidates, maps_used_today, process, restore, search,
                               set_website, skip)

SETTINGS = {"jobs": {"adzuna_app_id": "id", "adzuna_app_key": "key", "countries": ["IN", "US"],
                     "keywords": ["shopify"], "pages": 1, "maps_daily_cap": 2}}


@pytest.fixture
def conn(tmp_path: Path):
    path = tmp_path / "r.db"
    store.init(path)
    c = store.connect(path)
    jobleads.ensure_schema(c)
    yield c
    c.close()


def _job(name, jid="1", tag="it-jobs", label="IT Jobs", loc="Pune, Maharashtra"):
    return {"id": jid, "title": "Shopify Developer", "company": {"display_name": name},
            "location": {"display_name": loc}, "created": "2026-11-20T10:00:00Z",
            "redirect_url": "https://adzuna.example/j/" + jid, "category": {"label": label, "tag": tag}}


def _fake_adzuna(url):
    if "/jobs/in/" in url:
        return {"results": [_job("Mamaearth Pvt Ltd", "1"), _job("Mamaearth", "2"), _job("Acme Staffing Solutions", "3"),
                            _job("Confidential", "4"), _job("Nice Co", "5", tag="hr-jobs", label="HR & Recruitment Jobs"),
                            _job("Souled Store", "6")]}
    return {"results": [_job("Allbirds, Inc.", "7", loc="San Francisco, California"), _job("", "8")]}


def test_search_needs_key(conn):
    with pytest.raises(ValueError, match="Adzuna app_id"):
        search(conn, {"jobs": {}}, http=_fake_adzuna)


def test_search_filters_and_dedupes(conn):
    conn.execute("INSERT INTO leads (source,name,stage,created_at,updated_at) VALUES ('x','Souled Store','ready','a','a')")
    conn.commit()
    res = search(conn, SETTINGS, http=_fake_adzuna)
    assert res["found"] == 8
    assert res["new"] == 2  # Mamaearth (IN), Allbirds (US)
    assert res["recruiters"] == 2
    assert res["duplicates"] == 2  # second Mamaearth + existing lead
    c = counts(conn)
    assert c["new"] == 2 and c["recruiter"] == 2
    names = {r["company"] for r in list_candidates(conn)}
    assert "Confidential" not in names and "" not in names
    restore(conn, [r["id"] for r in list_candidates(conn, "recruiter")][0])
    assert counts(conn)["new"] == 3


def test_search_stop_and_error(conn):
    res = search(conn, SETTINGS, http=lambda u: (_ for _ in ()).throw(RuntimeError("boom")))
    assert res["errors"] == 2
    res = search(conn, SETTINGS, http=_fake_adzuna, should_stop=lambda: True)
    assert res["found"] == 0


# ---- fake web --------------------------------------------------------------------------------------------------
HOME = ("<html><head><title>Mamaearth - Natural care</title></head><body><nav><a href='/contact-us'>Contact us</a></nav>"
        "<p>Welcome</p></body></html>")
CONTACT = ("<html><body><footer><p>Write to <a href='mailto:hello@mamaearth.in'>us</a> or careers@mamaearth.in "
           "or john@gmail.com or help@othersite.com or noreply@mamaearth.in or your@mamaearth.in</p></footer></body></html>")


class Web:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def __call__(self, url):
        self.calls.append(url)
        for key, body in self.pages.items():
            if url.startswith(key):
                if isinstance(body, tuple):
                    return body
                return 200, url, body
        return 404, url, ""


DNS_OK = lambda d: True  # noqa: E731
MX_OK = lambda d: d in {"mamaearth.in", "good.com", "souledshop.in", "allbirds.com"}  # noqa: E731


def _add(conn, company, country="IN", **kw):
    now = "2026-11-27T10:00:00+05:30"
    conn.execute("INSERT INTO job_candidates (company,company_key,country,location,status,created_at,updated_at,job_title) "
                 "VALUES (?,?,?,?,?,?,?,?)", (company, jobleads.company_key(company, country), country,
                                              kw.get("location", "Pune, Maharashtra"), "new", now, now, "Shopify Dev"))
    conn.commit()
    return conn.execute("SELECT id FROM job_candidates WHERE company=?", (company,)).fetchone()[0]


def _row(conn, cid):
    return conn.execute("SELECT * FROM job_candidates WHERE id=?", (cid,)).fetchone()


def test_ready_flow_domain_rule_and_order(conn):
    cid = _add(conn, "Mamaearth Pvt Ltd")
    web = Web({
               "https://mamaearth.in/contact-us": CONTACT, "https://mamaearth.in/robots.txt": (404, "", ""),
               "https://mamaearth.in": HOME})
    res = process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web, mx=MX_OK)
    r = _row(conn, cid)
    assert res["ready"] == 1 and r["status"] == "ready"
    assert r["email"] == "hello@mamaearth.in"  # business box beats careers; gmail / other domain / noreply dropped
    assert r["website_source"] == "guess" and "mamaearth.in" in r["reason"]


def test_only_other_domain_is_no_email(conn):
    cid = _add(conn, "Mamaearth")
    page = "<html><title>Mamaearth</title><body><a href='mailto:x@othersite.com'>m</a> person@gmail.com</body></html>"
    web = Web({ "https://mamaearth.in": page})
    process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web, mx=MX_OK)
    r = _row(conn, cid)
    assert r["status"] == "no_email" and "own domain" in r["reason"]


def test_no_mx_is_rejected(conn):
    cid = _add(conn, "Mamaearth")
    page = "<html><title>Mamaearth</title><body><a href='mailto:hello@mamaearth.in'>m</a></body></html>"
    web = Web({ "https://mamaearth.in": page})
    process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web, mx=lambda d: False)
    assert _row(conn, cid)["status"] == "no_email"
    assert "mail server" in _row(conn, cid)["reason"]


def test_person_before_hr_and_cfemail(conn):
    cid = _add(conn, "Mamaearth")
    page = ("<html><title>Mamaearth</title><body><a href='mailto:jobs@mamaearth.in'>j</a>"
            "<p>Asha: asha.verma@mamaearth.in</p></body></html>")
    web = Web({ "https://mamaearth.in": page})
    process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web, mx=MX_OK)
    assert _row(conn, cid)["email"] == "asha.verma@mamaearth.in"
    from mapsscraper.enrich.extractors import decode_cfemail  # cfemail decoding is the scraper's; just prove it loads
    assert decode_cfemail

def test_cfemail(conn):
    key = 0x42
    addr = "sales@mamaearth.in"
    enc = f"{key:02x}" + "".join(f"{ord(ch) ^ key:02x}" for ch in addr)
    page = f"<html><title>Mamaearth</title><body><a class='__cf_email__' data-cfemail='{enc}'>[email protected]</a></body></html>"
    cid = _add(conn, "Mamaearth")
    web = Web({ "https://mamaearth.in": page})
    process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web, mx=MX_OK)
    assert _row(conn, cid)["email"] == addr


def test_parked_site_is_down(conn):
    cid = _add(conn, "Mamaearth")
    set_website(conn, cid, "https://mamaearth.in/")
    web = Web({
               "https://mamaearth.in": "<html><head><title>Mamaearth - this domain is for sale</title></head>"
                                       "<body>Buy this domain</body></html>"})
    process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web, mx=MX_OK)
    assert _row(conn, cid)["status"] == "site_down"


def test_site_404_is_down(conn):
    cid = _add(conn, "Mamaearth")
    web = Web({})
    process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web, mx=MX_OK)
    assert _row(conn, cid)["status"] == "website_needed"  # no guess answered 200
    assert "guessing" in _row(conn, cid)["reason"]


def test_blocked_vs_no_answer_reasons(conn):
    a, b = _add(conn, "Mamaearth"), _add(conn, "Zorbo Foods")
    set_website(conn, a, "https://mamaearth.in/")
    set_website(conn, b, "https://zorbo.com/")
    web = Web({"https://mamaearth.in/robots": (404, "", ""), "https://mamaearth.in": (403, "https://mamaearth.in/", ""),
               "https://zorbo.com": (0, "https://zorbo.com/", "")})
    process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web, mx=MX_OK)
    assert _row(conn, a)["status"] == "site_down" and "blocks automatic visits" in _row(conn, a)["reason"]
    assert _row(conn, b)["status"] == "site_down" and _row(conn, b)["reason"] == "site did not open"


def test_guess_tld_order_and_cap():
    assert jobleads.guess_domains("Mamaearth Pvt Ltd", "IN") == ["mamaearth.in", "mamaearth.com", "mamaearth.co.in"]
    assert jobleads.guess_domains("Allbirds, Inc.", "US") == ["allbirds.com", "allbirds.co", "allbirds.us"]
    g = jobleads.guess_domains("The Souled Store", "IN")
    assert g[:3] == ["thesouledstore.in", "thesouledstore.com", "thesouledstore.co.in"] and len(g) == 8
    assert "souledstore.in" in g
    assert "bombayshavingcompany.com" in jobleads.guess_domains("Bombay Shaving Company", "IN")
    assert "foo-bar-india.in" in jobleads.guess_domains("Foo Bar India", "IN")
    assert len(jobleads.guess_domains("Alpha Beta Gamma Delta India Official", "IN")) <= 8


def test_guess_rejects_parked_mismatch_and_no_dns(conn):
    a, b, c = _add(conn, "Mamaearth"), _add(conn, "Zorbo Foods"), _add(conn, "Plainco")
    web = Web({"https://mamaearth.in": "<html><title>Mamaearth</title><body>Buy this domain. This domain is for sale</body></html>",
               "https://zorbo-foods.in": "<html><title>Something Else Entirely</title><body>hello</body></html>",
               "https://plainco.in": "<html><title>Plainco</title><body>info@plainco.in</body></html>"})
    process(conn, SETTINGS, dns_ok=lambda d: not d.startswith("plainco"), http_get=web, mx=MX_OK)
    assert _row(conn, a)["status"] == "website_needed"  # parked
    assert _row(conn, b)["status"] == "website_needed"  # hyphen guess, title does not match
    assert _row(conn, c)["status"] == "website_needed"  # no DNS record
    assert not any("plainco" in u for u in web.calls)


def test_clean_site_strips_tracking():
    assert jobleads.clean_site("https://stores.allbirds.com/?utm_source=google&utm_medium=organic&gclid=1")         == "https://stores.allbirds.com/"
    assert jobleads.clean_site("shop.com/about?ref=x#top") == "https://shop.com/about"


def test_maps_stores_subdomain_prefers_bare_domain(conn):
    cid = _add(conn, "Allbirds", "US")
    web = Web({"https://allbirds.com/robots": (404, "", ""), "https://allbirds.com": "<html><title>Allbirds</title>info@allbirds.com</html>",
               "https://stores.allbirds.com": "<html><title>Allbirds Stores</title></html>"})
    maps = lambda *a: {"name": "Allbirds", "website": "https://stores.allbirds.com/?utm_source=google&utm_medium=organic",  # noqa: E731
                       "phone": "", "maps_url": "m", "address": ""}
    process(conn, SETTINGS, dns_ok=lambda d: False, maps=maps, http_get=web, mx=lambda d: True)
    r = _row(conn, cid)
    assert r["website"] == "https://allbirds.com/" and r["website_source"] == "maps" and "utm" not in r["website"]


def test_blocked_guess_means_not_found(conn):
    cid = _add(conn, "Mamaearth")
    web = Web({"https://mamaearth.in": (202, "https://mamaearth.in/", "<html>captcha</html>")})
    res = process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web, mx=MX_OK)
    assert _row(conn, cid)["status"] == "website_needed" and res["website_needed"] == 1


def test_name_mismatch_is_not_accepted(conn):
    cid = _add(conn, "Zorbo Foods")
    web = Web({
               "https://totallyother.com": "<html><title>Other Things</title></html>"})
    process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web, mx=MX_OK)
    assert _row(conn, cid)["status"] == "website_needed"


def test_user_typed_website_skips_search(conn):
    cid = _add(conn, "Zorbo Foods")
    set_website(conn, cid, "good.com")
    web = Web({"https://good.com": "<html><title>x</title><body>mail info@good.com</body></html>"})
    process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web, mx=MX_OK)
    r = _row(conn, cid)
    assert r["website_source"] == "user" and r["status"] == "ready" and r["email"] == "info@good.com"
    assert not any("zorbofoods" in u for u in web.calls)
    with pytest.raises(ValueError):
        set_website(conn, cid, "not a site")


def test_maps_fallback_match_mismatch_and_cap(conn):
    a, b, c, d = (_add(conn, n) for n in ("Souled Store", "Zorbo Foods", "Plainco", "Fourth Brand"))
    web = Web({
               "https://souledshop.in": "<html><title>The Souled Store</title><body>info@souledshop.in</body></html>"})
    calls = []

    def maps(company, city, country):
        calls.append((company, city, country))
        return {"Souled Store": {"name": "The Souled Store", "website": "https://souledshop.in/?utm_source=google", "phone": "+91 98",
                                 "maps_url": "https://maps/x", "address": "Pune"},
                "Zorbo Foods": {"name": "Completely Different Name", "website": "https://other.com", "phone": "",
                                "maps_url": "", "address": ""},
                "Plainco": {"name": "Plainco", "website": "", "phone": "123", "maps_url": "m", "address": ""}}.get(company)

    res = process(conn, SETTINGS, dns_ok=DNS_OK, maps=maps, http_get=web, mx=MX_OK)
    assert _row(conn, a)["status"] == "ready" and _row(conn, a)["website_source"] == "maps"
    assert _row(conn, a)["website"] == "https://souledshop.in/"
    assert _row(conn, a)["maps_name"] == "The Souled Store" and _row(conn, a)["phone"] == "+91 98"
    assert _row(conn, b)["status"] == "website_needed" and _row(conn, b)["maps_name"] == "Completely Different Name"
    assert _row(conn, b)["website"] == ""
    assert _row(conn, c)["status"] == "website_needed" or _row(conn, c)["status"] == "no_website"
    assert calls[0] == ("Souled Store", "Pune", "IN")
    assert res["maps_used"] == 2 and maps_used_today(conn) == 2  # cap of 2: the others got no Maps lookup
    assert len(calls) == 2
    assert _row(conn, c)["maps_tried_at"] is None and _row(conn, d)["maps_tried_at"] is None


def test_maps_no_website(conn):
    cid = _add(conn, "Plainco")
    web = Web({})
    process(conn, SETTINGS, dns_ok=DNS_OK, maps=lambda *a: {"name": "Plainco", "website": "", "phone": "1", "maps_url": "m",
                                             "address": ""}, http_get=web, mx=MX_OK)
    assert _row(conn, cid)["status"] == "no_website"


def test_import_ready(conn):
    cid = _add(conn, "Mamaearth")
    dup = _add(conn, "Other Brand")
    conn.execute("UPDATE job_candidates SET status='ready', website='https://mamaearth.in/', email='hello@mamaearth.in', "
                 "website_source='guess', country='IN' WHERE id=?", (cid,))
    conn.execute("UPDATE job_candidates SET status='ready', website='https://www.exists.com/', email='a@exists.com' "
                 "WHERE id=?", (dup,))
    conn.execute("INSERT INTO leads (source,name,host,stage,created_at,updated_at) VALUES ('x','Exists','exists.com','ready','a','a')")
    conn.commit()
    res = import_ready(conn)
    assert res["imported"] == 1 and res["already"] == 1
    lead = conn.execute("SELECT * FROM leads WHERE source='jobs'").fetchone()
    assert lead["pitch"] == "hiring" and lead["stage"] == "ready" and lead["email"] == "hello@mamaearth.in"
    assert lead["phone_e164"] == "" and lead["host"] == "mamaearth.in" and lead["country"] == "IN"
    assert lead["import_batch"].startswith("jobs-")
    extra = json.loads(lead["extra"])
    assert extra["job_title"] == "Shopify Dev" and extra["website_source"] == "guess"
    assert _row(conn, cid)["status"] == "imported" and _row(conn, cid)["lead_id"] == lead["id"]
    assert _row(conn, dup)["reason"] == "already a lead"
    assert import_ready(conn)["imported"] == 0


def test_skip_and_restore(conn):
    cid = _add(conn, "Mamaearth")
    skip(conn, cid)
    assert _row(conn, cid)["status"] == "skipped"
    restore(conn, cid)
    assert _row(conn, cid)["status"] == "new"


def test_adzuna_refusal_stops_instead_of_failing_every_word(conn):
    calls = []

    def refused(url):
        calls.append(url)
        raise jobleads.AdzunaRefused("Adzuna refused the app id / app key (HTTP 401)")

    res = search(conn, {"jobs": {**SETTINGS["jobs"], "keywords": ["a", "b", "c"]}}, http=refused)
    assert len(calls) == 1 and res["errors"] == 1 and "HTTP 401" in res["text"]
    assert "key" not in res["text"].replace("app key", "")  # the secret itself is never in the text


def test_stop_during_maps_leaves_company_new(conn):
    cid = _add(conn, "Zorbo Foods")
    stop = {"now": False}

    def maps(*a):
        stop["now"] = True
        return None  # what the runner returns when the look-up was stopped

    process(conn, SETTINGS, dns_ok=DNS_OK, maps=maps, http_get=Web({}), mx=MX_OK, should_stop=lambda: stop["now"])
    assert _row(conn, cid)["status"] == "new"


def test_typing_a_website_for_an_imported_company_is_refused(conn):
    cid = _add(conn, "Mamaearth")
    conn.execute("UPDATE job_candidates SET status='imported' WHERE id=?", (cid,))
    conn.commit()
    with pytest.raises(ValueError):
        set_website(conn, cid, "mamaearth.in")
    assert _row(conn, cid)["status"] == "imported"


def test_maps_unavailable_pauses_maps_and_leaves_companies_new(conn):
    a, b, c = (_add(conn, n) for n in ("Souled Store", "Zorbo Foods", "Mamaearth"))
    calls = []

    def maps(company, city, country):
        calls.append(company)
        raise jobleads.MapsUnavailable("Google showed a check - try again later")

    web = Web({"https://mamaearth.in/contact-us": CONTACT, "https://mamaearth.in/robots.txt": (404, "", ""),
               "https://mamaearth.in": HOME})
    res = process(conn, SETTINGS, dns_ok=lambda d: d == "mamaearth.in", maps=maps, http_get=web, mx=MX_OK)
    assert len(calls) == 1  # Maps is not tried again in this run
    for cid in (a, b):
        assert _row(conn, cid)["status"] == "new" and _row(conn, cid)["maps_tried_at"] is None
    assert maps_used_today(conn) == 0 and res["maps_used"] == 0
    assert _row(conn, c)["status"] == "ready"  # domain guessing carried on
    assert "Maps lookups paused for this run: Google showed a check" in res["text"]


def test_maps_no_match_still_marks_website_needed(conn):
    cid = _add(conn, "Zorbo Foods")
    res = process(conn, SETTINGS, dns_ok=DNS_OK, maps=lambda *a: None, http_get=Web({}), mx=MX_OK)
    assert _row(conn, cid)["status"] == "website_needed" and _row(conn, cid)["maps_tried_at"] is not None
    assert res["maps_used"] == 1 and "paused" not in res["text"]


# ---- review fixes ----------------------------------------------------------------------------------------------
def test_guess_rejects_for_sale_redirect_and_first_tld_rule(conn):
    a, b = _add(conn, "Bombas", "US"), _add(conn, "Zing Wear", "US")
    sale = "<html><head><title>bombas.co</title></head><body>This domain may be for sale. Buy this domain at GoDaddy</body></html>"
    js = "<html><body><script>window.location.href = 'https://www.godaddy.com/forsale/zingwear.co'</script></body></html>"
    web = Web({"https://bombas.com": (403, "https://bombas.com/", ""), "https://bombas.co": sale,
               "https://zingwear.com": (404, "", ""), "https://zingwear.co": js})
    process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web, mx=MX_OK)
    assert _row(conn, a)["status"] == "website_needed" and _row(conn, b)["status"] == "website_needed"
    assert jobleads.parked_reason("https://x.com/", "<meta http-equiv='refresh' content='0;url=https://elsewhere.net/'>")


def test_label_match_only_for_first_tld(conn):
    cid = _add(conn, "Zorbo Foods")
    web = Web({"https://zorbofoods.com": "<html><title>Hello world</title><body>info@zorbofoods.com</body></html>"})
    process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web, mx=MX_OK)  # IN: .com is the second ending, no title match
    assert _row(conn, cid)["status"] == "website_needed"
    cid2 = _add(conn, "Bombas", "US")
    web2 = Web({"https://bombas.com": "<html><title>Hello world</title><body>info@bombas.com</body></html>"})
    process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web2, mx=lambda d: True)  # US first ending: domain alone is enough
    assert _row(conn, cid2)["status"] == "ready"


def test_user_site_parked_body_is_down(conn):
    cid = _add(conn, "Zorbo Foods")
    set_website(conn, cid, "https://zorbo.com/")
    web = Web({"https://zorbo.com": "<html><title>zorbo.com</title><body>The domain is for sale</body></html>"})
    process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web, mx=MX_OK)
    assert _row(conn, cid)["status"] == "site_down"


def test_maps_gap_is_enforced_and_stoppable(conn):
    for n in ("Aaa Corp", "Bbb Corp", "Ccc Corp"):
        _add(conn, n)
    t = [0.0]
    naps = []
    sleep = lambda x: (naps.append(x), t.__setitem__(0, t[0] + x))  # noqa: E731
    stamps = []
    maps = lambda *a: stamps.append(t[0])  # noqa: E731
    settings = {"jobs": {**SETTINGS["jobs"], "maps_daily_cap": 10, "maps_gap_seconds": 25}}
    process(conn, settings, dns_ok=lambda d: False, maps=maps, http_get=Web({}), mx=MX_OK, clock=lambda: t[0], sleep=sleep)
    assert len(stamps) == 3 and stamps[1] - stamps[0] >= 25 and stamps[2] - stamps[1] >= 25
    assert all(x <= 1.0 for x in naps)
    # stopping during the pause leaves the company 'new'
    d = _add(conn, "Ddd Corp"); e = _add(conn, "Eee Corp")
    calls = []
    t[0] = 1000.0
    process(conn, settings, dns_ok=lambda d: False, maps=lambda *a: calls.append(1), http_get=Web({}), mx=MX_OK,
            clock=lambda: t[0], sleep=sleep, should_stop=lambda: len(calls) >= 1)
    assert len(calls) == 1 and _row(conn, e)["status"] == "new"


def test_email_order_for_hiring_pitch():
    tier = jobleads._local_tier
    assert tier("founder") == tier("asha.verma") == tier("partnerships") == 0
    assert tier("support") == tier("care") == tier("press") == 1
    assert tier("hr") == tier("careers") == 2


def test_email_order_picks_one(conn):
    cid = _add(conn, "Mamaearth")
    page = ("<html><title>Mamaearth</title><body>support@mamaearth.in careers@mamaearth.in "
            "partnerships@mamaearth.in</body></html>")
    process(conn, SETTINGS, dns_ok=DNS_OK, http_get=Web({"https://mamaearth.in": page}), mx=MX_OK)
    assert _row(conn, cid)["email"] == "partnerships@mamaearth.in"


def test_trailing_generic_words_slug():
    g = jobleads.guess_domains("Bewakoof Brands", "IN")
    assert g[:3] == ["bewakoofbrands.in", "bewakoofbrands.com", "bewakoofbrands.co.in"]  # full name first
    assert "bewakoof.in" in g and "bewakoof.com" in g and len(g) == 8
    assert "chumbak.com" in jobleads.guess_domains("Chumbak Design", "IN")


def test_trimmed_guess_accepted_on_title(conn):
    cid = _add(conn, "Chumbak Design")
    web = Web({"https://chumbak.com": "<html><title>Chumbak - Home decor</title><body>care@chumbak.com hello@chumbak.com</body></html>"})
    process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web, mx=lambda d: True)
    r = _row(conn, cid)
    assert r["status"] == "ready" and r["website"] == "https://chumbak.com/" and r["email"] == "hello@chumbak.com"


T = "Shopify Store Manager"


# ---- round 2: Shopify pages, agency filter, add_candidates -----------------------------------------------------
SHOP_HOME = ("<html><head><title>Mamaearth</title><link href='https://cdn.shopify.com/s/files/x.css'></head>"
             "<body>Welcome</body></html>")
POLICY = "<html><body>Questions? Email us at care@mamaearth.in</body></html>"


def test_shopify_detection():
    assert jobleads.is_shopify("<script src='https://cdn.shopify.com/a.js'></script>")
    assert jobleads.is_shopify("<script>Shopify.theme = {}</script>")
    assert jobleads.is_shopify("<a href='https://x.myshopify.com'>")
    assert jobleads.is_shopify("<meta name='generator' content='Shopify'>")
    assert not jobleads.is_shopify("<html><title>Plain site</title></html>")


def test_shopify_policy_page_email(conn):
    cid = _add(conn, "Mamaearth")
    web = Web({"https://mamaearth.in/policies/privacy-policy": POLICY, "https://mamaearth.in/robots.txt": (404, "", ""),
               "https://mamaearth.in": SHOP_HOME})
    process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web, mx=MX_OK)
    r = _row(conn, cid)
    assert r["status"] == "ready" and r["email"] == "care@mamaearth.in"
    pages = [u for u in web.calls if "robots" not in u]
    assert pages[2].endswith("/contact") and pages[3].endswith("/policies/privacy-policy")


def test_non_shopify_privacy_page(conn):
    cid = _add(conn, "Mamaearth")
    web = Web({"https://mamaearth.in/privacy-policy": POLICY, "https://mamaearth.in/robots.txt": (404, "", ""),
               "https://mamaearth.in": HOME})
    process(conn, SETTINGS, dns_ok=DNS_OK, http_get=web, mx=MX_OK)
    assert _row(conn, cid)["email"] == "care@mamaearth.in"
    assert not any("/policies/" in u for u in web.calls)


def test_page_budget_respected(conn):
    # an address that never appears: every allowed page is read, then it stops
    web = Web({"https://mamaearth.in/robots.txt": (404, "", ""), "https://mamaearth.in": HOME})
    fetch = jobleads._Fetcher(web)
    jobleads.find_email("https://mamaearth.in/", HOME, fetch, MX_OK, {})
    pages = [u for u in web.calls if "robots" not in u]
    assert len(pages) == jobleads.PAGE_BUDGET - 1
    web2 = Web({"https://mamaearth.in/robots.txt": (404, "", ""), "https://mamaearth.in": SHOP_HOME})
    jobleads.find_email("https://mamaearth.in/", SHOP_HOME, jobleads._Fetcher(web2), MX_OK, {})
    pages2 = [u for u in web2.calls if "robots" not in u]
    assert len(pages2) == jobleads.SHOPIFY_BUDGET - 1  # home is already in hand and counts as one of the 8
    assert jobleads.SHOPIFY_BUDGET == 8 and jobleads.PAGE_BUDGET == 7


@pytest.mark.parametrize("name", ["Fruitbowl Digital", "XYZ Infotech Pvt Ltd", "ABC Media",
                                  "Acme Creative Studio", "Zen Consulting"])
def test_agency_names(name):
    assert jobleads.is_agency(name) and not jobleads.is_recruiter(name)


@pytest.mark.parametrize("name", ["Mattel, Inc.", "Mamaearth", "Bewakoof Brands", "The Souled Store",
                                  "Bombay Shaving Company", "Chumbak Design", "Brooklinen", "Glossier Inc",
                                  "Parachute Home", "Acme Ventures", "Wakefit Solutions", "Lenskart Solutions",
                                  "Boat Technologies", "Sugar Cosmetics Tech"])
def test_brand_names_are_kept(name):
    assert not jobleads.is_agency(name) and not jobleads.is_recruiter(name)


def test_hr_word_is_recruiter_first():
    assert jobleads.is_recruiter("BLUE SKIES HR")
    assert not jobleads.is_recruiter("Hrithik Foods")


def test_agency_status_and_restore(conn):
    res = jobleads.add_candidates(conn, [{"company": "Fruitbowl Digital", "country": "IN", "location": "Pune", "job_title": T},
                                         {"company": "BLUE SKIES HR Digital", "country": "IN", "job_title": T},
                                         {"company": "Mamaearth", "country": "IN", "job_title": T}], "alerts")
    assert res["agencies"] == 1 and res["recruiters"] == 1 and res["new"] == 1
    assert counts(conn)["agency"] == 1
    row = list_candidates(conn, "agency")[0]
    assert row["reason"] == "looks like an agency or IT firm" and row["found_via"] == "alerts"
    restore(conn, row["id"])
    assert counts(conn)["agency"] == 0 and counts(conn)["new"] == 2


def test_country_from_location():
    f = jobleads.country_from_location
    assert f("Pune, Maharashtra") == "IN" and f("Bengaluru") == "IN" and f("Remote, India") == "IN"
    assert f("San Francisco, California") == "US" and f("Austin, TX") == "US" and f("New York, NY, USA") == "US"
    assert f("United States") == "US" and f("Berlin") == "" and f("") == ""


def test_add_candidates_dedupe_country_and_found_via(conn):
    conn.execute("INSERT INTO leads (source,name,stage,created_at,updated_at) VALUES ('x','Souled Store','ready','a','a')")
    conn.commit()
    rows = [{"company": "Mamaearth Pvt Ltd", "job_title": T, "location": "Pune, Maharashtra", "country": "",
             "job_url": "https://x.example/u", "posted": "p", "source_id": "1"},
            {"company": "Allbirds, Inc.", "location": "Austin, TX", "country": "", "job_title": T},
            {"company": "Nowhere Co", "location": "Berlin", "country": "", "job_title": T},
            {"company": "Confidential", "location": "Pune", "country": "IN", "job_title": T},
            {"company": "Souled Store", "country": "IN", "job_title": T}]
    first = jobleads.add_candidates(conn, rows, "jooble")
    assert (first["found"], first["new"], first["no_country"], first["duplicates"]) == (5, 2, 1, 1)
    second = jobleads.add_candidates(conn, [{"company": "Mamaearth", "country": "IN", "job_title": T}], "careerjet")
    assert second["duplicates"] == 1 and second["new"] == 0 and "text" in second
    by = {r["company"]: r for r in list_candidates(conn)}
    assert by["Mamaearth Pvt Ltd"]["found_via"] == "jooble" and by["Mamaearth Pvt Ltd"]["country"] == "IN"
    assert by["Allbirds, Inc."]["country"] == "US" and by["Mamaearth Pvt Ltd"]["job_url"] == "https://x.example/u"


def test_found_via_migration_twice(tmp_path):
    import sqlite3
    c = sqlite3.connect(tmp_path / "old.db")
    c.row_factory = sqlite3.Row
    c.executescript("""CREATE TABLE job_candidates (id INTEGER PRIMARY KEY, company TEXT NOT NULL,
        company_key TEXT NOT NULL UNIQUE, country TEXT NOT NULL DEFAULT '', job_title TEXT NOT NULL DEFAULT '',
        job_url TEXT NOT NULL DEFAULT '', location TEXT NOT NULL DEFAULT '', posted TEXT NOT NULL DEFAULT '',
        category TEXT NOT NULL DEFAULT '', adzuna_id TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'new',
        reason TEXT NOT NULL DEFAULT '', website TEXT NOT NULL DEFAULT '', website_source TEXT NOT NULL DEFAULT '',
        maps_name TEXT NOT NULL DEFAULT '', maps_url TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
        email TEXT NOT NULL DEFAULT '', lead_id INTEGER, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        maps_tried_at TEXT);
        INSERT INTO job_candidates (company,company_key,created_at,updated_at) VALUES ('Old Co','oldco|IN','a','a');""")
    jobleads.ensure_schema(c)
    c.execute("INSERT INTO job_candidates (company,company_key,found_via,created_at,updated_at) "
              "VALUES ('New','new|IN','jooble','a','a')")
    jobleads.ensure_schema(c)  # second run: no error, nothing overwritten
    got = {r["company"]: r["found_via"] for r in c.execute("SELECT * FROM job_candidates")}
    assert got == {"Old Co": "adzuna", "New": "jooble"}
    c.close()


def test_adzuna_goes_through_add_candidates(conn, monkeypatch):
    seen = []
    real = jobleads.add_candidates
    monkeypatch.setattr(jobleads, "add_candidates", lambda c, rows, via: (seen.append((len(rows), via)), real(c, rows, via))[1])
    fake = lambda u: {"results": [_job("Fruitbowl Digital", "1"), _job("Mamaearth", "2")]} if "/in/" in u else {"results": []}  # noqa: E731
    res = search(conn, SETTINGS, http=fake)
    assert seen and seen[0] == (2, "adzuna")
    assert res["agencies"] == 1 and res["new"] == 1 and "1 agency" in res["text"] and "no_country" in res
    assert {r["found_via"] for r in list_candidates(conn)} == {"adzuna"}


@pytest.mark.parametrize("title", ["Shopify Developer", "E-commerce Manager", "Ecommerce Executive", "Marketplace Manager",
                                   "Amazon Seller Central Specialist", "Amazon Account Manager", "Flipkart Catalog Executive",
                                   "D2C Growth Lead", "Performance Marketing Manager", "Quick Commerce Associate",
                                   "Magento Developer", "Online Store Manager"])
def test_relevant_titles(title):
    assert jobleads.is_relevant_title(title)


@pytest.mark.parametrize("title", ["Business Intelligence Senior Specialist", "Sr. Project Construction Manager, Data Center",
                                   "Assistant Store Manager", "Amazon Warehouse Associate", "", "Java Developer"])
def test_off_topic_titles(title):
    assert not jobleads.is_relevant_title(title)


def test_add_candidates_sets_off_topic_aside(conn):
    rows = [{"company": "NTT DATA", "job_title": "Business Intelligence Senior Specialist", "country": "IN"},
            {"company": "Amazon", "job_title": "Sr. Project Construction Manager, Data Center", "country": "IN"},
            {"company": "Westside", "job_title": "Assistant Store Manager", "country": "IN"},
            {"company": "Mamaearth", "job_title": "ecommerce manager", "country": "IN"}]
    res = jobleads.add_candidates(conn, rows, "jooble")
    assert res["found"] == 4 and res["new"] == 1 and res["off_topic"] == 3 and "3 off-topic jobs set aside" in res["text"]
    by = {r["company"]: r for r in list_candidates(conn)}
    assert by["Mamaearth"]["status"] == "new" and by["NTT DATA"]["status"] == "off_topic"
    assert by["Westside"]["reason"] == "job title not about e-commerce: Assistant Store Manager"
    # process / import ignore them; Bring back makes them new
    assert process(conn, SETTINGS, http_get=lambda u: (0, u, ""), dns_ok=lambda d: False, mx=lambda d: False)["done"] == 1
    assert by["NTT DATA"]["id"] and conn.execute("SELECT status FROM job_candidates WHERE company='NTT DATA'").fetchone()[0] == "off_topic"
    assert counts(conn)["off_topic"] == 3 and import_ready(conn)["imported"] == 0
    restore(conn, by["NTT DATA"]["id"])
    assert conn.execute("SELECT status FROM job_candidates WHERE company='NTT DATA'").fetchone()[0] == "new"


def test_off_topic_company_becomes_new_when_a_relevant_job_arrives_from_any_source(conn):
    jobleads.add_candidates(conn, [{"company": "Mamaearth", "country": "IN", "job_title": "Java Developer"}], "jooble")
    r = jobleads.add_candidates(conn, [{"company": "Mamaearth Pvt Ltd", "country": "IN", "job_title": "Ecommerce Manager",
                                        "job_url": "https://x.example/j"}], "careerjet")
    assert (r["new"], r["duplicates"]) == (1, 0)
    rows = list_candidates(conn)
    assert len(rows) == 1 and rows[0]["status"] == "new" and rows[0]["job_title"] == "Ecommerce Manager"
    assert rows[0]["found_via"] == "careerjet" and rows[0]["job_url"] == "https://x.example/j" and rows[0]["reason"] == ""
    again = jobleads.add_candidates(conn, [{"company": "Mamaearth", "country": "IN", "job_title": "Ecommerce Manager"}], "alerts")
    assert again["duplicates"] == 1
    other = jobleads.add_candidates(conn, [{"company": "Zeta Co", "country": "IN", "job_title": "Cook"},
                                           {"company": "Zeta Co", "country": "IN", "job_title": "Driver"}], "alerts")
    assert (other["off_topic"], other["duplicates"]) == (1, 1)


def test_plural_texts():
    from reachout.config import plural
    assert plural(1, "agency", "agencies") == "1 agency" and plural(2, "agency", "agencies") == "2 agencies"
    assert plural(1, "recruiter") == "1 recruiter" and plural(0, "job") == "0 jobs"


def test_job_url_keeps_only_http_links_and_text_is_capped(conn):
    rows = [{"company": "Acme Brand", "country": "IN", "job_title": T + " " + "x" * 400, "job_url": "javascript:alert(1)"},
            {"company": "Beta Brand", "country": "IN", "job_title": T, "job_url": "https://ok.example/j?a=1"},
            {"company": "Gamma Brand", "country": "IN", "job_title": T, "job_url": "data:text/html,<b>"}]
    jobleads.add_candidates(conn, rows, "alerts")
    by = {r["company"]: r for r in list_candidates(conn)}
    assert by["Acme Brand"]["job_url"] == "" and len(by["Acme Brand"]["job_title"]) == 200
    assert by["Beta Brand"]["job_url"] == "https://ok.example/j?a=1" and by["Gamma Brand"]["job_url"] == ""


def test_state_code_needs_city_comma_form_so_remote_or_is_not_oregon():
    assert jobleads.country_from_location("Remote OR Hybrid") == ""
    assert jobleads.country_from_location("Portland, OR") == "US"
    assert jobleads.country_from_location("Austin TX 78701") == "US"
    assert jobleads.country_from_location("Indianapolis, IN") == "US"  # the city name tells
    assert jobleads.country_from_location("Springfield, IN") == ""
    assert jobleads.country_from_location("Pune, Maharashtra") == "IN"


def test_found_via_migration_on_round_one_table_and_twice(tmp_path):
    import sqlite3
    c = sqlite3.connect(tmp_path / "old.db")
    c.row_factory = sqlite3.Row
    c.executescript("""CREATE TABLE job_candidates (id INTEGER PRIMARY KEY, company TEXT NOT NULL,
        company_key TEXT NOT NULL UNIQUE, country TEXT NOT NULL DEFAULT '', job_title TEXT NOT NULL DEFAULT '',
        job_url TEXT NOT NULL DEFAULT '', location TEXT NOT NULL DEFAULT '', posted TEXT NOT NULL DEFAULT '',
        category TEXT NOT NULL DEFAULT '', adzuna_id TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'new',
        reason TEXT NOT NULL DEFAULT '', website TEXT NOT NULL DEFAULT '', website_source TEXT NOT NULL DEFAULT '',
        maps_name TEXT NOT NULL DEFAULT '', maps_url TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
        email TEXT NOT NULL DEFAULT '', lead_id INTEGER, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        maps_tried_at TEXT);
        INSERT INTO job_candidates (company, company_key, created_at, updated_at) VALUES ('Old Co', 'oldco|IN', 'a', 'a');""")
    jobleads.ensure_schema(c)
    jobleads.ensure_schema(c)
    assert c.execute("SELECT found_via FROM job_candidates").fetchone()[0] == "adzuna"


@pytest.mark.parametrize("title", ["Amazon PPC Specialist", "Amazon Ads Manager", "Amazon Executive", "Amazon A+ Content Writer",
                                   "Amazon FBA Manager", "Amazon Brand Store Manager", "Amazon Category Manager",
                                   "PPC Executive - Ecommerce", "Flipkart Ads Manager", "Blinkit Category Manager",
                                   "Zepto Account Manager", "Swiggy Instamart Growth", "Ecommerce Executive", "E-com Executive",
                                   "Listing Executive", "Quick commerce manager"])
def test_amazon_seller_side_and_new_ecom_titles_are_relevant(title):
    assert jobleads.is_relevant_title(title, "Mamaearth")


@pytest.mark.parametrize("title,company", [("Amazon Warehouse Associate", "Mamaearth"), ("Real Estate Listing Agent", "Acme Realty"),
                                           ("Property Listing Manager", "Acme"), ("PPC Specialist for Dentists", "Acme"),
                                           ("Amazon Seller Support Associate", "Amazon"),
                                           ("Ecommerce Manager", "Amazon.com Services LLC"),
                                           ("Catalog Executive", "Amazon Development Centre India")])
def test_not_relevant(title, company):
    assert not jobleads.is_relevant_title(title, company)


def test_amazon_itself_dropped_but_amazonia_kept(conn):
    r = jobleads.add_candidates(conn, [
        {"company": "Amazon Development Centre India", "country": "IN", "job_title": "Amazon Seller Executive"},
        {"company": "Amazonia Naturals", "country": "IN", "job_title": "Amazon Seller Executive"}], "alerts")
    assert (r["new"], r["off_topic"]) == (1, 1)


@pytest.mark.parametrize("place,want", [("Mohali, Punjab", "IN"), ("Gandhinagar", "IN"), ("Navi Mumbai", "IN"), ("Zirakpur", "IN"),
                                        ("Panchkula", "IN"), ("Bhiwandi", "IN"), ("Vapi", "IN"), ("Rajkot", "IN"), ("Kochi", "IN"),
                                        ("Nagpur", "IN"), ("Nashik", "IN"), ("Gurugram", "IN"), ("Chicago", "US"),
                                        ("San Antonio", "US"), ("Seattle, WA", "US"), ("North Carolina", "US"), ("Berlin", "")])
def test_places(place, want):
    assert jobleads.country_from_location(place) == want


def test_summary_text_singular_forms(conn):
    r = jobleads.add_candidates(conn, [{"company": "Fruitbowl Digital", "country": "IN", "job_title": T}], "jooble")
    assert r["text"].startswith("1 job read: 0 new companies, 0 recruiters and 1 agency left out")
    r = jobleads.add_candidates(conn, [{"company": "Solo Brand", "country": "IN", "job_title": T}], "jooble")
    assert r["text"].startswith("1 job read: 1 new company,")


# ---------------------------------------------------------------------------------------------- set aside
def _jl(conn, name, title="Shopify Developer", stage="ready", source="jobs", extra=None, email="hi@brand.example"):
    lead = {"source": source, "name": name, "category": "", "city": "Pune", "website": "https://brand.example",
            "host": "brand.example", "phone_raw": "", "phone_e164": "", "phone_type": "", "email": email,
            "findings": None, "language": "", "stage": stage, "pitch": "hiring", "country": "IN",
            "extra": {"job_title": title} if extra is None else extra}
    lead_id = importers._insert(conn, lead)
    conn.commit()
    return lead_id


def _msg(conn, lead_id, status):
    cur = conn.execute("INSERT INTO messages (lead_id, kind, channel, body, source, status, created_at) "
                       "VALUES (?, 'first', 'email', 'b', 'template', ?, ?)", (lead_id, status, "2026-11-28T10:00:00+05:30"))
    conn.commit()
    return cur.lastrowid


def test_flagged_leads_reasons_and_exclusions(conn):
    agency = _jl(conn, "Pixel Digital Pvt Ltd")
    recruiter = _jl(conn, "Acme HR Services")
    off = _jl(conn, "Nice Brand", title="Warehouse Driver")
    _jl(conn, "Good Brand")  # relevant: not flagged
    _jl(conn, "No Title Brand", extra={})  # no title: not flagged
    _jl(conn, "Bad Json Digital", extra=None)
    conn.execute("UPDATE leads SET extra = '{not json' WHERE name = 'Bad Json Digital'")
    _jl(conn, "Other Source Digital", source="maps")
    _jl(conn, "Contacted Digital", stage="contacted")
    _jl(conn, "Skipped Digital", stage="skipped")
    sent = _jl(conn, "Sent Digital")
    _msg(conn, sent, "sent")
    sending = _jl(conn, "Sending Digital")
    _msg(conn, sending, "sending")
    drafted = _jl(conn, "Draft Digital", stage="drafted")
    _msg(conn, drafted, "draft")
    got = {r["name"]: r for r in jobleads.flagged_leads(conn)}
    assert set(got) == {"Pixel Digital Pvt Ltd", "Acme HR Services", "Nice Brand", "Bad Json Digital", "Draft Digital"}
    assert got["Pixel Digital Pvt Ltd"]["why"] == "agency" and got["Pixel Digital Pvt Ltd"]["lead_id"] == agency
    assert got["Acme HR Services"]["why"] == "recruiter" and got["Acme HR Services"]["lead_id"] == recruiter
    assert got["Nice Brand"]["why"] == "off_topic" and got["Nice Brand"]["job_title"] == "Warehouse Driver"
    assert got["Nice Brand"]["lead_id"] == off and got["Draft Digital"]["stage"] == "drafted"
    whys = [r["why"] for r in jobleads.flagged_leads(conn)]
    assert whys == sorted(whys)


def test_set_aside_skips_only_flagged_and_rejects_messages(conn):
    lead = _jl(conn, "Pixel Digital", stage="approved")
    approved, draft = _msg(conn, lead, "approved"), _msg(conn, lead, "draft")
    off = _jl(conn, "Nice Brand", title="Warehouse Driver")
    good = _jl(conn, "Good Brand")
    out = jobleads.set_aside(conn, [lead, off, good, 99999])
    assert out == {"skipped": 2, "ignored": 2}
    row = store.get_lead(conn, lead)
    assert row["stage"] == "skipped" and row["skip_reason"] == "set aside: looks like an agency"
    for mid in (approved, draft):
        m = conn.execute("SELECT status, detail FROM messages WHERE id = ?", (mid,)).fetchone()
        assert m["status"] == "rejected" and m["detail"] == "lead set aside (agency)"
    assert store.get_lead(conn, off)["skip_reason"] == "set aside: job is not e-commerce work"
    assert store.get_lead(conn, good)["stage"] == "ready"


def test_set_aside_empty_or_missing_list_touches_nothing(conn):
    lead = _jl(conn, "Pixel Digital")
    assert jobleads.set_aside(conn, []) == {"skipped": 0, "ignored": 0}
    assert jobleads.set_aside(conn, None) == {"skipped": 0, "ignored": 0}
    assert store.get_lead(conn, lead)["stage"] == "ready"


def test_set_aside_never_touches_a_lead_with_a_sent_message(conn):
    lead = _jl(conn, "Pixel Digital")
    _msg(conn, lead, "sent")
    assert jobleads.set_aside(conn, [lead]) == {"skipped": 0, "ignored": 1}
    assert store.get_lead(conn, lead)["stage"] == "ready"


# ---- default_http_get must never reach this PC or its network
def _addr_info(ip):
    import socket
    fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return lambda *a, **k: [(fam, socket.SOCK_STREAM, 6, "", (ip, 80))]


@pytest.mark.parametrize("url,ip", [("http://192.168.1.1/", "192.168.1.1"), ("http://127.0.0.1/", "127.0.0.1"),
                                    ("http://localhost/", "127.0.0.1"), ("http://[::1]/", "::1"),
                                    ("http://10.0.0.5/x", "10.0.0.5"), ("http://169.254.169.254/", "169.254.169.254"),
                                    ("ftp://example.com/", "93.184.216.34"), ("file:///c:/x", "93.184.216.34")])
def test_http_get_refuses_local_hosts(monkeypatch, url, ip):
    import urllib.request
    monkeypatch.setattr(jobleads.socket, "getaddrinfo", _addr_info(ip))
    called = []
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", lambda *a, **k: called.append(1))
    assert jobleads.default_http_get(url) == (0, url, "")
    assert not called


def test_http_get_refuses_any_private_address_and_redirect(monkeypatch):
    import socket
    import urllib.error
    import urllib.request
    mixed = lambda *a, **k: [(socket.AF_INET, 1, 6, "", ("93.184.216.34", 80)), (socket.AF_INET, 1, 6, "", ("10.0.0.1", 80))]
    monkeypatch.setattr(jobleads.socket, "getaddrinfo", mixed)
    assert jobleads._public_url("http://example.com/") is False
    # a public host is fine, but its redirect to 127.0.0.1 is refused
    def resolve(host, *a, **k):
        return _addr_info("127.0.0.1" if host == "127.0.0.1" else "93.184.216.34")()
    monkeypatch.setattr(jobleads.socket, "getaddrinfo", resolve)
    assert jobleads._public_url("https://example.com/")
    req = urllib.request.Request("https://example.com/")
    with pytest.raises(urllib.error.URLError):
        jobleads._PublicRedirects().redirect_request(req, None, 302, "Found", {}, "http://127.0.0.1/admin")
    assert jobleads._PublicRedirects().redirect_request(req, None, 302, "Found", {}, "https://example.org/x") is not None


@pytest.mark.parametrize("ip", ["100.64.1.1", "2002:7f00:1::1", "::ffff:127.0.0.1", "0.0.0.0", "224.0.0.1"])
def test_http_get_refuses_special_ranges(monkeypatch, ip):
    monkeypatch.setattr(jobleads.socket, "getaddrinfo", _addr_info(ip))
    assert jobleads._public_url("http://example.com/") is False


def test_http_get_relative_redirect_is_checked_against_the_same_host(monkeypatch):
    import urllib.request
    monkeypatch.setattr(jobleads.socket, "getaddrinfo", _addr_info("93.184.216.34"))
    import email.message
    import io
    req = urllib.request.Request("https://example.com/a")
    req.timeout = 10
    handler, opened = jobleads._PublicRedirects(), []

    class Parent:
        def open(self, r, timeout=None):
            opened.append(r.full_url)
            return "ok"

    handler.parent = Parent()
    hdrs = email.message.Message()
    hdrs["Location"] = "/b"  # urllib joins a relative Location before redirect_request sees it
    assert handler.http_error_302(req, io.BytesIO(b""), 302, "Found", hdrs) == "ok"
    assert opened == ["https://example.com/b"]


# ---- Maps phone fallback (E-commerce section, Part 1) -----------------------------------------------------------
def _site_without_email_web():
    return Web({"https://mamaearth.in": HOME_NO_EMAIL})


HOME_NO_EMAIL = "<html><head><title>Mamaearth</title></head><body><h1>Mamaearth</h1>" + "x " * 200 + "</body></html>"


def test_phone_only_when_site_has_no_email_and_maps_lists_phone(conn):
    cid = _add(conn, "Mamaearth")
    maps = lambda *a: {"name": "Mamaearth", "website": "", "phone": "+91 98765 43210", "maps_url": "m", "address": ""}  # noqa: E731
    settings = {"jobs": {**SETTINGS["jobs"], "maps_gap_seconds": 0}}
    res = process(conn, settings, dns_ok=lambda d: d == "mamaearth.in", maps=maps, http_get=_site_without_email_web(), mx=MX_OK)
    r = _row(conn, cid)
    assert r["status"] == "ready" and r["reason"] == "phone only (WhatsApp)" and r["email"] == ""
    assert res["phone_only"] == 1 and res["ready"] == 1 and maps_used_today(conn) == 1
    assert import_ready(conn)["imported"] == 1
    lead = conn.execute("SELECT * FROM leads WHERE source='jobs'").fetchone()
    assert lead["phone_e164"] == "+919876543210" and lead["email"] == ""


def test_no_phone_fallback_without_maps_or_when_cap_reached(conn):
    cid = _add(conn, "Mamaearth")
    process(conn, SETTINGS, dns_ok=lambda d: d == "mamaearth.in", http_get=_site_without_email_web(), mx=MX_OK)
    assert _row(conn, cid)["status"] == "no_email"
    capped = {"jobs": {**SETTINGS["jobs"], "maps_daily_cap": 0}}
    calls = []
    conn.execute("UPDATE job_candidates SET status='new' WHERE id=?", (cid,))
    conn.commit()
    process(conn, capped, dns_ok=lambda d: d == "mamaearth.in", maps=lambda *a: calls.append(a),
            http_get=_site_without_email_web(), mx=MX_OK)
    assert calls == [] and _row(conn, cid)["status"] == "no_email"


def test_maps_phone_of_a_different_company_is_not_used(conn):
    cid = _add(conn, "Mamaearth")
    maps = lambda *a: {"name": "Totally Other Shop", "website": "", "phone": "+91 98765 43210", "maps_url": "m", "address": ""}  # noqa: E731
    process(conn, {"jobs": {**SETTINGS["jobs"], "maps_gap_seconds": 0}}, dns_ok=lambda d: d == "mamaearth.in", maps=maps,
            http_get=_site_without_email_web(), mx=MX_OK)
    assert _row(conn, cid)["status"] == "no_email"


def test_email_found_keeps_old_behaviour_and_no_extra_maps_lookup(conn):
    cid = _add(conn, "Mamaearth")
    calls = []
    web = Web({"https://mamaearth.in/contact-us": CONTACT, "https://mamaearth.in/robots.txt": (404, "", ""), "https://mamaearth.in": HOME})
    process(conn, SETTINGS, dns_ok=DNS_OK, maps=lambda *a: calls.append(a), http_get=web, mx=MX_OK)
    assert _row(conn, cid)["status"] == "ready" and calls == []
