"""Static checks of the page files (no browser): CSP-safe markup, no innerHTML, key labels, reduced motion."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "reachout" / "static"


def _read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_app_js_parses_with_node():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not on PATH")
    done = subprocess.run([node, "--check", str(STATIC / "app.js")], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_app_js_never_uses_html_injection():
    js = _read("app.js")
    for word in ("innerHTML", "insertAdjacentHTML", "outerHTML"):
        assert word not in js, word


def test_app_js_sets_no_style_attribute():
    # the page's CSP has style-src 'self': no style attribute, no style prop passed to el()
    js = _read("app.js")
    assert not re.search(r"""setAttribute\(\s*["']style["']""", js)
    assert not re.search(r"""\bel\([^;]*\{[^{}]*\bstyle\s*:""", js)
    assert not re.search(r"""["']style["']\s*:""", js)


def test_index_html_is_csp_safe():
    html = _read("index.html")
    assert "<style" not in html.lower()
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.I), "inline script"
    assert not re.search(r"\sstyle\s*=", html, re.I), "style attribute"


def test_css_respects_reduced_motion():
    assert "prefers-reduced-motion" in _read("app.css")


def test_app_js_has_the_leads_filter_labels():
    js = _read("app.js")
    for text in ("Filters", "Clear all", "Sort by", "Save as view", "WhatsApp + email", "Select all shown",
                 "Approve all shown", "Draft all ready", "reachout.leads.filters.v1", "reachout.leads.views.v1",
                 "Every import", "Both kinds of message", "All markets", "PIN code", "Min. reviews", "Scraper results",
                 "Export leads that need a scan", "No way to reach", "No leads match these filters."):
        assert text in js, text
    assert "byReviews" not in js


def test_app_js_has_the_dashboard_and_bounce_labels():
    js = _read("app.js")
    for text in ("Needs you", "How leads are split", "Last 7 days", "Email bounced", "Email works again", "Open Zoho Mail",
                 "Sending ON", "Draft all due follow-ups", "Check replies now", "email_bounced", "https://mail.zoho.in",
                 "Email is off: no Outreach mailbox yet", "renderDashboard", 'tab: "dashboard"'):
        assert text in js, text
    assert 'rel: "noopener noreferrer", text: "Open Zoho Mail"' in js
    assert "Switch a warmed-up mailbox: Send tab" in js
    assert "From 4 Dec" not in js
    assert "Follow-ups (" in js
    assert "No WhatsApp number yet" in js


def test_email_replies_settings_box_is_on_the_page():
    js = _read("app.js")
    for text in ("Email replies (one Gmail)", "Read email replies from this Gmail", "Test login",
                 "Check email replies now", "/api/email_replies/test", "/api/email_replies/check",
                 "myaccount.google.com/apppasswords", "Enable IMAP", "Same Gmail as Hiring brands",
                 "email_replies.on", "jobs.alerts.imap_user", "jobs.alerts.app_password", "Email reply,"):
        assert text in js, text


def test_security_box_is_on_the_page():
    js = _read("app.js")
    for text in ("Security", "/api/security", "/api/security/recovery_key", "Leads database encrypted",
                 "Passwords and keys encrypted", "Backups encrypted (", "Show recovery key", "Type SHOW to see it",
                 "Write this on paper or save it in your phone", "Hide", "Device encryption",
                 "may use it to improve its products", "sending mailbox AND to this Gmail"):
        assert text in js, text
    assert "sec-keybox" in _read("app.css")


def test_app_js_has_the_hiring_brands_source_filters():
    js = _read("app.js")
    for text in ("reachout.jobs.filters.v1", "Source scorecard", "API jobs", "Email alerts", "Seen by 2+", "Not a brand",
                 "Set aside selected", "Find email for selected", "Select all shown", "Other alert", "Not recorded",
                 "/api/jobs/bulk", "/api/jobs/scorecard", "not_brand_undo", "Job source", "Not a job lead",
                 "LinkedIn", "Careerjet", "Naukri", "Indeed", "Search company, job, place, email"):
        assert text in js, text
    assert "JOB_VIA" not in js
    assert "jobSource" in js and "l.job_source" in js
    # the leads advanced panel remembers the new key without touching the old storage key
    assert "reachout.leads.filters.v1" in js


def test_hiring_brands_review_fixes():
    js = _read("app.js")
    # a remembered Gmail only filters under "Email alerts"; switching group clears it; it is only restored with that group
    assert 'skip !== "group" && f.gmail && f.group === "email"' in js
    for g in ('""', '"api"', '"email"'):
        assert f'set({{ group: {g}, source: "", gmail: "" }})' in js
    assert 'if (f.group === "email" && typeof d.gmail === "string"' in js
    # no Skip button on a not-a-brand row (Undo is the way back); Not a brand / Undo honour changed = 0
    assert '!["skipped", "imported", "not_brand"].includes(c.status) ? button("Skip"' in js
    assert "if (!r.changed)" in js and "u.changed ?" in js


def test_ecommerce_tab_labels_and_storage_keys():
    js, html = _read("app.js"), _read("index.html")
    assert 'data-tab="jobs">E-commerce<' in html
    for pane in ("ecom-bar", "ecom-overview", "ecom-jobs", "ecom-amazon"):
        assert f'id="{pane}"' in html, pane
    for text in ("Overview", "Hiring brands", "Amazon sellers", "Score this file", "Select all shown", "Find contacts", "Not a fit",
                 "Import ready", "Skip list", "Save skip list", "Few photos", "Low rating", "Few reviews", "Short title",
                 "Seller-shipped (no Prime)", "Sales falling", "Amazon listing audit", "Good fit", "Too small", "Too big",
                 "Contact found", "Maps look-ups today", "Scorecard",
                 "reachout.ecom.filters.v1", "reachout.ecom.sub.v1", "reachout.segment.v1",
                 "/api/ecom", "/api/ecom/run", "/api/ecom/bulk", "/api/ecom/skip_list", "/api/ecom/overview",
                 "not_fit_undo", "E-com"):
        assert text in js, text
    assert "Hiring brands</button>" not in html


def test_segment_switch_is_on_the_four_views():
    js = _read("app.js")
    for text in ("Local businesses", "segSwitch()", "segUrl(", "segment=${state.segment}"):
        assert text in js, text
    # every list the switch filters goes through segUrl
    for endpoint in ('segUrl("/api/leads")', 'segUrl("/api/followups")', 'segUrl("/api/learning")'):
        assert endpoint in js, endpoint
    assert 'api("/api/leads")' not in js and 'api("/api/followups")' not in js and 'api("/api/learning")' not in js
    # the four views draw the switch; the dashboard redraw signature includes it
    assert js.count("segSwitch(),") >= 3 and "seg: state.segment" in js
    assert 'amazon_audit: "Amazon listing audit"' in js
