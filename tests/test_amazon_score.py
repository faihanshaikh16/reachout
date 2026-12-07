"""Amazon scoring port: xlsx + csv reading, parity with tools/amazonleads, fit bands, skip list."""
import csv
import importlib.util
import sys
from pathlib import Path

import pytest

from reachout import amazon_score as az

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "h10_sample.csv"
AMAZONLEADS = Path(r"C:\Reachout\tools\amazonleads\amazonleads.py")


def _xlsx_from_csv(tmp_path):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    with open(FIXTURE, newline="", encoding="utf-8-sig") as fh:
        for row in csv.reader(fh):
            ws.append(row)
    p = tmp_path / "IN_AMAZON_blackBoxProducts_1_2026-12-05.xlsx"
    wb.save(p)
    return p


def L(**kw):
    base = dict(brand="B", asin="A", url="u", title="T" * 90, fulfillment="FBA", category="Cat", revenue=200000.0,
                trend=0.0, reviews=100.0, rating=4.5, seller="S", country="India", images=8.0, s2r=0.1)
    base.update(kw)
    return base


def test_xlsx_and_csv_give_same_rows(tmp_path):
    a = az.load_h10(FIXTURE)
    b = az.load_h10(_xlsx_from_csv(tmp_path))
    assert len(a) == len(b) == 24
    assert a == b


def test_header_matching_is_tolerant(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("brand , number of images,REVIEWS rating,title\nAcme,3,3.5,Short\n", encoding="utf-8")
    r = az.load_h10(p)[0]
    assert r["brand"] == "Acme" and r["images"] == 3 and r["rating"] == 3.5


def test_scoring_rules_and_finding_codes():
    assert az.score_listing(L())[0] == 0
    pts, f = az.score_listing(L(images=3.0, rating=3.5, reviews=41.0, trend=-30.0, title="x" * 58, fulfillment="FBM", s2r=2.0))
    assert pts == 3 + 2 + 2 + 1 + 1 + 1
    codes = [x["code"] for x in f]
    assert codes == ["few_images", "low_rating", "falling_sales", "short_title", "fbm", "few_reviews"]
    assert f[0]["value"] == 3 and f[1]["value"] == 3.5 and f[1]["extra"]["reviews"] == 41
    assert f[3]["value"] == 58 and f[3]["extra"]["title_len"] == 58 and f[2]["value"] == 30
    assert az.score_listing(L(images=5.0))[0] == 2 and az.score_listing(L(images=6.0))[0] == 0
    assert az.score_listing(L(trend=-20.0))[0] == 0 and az.score_listing(L(images=None, rating=None, trend=None, s2r=None))[0] == 0


def test_fit_bands():
    assert az.fit_band(99_999) == "too_small" and az.fit_band(100_000) == "good"
    assert az.fit_band(2_500_000) == "good" and az.fit_band(2_500_001) == "too_big"


def test_skip_list_and_generic_removed():
    rows = az.load_h10(FIXTURE)
    names = {b["brand"] for b in az.score_brands(rows, ("iScale",))}
    assert not names & {"iScale", "Generic", "N/A", "Amazon Basics"}
    assert "iScale" in {b["brand"] for b in az.score_brands(rows, ())}
    assert az.skip_reason("ISCALE", ("iScale",)) == "on the skip list"


def test_brand_dict_shape():
    bs = az.score_brands(az.load_h10(FIXTURE), ("iScale",))
    weak = next(b for b in bs if b["brand"] == "Weakco")
    assert weak["fit_band"] == "good" and weak["score"] == 9 and weak["monthly_revenue"] == 400000
    assert weak["sample_asin"] == "B0WEAK0001" and weak["product_url"].endswith("B0WEAK0001")
    assert {"brand_key", "country", "findings", "sample_title"} <= set(weak)
    by = {b["brand"]: b for b in bs}
    assert by["Tinyco"]["fit_band"] == "too_small" and by["Hugeco"]["fit_band"] == "too_big"
    assert by["Overseas Inc"]["overseas"] is True
    fits = [b["fit_band"] != "good" for b in bs]
    assert fits == sorted(fits)


@pytest.mark.skipif(not AMAZONLEADS.is_file(), reason="C:\\Reachout amazonleads not present")
def test_parity_with_amazonleads():
    saved_path, saved_mods = list(sys.path), set(sys.modules)
    try:
        spec = importlib.util.spec_from_file_location("amazonleads_ref", AMAZONLEADS)
        al = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(al)
        listings, _, _ = al.read_listings(FIXTURE, {"iscale"})
        ref = al.build_brands(listings)
    finally:
        sys.path[:] = saved_path
        for m in set(sys.modules) - saved_mods:
            if m.startswith("amazonleads"):
                del sys.modules[m]
    mine = az.score_brands(az.load_h10(FIXTURE), ("iScale",))
    label = {"good fit": "good", "too small": "too_small", "too big": "too_big"}
    assert [(b["brand"], b["score"], label[b["fit"]], b["revenue"]) for b in ref] == \
           [(b["brand"], b["score"], b["fit_band"], b["monthly_revenue"]) for b in mine]


# ------------------------------------------------------------------------------------------------ products per brand
def test_score_brands_keeps_every_listing_weakest_first():
    brands = {b["brand"]: b for b in az.score_brands(az.load_h10(FIXTURE), ("iScale",))}
    weak = brands["Weakco"]
    assert weak["asins"] == 2 and len(weak["listings"]) == 2
    first, second = weak["listings"]
    assert first["asin"] == "B0WEAK0001" and first["score"] >= second["score"]
    assert first["score"] == weak["score"] and first["findings"] == weak["findings"]
    assert {"asin", "title", "url", "revenue", "price", "rating", "reviews", "images", "fulfillment", "trend", "s2r",
            "score", "findings"} <= set(first)
    assert weak["seller"] == "Weak Traders" and weak["category"] == "Home & Kitchen"


def test_load_h10_reads_price():
    rows = {r["asin"]: r for r in az.load_h10(FIXTURE)}
    assert rows["B093WLW4R5"]["price"] == 1927
    assert rows["B0WEAK0001"]["price"] is None  # N/A


def test_listing_from_facts_missing_facts_make_no_finding():
    blank = az.listing_row(az.listing_from_facts())
    assert blank["findings"] == [] and blank["score"] == 0
    few = az.listing_row(az.listing_from_facts(images="3", rating="3.5", reviews="12", fulfillment="FBM", trend="-30",
                                               title="Short"))
    assert [f["code"] for f in few["findings"]] == ["few_images", "low_rating", "falling_sales", "short_title", "fbm"]
    assert few["score"] == 3 + 2 + 2 + 1 + 1
    assert az.listing_row(az.listing_from_facts(images="8", rating="4.6", fulfillment="FBA"))["findings"] == []
