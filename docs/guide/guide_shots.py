"""Seed a throwaway Reachout instance with fictional demo leads and take screenshots for the user guide.

Runs the server in-process (sender and drafter threads are NOT started, so nothing is ever sent).
usage: python -I guide_shots.py <data_dir> <shots_dir>
"""

import json
import os
import re
import sys
import threading
from datetime import timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

for p in (r"C:\build\work\wt-sitecheck\src", r"C:\build\work\wt-sitecheck\tools\sitecheck",
          r"C:\build\work\wt-sitecheck\tools\reachout"):
    sys.path.insert(0, p)

DATA, SHOTS = Path(sys.argv[1]), Path(sys.argv[2])
DATA.mkdir(parents=True, exist_ok=True)
SHOTS.mkdir(parents=True, exist_ok=True)
os.environ["REACHOUT_DATA_DIR"] = str(DATA)

from playwright.sync_api import sync_playwright  # noqa: E402
from sitecheck.messages import TITLES, owner_message  # noqa: E402
from sitecheck.models import FindingCode as FC  # noqa: E402

from reachout import store, wa_accounts, writer  # noqa: E402
from reachout.config import Settings, iso, now_ist  # noqa: E402
from reachout.importers import _insert  # noqa: E402
from reachout.sender import Sender  # noqa: E402
from reachout.server import App, Drafter, Handler  # noqa: E402

PORT = 8797
SENDER = {"name": "Rahul Desai", "business": "CareWeb Studio", "city": "Pune",
          "address": "Office 4, Example Lane, Pune 411001", "phone": "+91 90000 00000",
          "email": "hello@careweb.example", "website": "https://careweb.example"}
NOW = now_ist()


def finding(code: FC, severity: str, evidence: str = "", manual: bool = False) -> dict:
    return {"code": code.value, "severity": severity, "title": TITLES[code], "evidence": evidence,
            "owner_message": owner_message(code), "fix_hint": "", "needs_manual_check": manual}


store.init(DATA / "reachout.db")
conn = store.connect()


def add_lead(name: str, stage: str, *, category: str = "School", website: str = "", phone: str = "",
             ptype: str = "mobile", email: str = "", findings=None, language: str = "en", note: str = "",
             skip: str = "", priority: int = 2, wa_status: str = "", report: bool = False,
             legacy: str = "", source: str = "sitecheck") -> dict:
    digits = "".join(ch for ch in phone if ch.isdigit())
    host = website.split("//", 1)[-1].split("/", 1)[0].removeprefix("www.") if website else ""
    row = {"source": source, "name": name, "category": category, "city": "Pune", "website": website, "host": host,
           "phone_raw": phone, "phone_e164": f"+{digits}" if digits else "", "phone_type": ptype if phone else "",
           "email": email, "findings": findings, "priority": priority, "language": language,
           "language_note": note, "stage": stage, "skip_reason": skip, "wa_status": wa_status,
           "legacy_findings": legacy, "report_path": str(DATA / "demo-report.html") if report else ""}
    row["id"] = _insert(conn, row)
    conn.commit()
    return row


def add_msg(lead: dict, channel: str, status: str, core_en: str, *, core_local: str = "", subject: str = "",
            angle: str = "", source: str = "gemini", kind: str = "first", days_ago: float | None = None,
            detail: str = "", guard: str = "", code: str = "") -> None:
    language = lead["language"] if core_local else "en"
    subj, body = writer.assemble(lead, channel, language, core_en, core_local, subject, SENDER)
    when = iso(NOW - timedelta(days=days_ago)) if days_ago is not None else None
    conn.execute(
        "INSERT INTO messages (lead_id, kind, channel, language, angle, finding_code, subject, body, core, source, "
        "model, guard_notes, status, detail, created_at, approved_at, sending_at, sent_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (lead["id"], kind, channel, language, angle, code, subj, body, core_en, source,
         "gemini-3.5-flash-lite" if source == "gemini" else "", guard, status, detail, iso(NOW),
         when if status in ("approved", "sent", "check_manually") else None,
         when if status in ("sent", "check_manually") else None, when if status == "sent" else None),
    )
    conn.commit()


# ---------------------------------------------------------------------------------------------------- demo leads
(DATA / "demo-report.html").write_text("<html><body><h1>One-page website check (demo)</h1></body></html>",
                                       encoding="utf-8")

sunrise = add_lead("Sunrise English Medium School", "drafted", website="https://sunrise-school.example",
                   phone="+91 90000 00101", priority=1, report=True, note="0% Devanagari text, lang=en",
                   findings=[finding(FC.TLS_EXPIRING_SOON, "high", "certificate expires on 2026-11-20 (6 days)"),
                             finding(FC.EMAIL_NO_DMARC, "medium", "no _dmarc record")])
add_msg(sunrise, "whatsapp", "draft",
        "Your website's security certificate runs out in 6 days. After that, parents checking admissions will see a "
        "full-page browser warning before your site opens. Renewing it takes a few minutes. Shall I send you a free "
        "one-page note on it?", angle="customer_view", code="tls_expiring_soon",
        guard="guard: never claim anything about Google rankings / SEO")

gyan = add_lead("Gyan Deep Vidyalaya", "drafted", website="https://gyandeep-vidyalaya.example",
                phone="+91 90000 00102", language="mr", report=True,
                note="64% Devanagari text, lang=mr", findings=[finding(FC.NO_HTTPS_REDIRECT, "medium")])
add_msg(gyan, "whatsapp", "draft",
        "Your website first opens without the padlock, so parents checking admissions see 'Not secure' in the "
        "browser. It is a small setting to fix. Shall I send you a free one-page note on it?",
        core_local="तुमची वेबसाइट उघडताना आधी पॅडलॉकशिवाय उघडते, त्यामुळे प्रवेशाची माहिती पाहणाऱ्या पालकांना "
                   "ब्राउझरमध्ये 'Not secure' असे दिसते. ही एक छोटी सेटिंग आहे. याबद्दल मोफत एक-पानी माहिती पाठवू का?",
        angle="fact_first", code="no_https_redirect")

omsai = add_lead("Om Sai Driving School", "drafted", category="Driving school",
                 website="https://omsai-driving.example", email="info@omsai-driving.example", report=True,
                 findings=[finding(FC.EMAIL_NO_SPF, "medium", "no v=spf1 record"),
                           finding(FC.EMAIL_NO_DMARC, "medium", "no _dmarc record")])
add_msg(omsai, "email", "draft",
        "Your domain has no email protection records, so emails from your driving school can land in spam, and "
        "someone could send emails that look like they come from you. Setting this up usually takes about an hour. "
        "Would you like the free one-page report that explains it?",
        subject="Om Sai Driving School: your emails may be landing in spam", angle="quick_fix", code="email_no_spf")

steps = add_lead("Little Steps Preschool", "approved", category="Preschool", website="https://littlesteps.example",
                 phone="+91 90000 00104", report=True, findings=[finding(FC.CMS_OUTDATED, "medium", "WordPress 6.2")])
add_msg(steps, "whatsapp", "approved",
        "Your website runs on an older version of WordPress that no longer gets all its updates. I look after "
        "websites for schools here in Pune and can update it safely, with a backup first. Can I send you a free "
        "one-page note on what needs doing?", angle="local_helper", code="cms_outdated", days_ago=0.02)

bright = add_lead("Bright Minds Coaching Classes", "contacted", category="Coaching", phone="+91 90000 00105",
                  website="https://brightminds.example", findings=[finding(FC.NO_HTTPS, "high")])
add_msg(bright, "whatsapp", "sent",
        "Your website does not have the padlock at all, so browsers mark it 'Not secure' when parents open it. "
        "It is usually a quick fix. Shall I send you a free one-page note on it?",
        angle="fact_first", code="no_https", days_ago=4, detail="WhatsApp shows: msg-dblcheck")

shanti = add_lead("Shanti Dental Clinic", "check_manually", category="Dental clinic", phone="+91 90000 00106",
                  website="https://shantidental.example", findings=[finding(FC.TLS_EXPIRED, "high")])
add_msg(shanti, "whatsapp", "check_manually",
        "Your website's security certificate has expired, so browsers show patients a full-page warning before "
        "your site opens. Renewing it takes a few minutes. Shall I send you a free one-page note on it?",
        angle="quick_fix", code="tls_expired", days_ago=0.01,
        detail="still pending after 60 s (msg-time)")

green = add_lead("Green Valley International School", "interested", phone="+91 90000 00107",
                 website="https://greenvalley.example", findings=[finding(FC.NO_HTTPS_REDIRECT, "medium")])
add_msg(green, "whatsapp", "sent",
        "When parents open your website it first loads without the padlock, so the browser shows 'Not secure'. "
        "It is a small setting. Shall I send you a free one-page note on it?",
        angle="customer_view", code="no_https_redirect", days_ago=2, detail="WhatsApp shows: msg-dblcheck-ack")

# history for the "what is working" table and today's counters
history = [("Rainbow Kids Playschool", "not_interested", "fact_first", 3), ("Saraswati Vidya Mandir", "opted_out",
           "quick_fix", 5), ("Silver Oak Academy", "replied", "customer_view", 1), ("Lotus Public School",
           "contacted", "local_helper", 0.1), ("Sai Krupa Classes", "contacted", "fact_first", 0.05),
           ("Blue Bells Nursery", "contacted", "quick_fix", 0.03)]
for i, (name, stage, angle, days) in enumerate(history):
    row = add_lead(name, stage, phone=f"+91 90000 0012{i}", website=f"https://demo{i}.example",
                   findings=[finding(FC.NO_HTTPS_REDIRECT, "medium")])
    add_msg(row, "whatsapp", "sent", "Your website first opens without the padlock. Shall I send a free note?",
            angle=angle, code="no_https_redirect", days_ago=days, detail="WhatsApp shows: msg-check")

add_lead("Navjeevan Junior College", "skipped", phone="+91 90000 00108", skip="no website",
         source="legacy_xlsm", findings=None)
add_lead("Harmony Music Academy", "needs_scan", category="", website="https://harmonymusic.example",
         phone="+91 20 0000 0109", ptype="fixed_line", source="legacy_xlsm",
         legacy="Missing HSTS header; Missing clickjacking protection (X-Frame-Options)")

for minutes, level, text in [
    (95, "info", "imported sitecheck run C:\\sitecheck\\pune-schools: {'new': 9, 'updated': 2, 'unchanged': 0}"),
    (80, "info", "WhatsApp self-test: sent msg-dblcheck"),
    (60, "info", "whatsapp first to Blue Bells Nursery: sent (WhatsApp shows: msg-check)"),
    (35, "info", "whatsapp first to Sai Krupa Classes: sent (WhatsApp shows: msg-check)"),
    (15, "warn", "whatsapp first to Shanti Dental Clinic: check_manually (still pending after 60 s (msg-time))"),
    (5, "info", "message 4: approve"),
]:
    conn.execute("INSERT INTO log (at, level, msg) VALUES (?, ?, ?)",
                 (iso(NOW - timedelta(minutes=minutes)), level, text))
WA_ID = wa_accounts.add(conn, label="Main number", daily_max=50)  # one WhatsApp number: the Dashboard shows a 50-a-day cap
conn.execute("UPDATE wa_accounts SET paused_reason = '' WHERE id = ?", (WA_ID,))  # demo number counts as linked (demo DB only)
conn.commit()
conn.close()

# ---------------------------------------------------------------------------------------------------- server
settings = Settings(DATA / "settings.json")
SETUP = {"sender": {k: "" for k in SENDER} | {"city": "Pune"}, "gemini": {"api_key": ""}, "test_mode": True,
         "sending_enabled": False}
LIVE = {"sender": SENDER, "gemini": {"api_key": "demo-key-not-real-1234", "model": "gemini-3.5-flash-lite"},
        "smtp": {"host": "smtp.example-mail.in", "port": 465, "security": "ssl", "user": "hello@careweb.example",
                 "password": "demo-password", "from_email": "hello@careweb.example"},
        "test_mode": False, "sending_enabled": True, "test_phone": "+91 90000 00001",
        "test_email": "rahul.me@example.com"}
settings.update(SETUP)
sender = Sender(settings)  # thread NOT started: nothing can be sent
drafter = Drafter(settings)  # thread NOT started
_real_export = App.export_needs_scan


def _display_export(self, body):  # show the paths the owner really sees (data folder + C:\Reachout copy)
    result = _real_export(self, body)
    for key in ("path", "command", "then_import"):
        result[key] = result[key].replace(str(DATA), "%LOCALAPPDATA%\\Reachout")
    result["sitecheck_dir"] = "C:\\Reachout\\tools\\sitecheck"
    return result


App.export_needs_scan = _display_export
Handler.app = App(settings, sender, drafter, "demo-token", PORT)
server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{PORT}/"


def shot_clip(page, first: str, last: str, path: str) -> None:
    a = page.locator(first).first.bounding_box()
    b = page.locator(last).first.bounding_box()
    x0, y0 = min(a["x"], b["x"]) - 6, min(a["y"], b["y"]) - 6
    x1, y1 = max(a["x"] + a["width"], b["x"] + b["width"]) + 6, max(a["y"] + a["height"], b["y"] + b["height"]) + 6
    page.screenshot(path=path, clip={"x": max(0, x0), "y": max(0, y0), "width": x1 - x0, "height": y1 - y0})


def open_importer(page) -> None:  # the "Import leads" box starts closed when there are leads
    box = page.locator("details.importer")
    if not box.evaluate("e => e.open"):
        box.locator("summary").click()
        page.wait_for_timeout(400)


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    ctx = browser.new_context(viewport={"width": 920, "height": 1100}, device_scale_factor=2, color_scheme="light")
    page = ctx.new_page()
    page.goto(URL)
    page.wait_for_timeout(1500)
    page.locator("header").screenshot(path=str(SHOTS / "header-setup.png"))

    settings.update(LIVE)
    with sender.lock:
        sender.state.update({"wa": "ready", "awake": True,
                             "wa_accounts": {str(WA_ID): {"wa": "ready", "detail": ""}},
                             "next_due": {"whatsapp": iso(NOW + timedelta(minutes=11)), "email": ""},
                             "last_test": "WhatsApp test to your number: sent msg-dblcheck"})
    page.reload()
    page.wait_for_timeout(1800)
    page.locator("header").screenshot(path=str(SHOTS / "header-live.png"))
    # Reachout opens on the Dashboard: shoot its top part (switch, lanes, Needs you), then go to Leads for the rest
    page.click("nav button[data-tab='dashboard']")
    page.wait_for_timeout(800)
    shot_clip(page, ".dash-top", "section.needs", str(SHOTS / "dashboard.png"))
    page.click("nav button[data-tab='leads']")
    page.wait_for_timeout(1800)  # the card reveal animation (about 1 s) must finish before any card is shot
    page.screenshot(path=str(SHOTS / "leads-overview.png"))
    open_importer(page)
    shot_clip(page, "details.importer", ".searchrow", str(SHOTS / "leads-toolbar.png"))
    cards = {"card-draft-en.png": "Sunrise English Medium School", "card-draft-mr.png": "Gyan Deep Vidyalaya",
             "card-draft-email.png": "Om Sai Driving School", "card-check-manually.png": "Shanti Dental Clinic"}
    for file, name in cards.items():
        page.locator("article.card", has_text=name).first.screenshot(path=str(SHOTS / file))
    page.locator("button.stagepill").filter(has_text=re.compile(r"^All\b")).first.click()
    page.wait_for_timeout(600)
    for file, name in {"card-approved.png": "Little Steps Preschool",
                       "card-contacted.png": "Bright Minds Coaching Classes",
                       "card-needs-scan.png": "Harmony Music Academy",
                       "card-skipped.png": "Navjeevan Junior College"}.items():
        page.locator("article.card", has_text=name).first.screenshot(path=str(SHOTS / file))

    open_importer(page)
    page.get_by_role("button", name="Export leads that need a scan").click()
    page.wait_for_timeout(1500)
    page.locator(".exportbox").screenshot(path=str(SHOTS / "export-box.png"))
    page.get_by_role("button", name="Hide").click()

    # the Filters panel with one filter on (Website: No) and its chip and count line
    page.locator("button.filters-btn").click()
    page.wait_for_timeout(700)
    page.locator("#leads-filter-panel button[data-fkey='site'][data-fval='no']").click()
    page.wait_for_timeout(900)
    shot_clip(page, "#leads-filter-panel", "#leads-summary", str(SHOTS / "leads-filters.png"))
    page.locator("button.filters-btn").click()
    page.wait_for_timeout(500)

    page.click("nav button[data-tab='send']")
    page.wait_for_timeout(1200)
    page.locator("#tab-send").screenshot(path=str(SHOTS / "send-tab.png"))
    page.click("nav button[data-tab='followups']")
    page.wait_for_timeout(1500)
    page.locator("#tab-followups").screenshot(path=str(SHOTS / "followups-tab.png"))
    page.click("nav button[data-tab='settings']")
    page.wait_for_timeout(1500)
    sets = page.locator("#tab-settings fieldset")
    for i in range(sets.count()):
        sets.nth(i).screenshot(path=str(SHOTS / f"settings-{i + 1}.png"))
    page.locator("#tab-settings").screenshot(path=str(SHOTS / "settings-all.png"))

    # test-mode banner on the Send tab
    settings.update({"test_mode": True, "sending_enabled": False})
    with sender.lock:
        sender.state.update({"wa": "needs_login", "awake": False, "next_due": {"whatsapp": "", "email": ""},
                             "paused": {"whatsapp": "scan the QR code in the WhatsApp window", "email": ""}})
    page.reload()
    page.wait_for_timeout(1200)
    page.click("nav button[data-tab='send']")
    page.wait_for_timeout(1200)
    page.locator("#tab-send").screenshot(path=str(SHOTS / "send-tab-setup.png"))
    browser.close()

server.shutdown()
for f in sorted(SHOTS.glob("*.png")):
    print(f.name)
