"""Excel for the Amazon sellers screen: export chosen brands, a blank template to fill, and the reader for a filled sheet.

Text cells are never formulas (a cell that starts with = + - @ is stored as plain text). No network, no opening of files
here (the server opens the finished file)."""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from reachout import amazon_score

MAX_SHEET_ROWS = 2000

TEMPLATE_HEADERS = ["Brand", "Email", "Phone", "Website", "Contact person", "Found via", "Note", "Amazon link", "ASIN",
                    "Product title", "Photos", "Rating", "Reviews", "FBA or FBM", "Sales trend 90 days %",
                    "Monthly revenue", "Country"]
# header (letters and numbers only, lower case) -> the field name used by ecomleads
_FIELDS = {"brand": "brand", "email": "email", "phone": "phone", "website": "website", "contactperson": "contact_name",
           "foundvia": "found_via", "note": "note", "amazonlink": "amazon_url", "asin": "asin",
           "producttitle": "title", "photos": "images", "rating": "rating", "reviews": "reviews",
           "fbaorfbm": "fulfillment", "salestrend90days": "trend", "monthlyrevenue": "monthly_revenue",
           "country": "country"}
_FIELD_ALIASES = {"brandname": "brand", "emailaddress": "email", "phonenumber": "phone", "whatsapp": "phone",
                  "contactname": "contact_name", "contact": "contact_name", "url": "amazon_url", "link": "amazon_url",
                  "title": "title", "images": "images", "numberofimages": "images", "fulfillment": "fulfillment",
                  "salestrend": "trend", "revenue": "monthly_revenue", "fba": "fulfillment",
                  "amazonurl": "amazon_url"}

HOW_TO_READ = [
    "Brands sheet: one row per brand. Fit and Score come from the same rules as the screen: score = points for the "
    "brand's weakest product (under 6 photos, rating under 4, sales down more than 20%, short title, shipped by the "
    "seller, few reviews for its sales). Higher = easier to pitch.",
    "Website, Email and Phone each have a 'source' column: Guessed from the brand name, Found on Google Maps, Found on "
    "the brand's website, or Typed by you.",
    "Reachout method says how the first message would go (email first, WhatsApp only when there is no email). "
    "Reachout reason lists the problems the message will mention. The offer is always a free 1-page listing audit.",
    "Products sheet: every product of the brand from the Helium 10 file, with its own problems (brands you added by "
    "hand have the one product you typed).",
    "Revenue is rupees per month. Sales trend is the change over the last 90 days in percent.",
]
TEMPLATE_HOW = [
    "Fill one row per brand. Only Brand is needed; leave a cell empty to leave that detail as it is.",
    "A brand already in Reachout: type its contact details (Email, Phone, Website, Contact person, Found via, Note). "
    "Found via can be LinkedIn, Instagram, Facebook, Website, Amazon, Call or Other.",
    "A brand that is not in Reachout yet: also fill what you saw on its Amazon listing (Photos, Rating, Reviews, "
    "Product title, FBA or FBM, Sales trend 90 days %, Monthly revenue). The free-audit message needs at least one "
    "problem, for example fewer than 6 photos, a rating under 4, a short title, FBM or falling sales.",
    "Phone: add the country code if the number is outside India. Country is a two-letter code (IN, US...); empty = IN.",
    "Every email is checked, and so is the Do-Not-Contact list. Rows that cannot be used are listed after the upload.",
]


def _text_cell(ws: Any, row: int, col: int, value: Any) -> Any:
    """Write a value; text is stored as text even when it starts with = + - @ (never a formula)."""
    cell = ws.cell(row=row, column=col, value=value)
    if isinstance(value, str):
        cell.data_type = "s"
    return cell


def _safe_url(url: str) -> str:
    return url if str(url or "").lower().startswith(("https://", "http://")) else ""


def read_sheet(path: Path) -> list[dict[str, str]]:
    """The rows of a filled template (.xlsx or .csv) with the field names ecomleads uses. ValueError when unusable."""
    if path.suffix.lower() not in (".xlsx", ".csv"):
        raise ValueError("The file must be .xlsx or .csv.")
    try:
        raw = amazon_score._raw_rows(path)
    except Exception as exc:  # noqa: BLE001 - a broken / wrong file is a plain message, never a crash
        raise ValueError("That file could not be read. Use the blank template and save it as .xlsx or .csv.") from exc
    if len(raw) > MAX_SHEET_ROWS:
        raise ValueError(f"The sheet has more than {MAX_SHEET_ROWS} rows. Split it into smaller files.")
    out = []
    for r in raw:
        row: dict[str, str] = {}
        for header, value in r.items():
            field = _FIELDS.get(header) or _FIELD_ALIASES.get(header)
            if field and field not in row:
                row[field] = value
        out.append(row)
    if raw and not any("brand" in r for r in out):
        raise ValueError("There is no Brand column in this file. Use the blank template.")
    if not raw:  # headers only, or an empty sheet: check the header exists at all
        raise ValueError("The file has no rows to read.")
    return out


def _stamp(now: datetime | None) -> str:
    return (now or datetime.now()).strftime("%Y-%m-%d_%H%M")


def _free_name(folder: Path, stem: str) -> Path:
    path = folder / f"{stem}.xlsx"
    n = 2
    while path.exists():
        path = folder / f"{stem}-{n}.xlsx"
        n += 1
    return path


def _style_header(ws: Any, widths: list[int]) -> None:
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    for c in ws[1]:
        c.font = Font(bold=True)
    ws.freeze_panes = "A2"
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w


def _how_sheet(wb: Any, lines: list[str]) -> None:
    from openpyxl.styles import Alignment

    ws = wb.create_sheet("How to read" if lines is HOW_TO_READ else "How to fill in")
    for i, line in enumerate(lines, 1):
        c = _text_cell(ws, i, 1, line)
        c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.column_dimensions["A"].width = 120


def write_template(folder: Path, now: datetime | None = None) -> Path:
    """A blank sheet with the template columns (Brands) and a short guide. Returns the file path."""
    import openpyxl

    folder.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Brands"
    for i, h in enumerate(TEMPLATE_HEADERS, 1):
        _text_cell(ws, 1, i, h)
    _style_header(ws, [22, 28, 18, 28, 20, 14, 30, 34, 14, 40, 8, 8, 9, 12, 14, 14, 9])
    _how_sheet(wb, TEMPLATE_HOW)
    path = _free_name(folder, "Reachout_Amazon_Template")
    wb.save(path)
    return path


_FIT = {"good": "Good fit", "too_small": "Too small", "too_big": "Too big"}
_SRC = {"guess": "Guessed from the brand name", "maps": "Found on Google Maps", "site": "Found on the brand's website",
        "manual": "Typed by you", "user": "Typed by you"}
_METHOD = {"email": "Email", "whatsapp": "WhatsApp", "none": "No contact yet"}
_STATUS = {"new": "Not checked yet", "website_needed": "Needs a website", "no_contact": "No contact found",
           "ready": "Ready", "imported": "Imported as a lead", "not_fit": "Not a fit", "skipped": "Skipped"}


def export_xlsx(conn: sqlite3.Connection, ids: list[int], folder: Path, now: datetime | None = None) -> tuple[Path, int]:
    """The chosen brands (Brands, Products, How to read sheets) saved into ``folder``. (path, number of brands).
    ValueError when none of the ids exist."""
    import openpyxl
    from openpyxl.styles import Alignment, Font

    from reachout import ecomleads

    clean = sorted({int(i) for i in ids if isinstance(i, int) and not isinstance(i, bool)})
    details = []
    for cid in clean:
        d = ecomleads.brand_detail(conn, cid)
        if d is not None:
            details.append(d)
    if not details:
        raise ValueError("None of those brands were found.")
    details.sort(key=lambda d: (-int(d["brand"]["score"]), d["brand"]["brand"].casefold()))
    folder.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Brands"
    heads = ["Brand", "Fit", "Score", "Revenue per month (Rs)", "Products", "Country", "Website", "Website source",
             "Email", "Email source", "Phone", "Phone source", "Contact person", "Found via", "Note",
             "Reachout method", "Reachout reason", "Status", "Lead stage", "Last message"]
    for i, h in enumerate(heads, 1):
        _text_cell(ws, 1, i, h)
    wp = wb.create_sheet("Products")
    pheads = ["Brand", "ASIN", "Title", "Amazon link", "Revenue per month (Rs)", "Price (Rs)", "Rating", "Reviews",
              "Photos", "FBA or FBM", "Sales trend 90 days %", "Problems"]
    for i, h in enumerate(pheads, 1):
        _text_cell(wp, 1, i, h)
    for d in details:
        b, c, r = d["brand"], d["contact"], d["reachout"]
        lead = d["lead"] or {}
        last = lead.get("last_message") or {}
        last_text = f"{last.get('kind', '')} {last.get('channel', '')} - {last.get('status', '')}".strip(" -") if last else ""
        vals = [b["brand"], _FIT.get(b["fit_band"], b["fit_band"]), int(b["score"]), round(float(b["monthly_revenue"] or 0)),
                int(b["asins"] or len(d["products"])), b["country"], c["website"]["value"],
                _SRC.get(c["website"]["source"], ""), c["email"]["value"], _SRC.get(c["email"]["source"], ""),
                c["phone"]["value"], _SRC.get(c["phone"]["source"], ""), c["contact_name"], c["found_via"], c["note"],
                _METHOD.get(r["method"], ""), "; ".join(r["reason_lines"]), _STATUS.get(b["status"], b["status"]),
                lead.get("stage", ""), last_text]
        row = ws.max_row + 1
        for i, v in enumerate(vals, 1):
            cell = _text_cell(ws, row, i, v)
            if i in (15, 17):
                cell.alignment = Alignment(wrap_text=True, vertical="top")
        for p in d["products"]:
            prow = wp.max_row + 1
            pv = [b["brand"], p["asin"], p["title"], "Open on Amazon" if _safe_url(p["url"]) else "",
                  round(float(p["revenue"] or 0)), p["price"], p["rating"], p["reviews"], p["images"],
                  p["fulfillment"], p["trend"], "; ".join(ecomleads.reason_lines(p["findings"]))]
            for i, v in enumerate(pv, 1):
                cell = _text_cell(wp, prow, i, v)
                if i == 4 and v:
                    cell.hyperlink = _safe_url(p["url"])
                    cell.font = Font(color="0563C1", underline="single")
                if i in (3, 12):
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
    _style_header(ws, [22, 11, 7, 16, 9, 9, 28, 24, 28, 24, 16, 24, 20, 12, 30, 14, 50, 18, 12, 24])
    _style_header(wp, [22, 13, 50, 16, 16, 10, 8, 9, 8, 11, 14, 50])
    _how_sheet(wb, HOW_TO_READ)
    path = _free_name(folder, f"Reachout_Amazon_Brands_{_stamp(now)}")
    wb.save(path)
    return path, len(details)
