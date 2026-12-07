"""The one-page owner report, written for one lead only when it is needed (the lead replied or is interested).

Bulk scans run ``sitecheck scan`` (no reports); this module loads the lead's assessment from its scan folder and
calls sitecheck's ``write_reports`` for that single site with fixed wording (``mode=none``: no AI call) and a PDF.
"""

import dataclasses
from pathlib import Path
from typing import Any

REPORT_STAGES = ("replied", "interested")


class ReportError(Exception):
    """The report cannot be written for this lead (wrong stage, no scan, scan folder gone)."""


def _scan_dir(lead: dict[str, Any]) -> Path | None:
    if lead.get("scan_dir"):
        return Path(lead["scan_dir"])
    if lead.get("report_path"):  # leads imported before scan_dir existed: <scan>/reports/<slug>.html
        return Path(lead["report_path"]).parent.parent
    return None


def _logo() -> str:
    """The user's logo for the report's Contact box: ``logo.svg`` (or ``logo.png``) in the Reachout data folder."""
    from reachout.config import data_dir

    for name in ("logo.svg", "logo.png"):
        if (data_dir() / name).is_file():
            return str(data_dir() / name)
    return ""


def _config(sender: dict[str, str]) -> Any:
    import sitecheck
    from sitecheck.config import ReportMode, SenderInfo, load_config

    cfg = load_config(Path(sitecheck.__file__).resolve().parent.parent / "sitecheck.toml")
    if cfg.source is None:  # no sitecheck.toml: Reachout's own sender details instead of placeholders
        cfg = dataclasses.replace(cfg, sender=SenderInfo(
            business_name=sender.get("business") or "", contact_person=sender.get("name") or "",
            phone=sender.get("phone") or "", email=sender.get("email") or "", website=sender.get("website") or "",
            city=sender.get("city") or "", role=sender.get("role") or "", address=sender.get("address") or "",
            logo=_logo()))
    return dataclasses.replace(cfg, report=dataclasses.replace(cfg.report, mode=ReportMode.NONE))


# ----------------------------------------------------------------------------------------------------------------
# the "Listing mini-audit": the one-page report for a marketplace seller (pitch amazon_audit)
# ----------------------------------------------------------------------------------------------------------------
DEFAULT_CONTACT = {"name": "Faihan", "business": "YAE Digital", "phone": "84529 04511"}
FIX_LINES = {
    "few_images": "Add more photos: a clean main image, a lifestyle shot, close-ups and one image that explains size "
                  "or what is in the box.",
    "low_rating": "Read the recent low-star reviews, fix the product or the listing promise behind them, and reply "
                  "politely to those buyers.",
    "few_reviews": "Ask every buyer for a review through Amazon's own request button and make sure the product "
                   "arrives as described.",
    "short_title": "Lengthen the title: brand, product type, the main feature and size or pack, in plain words.",
    "fbm": "Offer Fulfilled by Amazon (or Easy Ship) so the listing can carry the Prime badge buyers look for.",
    "falling_sales": "Compare price, stock and ad spend over the last months to find what changed, then fix that first.",
}


def is_audit_lead(lead: dict[str, Any]) -> bool:
    from reachout.segment import AMAZON_CODE

    return (lead.get("pitch") == AMAZON_CODE) or (lead.get("source") in ("amazon", "flipkart", "meesho")
                                                   and lead.get("pitch") in ("", None, AMAZON_CODE))


def _audit_slug(lead: dict[str, Any]) -> str:
    import hashlib
    import re
    import unicodedata

    name = unicodedata.normalize("NFKD", str(lead.get("name") or "")).encode("ascii", "ignore").decode("ascii")
    stem = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-") or "brand"
    return f"{stem}-{hashlib.sha256(str(lead.get('id', '')).encode() + name.encode()).hexdigest()[:8]}"


def audit_rows(lead: dict[str, Any], max_n: int = 5) -> list[tuple[str, str]]:
    """[(what we saw, what to fix)] for the lead's findings (3-5 rows)."""
    from reachout import writer

    rows: list[tuple[str, str]] = []
    for f in writer.amazon_findings(lead):
        words = writer.finding_words([f], 1)
        fix = FIX_LINES.get(str(f.get("code") or ""))
        if words and fix:
            rows.append((words[0][0].upper() + words[0][1:], fix))
        if len(rows) >= max_n:
            break
    return rows


def render_audit_html(lead: dict[str, Any], sender: dict[str, str], *, logo_uri: str = "") -> str:
    """The self-contained one-page "Listing mini-audit" HTML. Every value is escaped."""
    import datetime as dt
    from html import escape as esc

    extra = lead.get("extra") if isinstance(lead.get("extra"), dict) else {}
    rows = audit_rows(lead)
    contact = {k: (sender.get(k) or v) for k, v in DEFAULT_CONTACT.items()}
    product = str(extra.get("product_url") or "")
    if not product.lower().startswith(("https://", "http://")):
        product = ""
    items = "\n".join(f'<tr><td class="saw">{esc(saw)}</td><td>{esc(fix)}</td></tr>' for saw, fix in rows)
    link = (f'<p class="link">Listing we looked at: <a href="{esc(product, quote=True)}">{esc(product)}</a></p>'
            if product else "")
    logo = f'<img class="logo" src="{esc(logo_uri, quote=True)}" alt="">' if logo_uri else ""
    marketplace = esc(str(extra.get("marketplace") or "Amazon").capitalize())
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Listing mini-audit - {esc(str(lead.get('name') or ''))}</title>
<style>
@page {{ size: A4; margin: 14mm; }}
body {{ font-family: Segoe UI, Arial, sans-serif; color: #1f2937; font-size: 14px; line-height: 1.45; margin: 0; }}
h1 {{ font-size: 22px; margin: 0 0 2px; }} h2 {{ font-size: 15px; margin: 18px 0 6px; }}
.sub {{ color: #6b7280; margin: 0 0 14px; }} .logo {{ height: 34px; float: right; }}
table {{ border-collapse: collapse; width: 100%; }} td {{ border: 1px solid #e5e7eb; padding: 8px 10px; vertical-align: top; }}
td.saw {{ width: 34%; font-weight: 600; background: #f9fafb; }}
.link {{ font-size: 12px; color: #4b5563; word-break: break-all; }}
.contact {{ margin-top: 18px; padding: 10px 12px; background: #f3f4f6; border-radius: 6px; }}
</style></head><body>
{logo}<h1>Listing mini-audit</h1>
<p class="sub">{esc(str(lead.get('name') or ''))} on {marketplace} &nbsp;|&nbsp; prepared {dt.date.today().isoformat()}</p>
<p>A quick look at your public listing, using only what any shopper can see. These are the things worth fixing first.</p>
<h2>What we saw and what to fix</h2>
<table>
{items}
</table>
{link}
<div class="contact"><strong>{esc(contact['business'])}</strong><br>Talk to {esc(contact['name'])}:
{esc(contact['phone'])}</div>
</body></html>
"""


def make_audit_report(lead: dict[str, Any], sender: dict[str, str], *, pdf: bool = True) -> Path:
    """Write the Listing mini-audit (HTML + PDF when a browser is available); returns the HTML path."""
    from reachout.config import data_dir

    if lead["stage"] not in REPORT_STAGES:
        raise ReportError("the one-page report is made once the lead has replied or is interested")
    if not audit_rows(lead):
        raise ReportError("no listing findings for this lead")
    logo_uri = ""
    if _logo():
        from sitecheck.report import _logo_data_uri

        logo_uri = _logo_data_uri(_logo())
    folder = data_dir() / "amazon_audits"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{_audit_slug(lead)}.html"
    text = render_audit_html(lead, sender, logo_uri=logo_uri)
    target.write_text(text, encoding="utf-8")
    pdf_target = target.with_suffix(".pdf")
    pdf_target.unlink(missing_ok=True)
    if pdf:
        from sitecheck.report import _PdfRenderer

        renderer = _PdfRenderer()
        try:
            if renderer.start() and not renderer.render(text, pdf_target):
                pdf_target.unlink(missing_ok=True)
        finally:
            renderer.close()
    return target


def make_report(lead: dict[str, Any], sender: dict[str, str], *, pdf: bool = True) -> Path:
    """Write the report (HTML + PDF when a browser is available) and return the HTML path. A marketplace seller
    (pitch amazon_audit) gets the Listing mini-audit; everyone else the sitecheck website report."""
    if is_audit_lead(lead):
        return make_audit_report(lead, sender, pdf=pdf)
    from sitecheck.export import read_assessments_jsonl
    from sitecheck.report import write_reports

    if lead["stage"] not in REPORT_STAGES:
        raise ReportError("the one-page report is made once the lead has replied or is interested")
    if not lead.get("findings"):
        raise ReportError("no website findings for this lead (no report for the no-website message)")
    scan = _scan_dir(lead)
    source = scan / "assessments.jsonl" if scan else None
    if source is None or not source.is_file():
        raise ReportError("the sitecheck scan folder of this lead is gone: export it for a scan again")
    found = [a for a in read_assessments_jsonl(source)
             if (lead.get("site_key") and a.site.site_key == lead["site_key"])
             or (not lead.get("site_key") and lead.get("host") and a.site.host.removeprefix("www.") == lead["host"])]
    if not found:
        raise ReportError("this lead is not in its sitecheck scan any more: export it for a scan again")
    paths = write_reports(found[:1], scan, config=_config(sender), mode="none", pdf=pdf)
    if not paths:
        raise ReportError("sitecheck found nothing to report for this website")
    return next(iter(paths.values()))
