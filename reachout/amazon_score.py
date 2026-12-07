"""Amazon seller scoring (ported from tools/amazonleads, same points and fit bands).

``load_h10`` reads a Helium 10 Black Box export (.xlsx or .csv); ``score_brands`` groups the listings by brand and
scores each brand by its weakest listing. No network, no database.
"""
from __future__ import annotations

import csv
import math
import re
from pathlib import Path
from typing import Any

FIT_MIN, FIT_MAX = 100_000, 2_500_000  # revenue per month in rupees: 1 L to 25 L
GOOD, SMALL, BIG = "good", "too_small", "too_big"
_GENERIC = ("generic", "unbranded", "unknown")


def parse_num(value: Any) -> float | None:
    """'1,234.5' -> 1234.5; blank / N/A / junk -> None."""
    text = re.sub(r"[,\s%₹$]", "", str(value if value is not None else "")).strip()
    if not text or text.upper() in ("N/A", "NA", "NONE", "-", "--"):
        return None
    try:
        num = float(text)
    except ValueError:
        return None
    return num if math.isfinite(num) else None


def _is_na(text: str) -> bool:
    return text.strip().upper() in ("", "N/A", "NA", "NONE", "-")


def _norm(header: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(header or "").casefold())


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _raw_rows(path: Path) -> list[dict[str, str]]:
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        import openpyxl

        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            ws = wb.active
            it = ws.iter_rows(values_only=True)
            header = [_norm(h) for h in next(it, ())]
            return [{h: _cell(v) for h, v in zip(header, row) if h} for row in it if any(v is not None for v in row)]
        finally:
            wb.close()
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        reader = csv.reader(fh)
        header = [_norm(h) for h in next(reader, [])]
        return [{h: _cell(v) for h, v in zip(header, row) if h} for row in reader if any(c.strip() for c in row)]


def load_h10(path: str | Path) -> list[dict[str, Any]]:
    """Every row of the export as a listing dict (columns found by name, case / punctuation ignored)."""
    out = []
    for raw in _raw_rows(Path(path)):
        def get(*names: str) -> str:
            for n in names:
                v = raw.get(_norm(n))
                if v is not None:
                    return v
            return ""

        asin_rev = parse_num(get("ASIN Revenue"))
        if asin_rev is None:
            asin_rev = parse_num(get("Parent Level Revenue"))
        seller_country = get("Seller Country/Region")
        seller = get("Seller")
        out.append({
            "brand": get("Brand"), "asin": get("ASIN"), "url": get("URL"), "title": get("Title"),
            "fulfillment": get("Fulfillment"), "category": get("Category"),
            "revenue": asin_rev or 0.0, "trend": parse_num(get("Sales Trend (90 days) (%)")),
            "reviews": parse_num(get("Review Count")), "rating": parse_num(get("Reviews Rating")),
            "seller": "" if _is_na(seller) else seller, "country": "" if _is_na(seller_country) else seller_country,
            "images": parse_num(get("Number of Images")), "s2r": parse_num(get("Sales to Reviews")),
            "price": parse_num(get("Price")),
        })
    return out


def skip_reason(brand: str, skip_brands: Any) -> str:
    """Why a row's brand is left out ('' = keep it)."""
    from reachout import jobleads

    skip = {str(b).strip().casefold() for b in (skip_brands or ()) if str(b).strip()}
    b = (brand or "").strip()
    if _is_na(b) or b.casefold() in _GENERIC:
        return "no real brand (blank / Generic / N/A)"
    if jobleads.is_amazon_itself(b) or b.casefold().startswith("amazon"):
        return "Amazon's own brand"
    if b.casefold() in skip:
        return "on the skip list"
    return ""


def score_listing(r: dict[str, Any]) -> tuple[int, list[dict[str, Any]]]:
    """(points, findings) for one listing, biggest points first (rule order inside equal points)."""
    items: list[tuple[int, dict[str, Any]]] = []
    n = r["images"]
    if n is not None and n < 6:
        items.append((3 if n < 4 else 2, {"code": "few_images", "value": int(n)}))
    if r["rating"] and r["rating"] < 4.0:
        items.append((2, {"code": "low_rating", "value": round(float(r["rating"]), 1),
                          "extra": {"reviews": int(r["reviews"]) if r["reviews"] is not None else None}}))
    if r["trend"] is not None and r["trend"] < -20:
        items.append((2, {"code": "falling_sales", "value": round(abs(float(r["trend"])))}))
    length = len(r["title"])
    if r["title"] and length < 80:
        items.append((1, {"code": "short_title", "value": length, "extra": {"title_len": length}}))
    ful = r["fulfillment"].strip().upper()
    if not _is_na(ful) and not ful.startswith(("FBA", "AMZ", "AMAZON")):
        items.append((1, {"code": "fbm", "value": 1}))
    if r["s2r"] is not None and r["s2r"] >= 1.0:
        items.append((1, {"code": "few_reviews", "value": r["s2r"],
                          "extra": {"reviews": int(r["reviews"]) if r["reviews"] is not None else None}}))
    items.sort(key=lambda x: -x[0])
    return sum(i[0] for i in items), [i[1] for i in items]


def listing_from_facts(*, asin: str = "", title: str = "", url: str = "", images: Any = None, rating: Any = None,
                       reviews: Any = None, fulfillment: str = "", trend: Any = None, revenue: Any = None,
                       price: Any = None, s2r: Any = None) -> dict[str, Any]:
    """A listing dict from facts typed by hand: anything not given stays None / blank, so it never makes a finding."""
    return {"asin": asin or "", "title": title or "", "url": url or "", "images": parse_num(images),
            "rating": parse_num(rating), "reviews": parse_num(reviews), "fulfillment": fulfillment or "",
            "trend": parse_num(trend), "revenue": parse_num(revenue) or 0.0, "price": parse_num(price),
            "s2r": parse_num(s2r)}


def listing_row(r: dict[str, Any]) -> dict[str, Any]:
    """One product as stored / shown: its facts plus its own score and findings."""
    points, findings = score_listing(r)
    return {"asin": r.get("asin") or "", "title": r.get("title") or "", "url": r.get("url") or "",
            "revenue": float(r.get("revenue") or 0.0), "price": r.get("price"), "rating": r.get("rating"),
            "reviews": r.get("reviews"), "images": r.get("images"), "fulfillment": r.get("fulfillment") or "",
            "trend": r.get("trend"), "s2r": r.get("s2r"), "score": points, "findings": findings}


def fit_band(revenue: float) -> str:
    return SMALL if revenue < FIT_MIN else BIG if revenue > FIT_MAX else GOOD


def score_brands(rows: list[dict[str, Any]], skip_brands: Any = ()) -> list[dict[str, Any]]:
    """One dict per brand (good fit first, then score, then revenue). Skipped / generic / Amazon brands are left out."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        if skip_reason(r["brand"], skip_brands):
            continue
        groups.setdefault(r["brand"].strip().casefold(), []).append(r)
    out = []
    for lst in groups.values():
        scored = [(score_listing(r), r) for r in lst]
        (points, findings), weakest = max(scored, key=lambda s: (s[0][0], s[1]["revenue"]))
        revenue = sum(r["revenue"] for r in lst)
        country = weakest["country"]
        out.append({
            "brand": weakest["brand"].strip(), "brand_key": weakest["brand"].strip().casefold(), "country": country,
            "overseas": bool(country) and country.strip().casefold() not in ("india", "in"),
            "score": points, "fit_band": fit_band(revenue), "findings": findings, "sample_asin": weakest["asin"],
            "sample_title": weakest["title"], "product_url": weakest["url"], "monthly_revenue": revenue,
            "asins": len(lst), "category": weakest["category"], "seller": weakest["seller"],
            "listings": sorted((listing_row(r) for r in lst), key=lambda x: (-x["score"], -x["revenue"])),
        })
    out.sort(key=lambda b: (b["fit_band"] != GOOD, -b["score"], -b["monthly_revenue"], b["brand"].casefold()))
    return out
