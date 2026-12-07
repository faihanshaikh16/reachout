"""Excel export, blank template, filled-sheet import (match / add / refuse), formula-safe cells."""
import csv
import json
from datetime import datetime
from pathlib import Path

import openpyxl
import pytest

from reachout import ecom_export, ecomleads, jobleads, store

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "h10_sample.csv"
MX = lambda d: d in ("weakco.in", "brandx.in", "goodco.in")  # noqa: E731


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / "r.db"
    store.init(path)
    c = store.connect(path)
    jobleads.ensure_schema(c)
    ecomleads.ensure_schema(c)
    ecomleads.score_file(c, FIXTURE, ecomleads.DEFAULT_SKIP)
    yield c
    c.close()


def _id(conn, brand):
    return int(conn.execute("SELECT id FROM ecom_candidates WHERE brand=?", (brand,)).fetchone()["id"])


def _sheet(tmp_path, rows, name="in.xlsx", headers=None):
    heads = headers or ecom_export.TEMPLATE_HEADERS
    if name.endswith(".csv"):
        p = tmp_path / name
        with open(p, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(heads)
            w.writerows(rows)
        return p
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(heads)
    for r in rows:
        ws.append(r)
    p = tmp_path / name
    wb.save(p)
    return p


def _row(**kw):
    out = dict.fromkeys(ecom_export.TEMPLATE_HEADERS, "")
    out.update(kw)
    return [out[h] for h in ecom_export.TEMPLATE_HEADERS]


def test_export_columns_and_products(conn, tmp_path):
    cid = _id(conn, "Weakco")
    ecomleads.set_contact(conn, cid, {"email": "a@weakco.in", "contact_name": "Asha", "found_via": "Call"}, mx=MX)
    path, count = ecom_export.export_xlsx(conn, [cid, _id(conn, "Goodco")], tmp_path / "Dl", now=datetime(2026, 12, 7, 9, 5))
    assert count == 2 and path.name == "Reachout_Amazon_Brands_2026-12-07_0905.xlsx"
    wb = openpyxl.load_workbook(path)
    assert wb.sheetnames == ["Brands", "Products", "How to read"]
    ws = wb["Brands"]
    head = [c.value for c in ws[1]]
    assert head[:6] == ["Brand", "Fit", "Score", "Revenue per month (Rs)", "Products", "Country"]
    assert {"Website source", "Email source", "Phone source", "Contact person", "Found via", "Reachout method",
            "Reachout reason", "Status", "Lead stage", "Last message"} <= set(head)
    rows = {r[0].value: {h: c.value for h, c in zip(head, r)} for r in ws.iter_rows(min_row=2)}
    w = rows["Weakco"]
    assert w["Email"] == "a@weakco.in" and w["Email source"] == "Typed by you" and w["Contact person"] == "Asha"
    assert w["Reachout method"] == "Email" and "photos" in w["Reachout reason"].lower() and w["Products"] == 2
    assert ws.freeze_panes == "A2" and ws["A1"].font.bold
    products = list(wb["Products"].iter_rows(min_row=2, values_only=True))
    assert len(products) == 2 + 1 and {p[0] for p in products} == {"Weakco", "Goodco"}


def test_export_same_minute_never_overwrites_and_unknown_ids_refused(conn, tmp_path):
    now = datetime(2026, 12, 7, 9, 5)
    a, _ = ecom_export.export_xlsx(conn, [_id(conn, "Weakco")], tmp_path, now=now)
    b, _ = ecom_export.export_xlsx(conn, [_id(conn, "Weakco")], tmp_path, now=now)
    assert a != b and a.exists() and b.exists()
    with pytest.raises(ValueError):
        ecom_export.export_xlsx(conn, [987654], tmp_path)


def test_export_cells_are_never_formulas(conn, tmp_path):
    cid = _id(conn, "Weakco")
    ecomleads.set_contact(conn, cid, {"contact_name": "=HYPERLINK(\"http://evil\")", "note": "+cmd|' /C calc'!A0"})
    path, _ = ecom_export.export_xlsx(conn, [cid], tmp_path)
    ws = openpyxl.load_workbook(path)["Brands"]
    head = [c.value for c in ws[1]]
    cell = ws.cell(row=2, column=head.index("Contact person") + 1)
    assert cell.data_type == "s" and cell.value.startswith("=HYPERLINK")
    note = ws.cell(row=2, column=head.index("Note") + 1)
    assert note.data_type == "s"


def test_template_round_trip(tmp_path):
    p = ecom_export.write_template(tmp_path)
    assert p.exists() and ecom_export.write_template(tmp_path) != p  # never overwrites
    wb = openpyxl.load_workbook(p)
    assert [c.value for c in wb["Brands"][1]] == ecom_export.TEMPLATE_HEADERS
    with pytest.raises(ValueError):
        ecom_export.read_sheet(p)  # blank: no rows
    wb["Brands"].append(_row(Brand="Weakco", Email="x@weakco.in", **{"Contact person": "Asha", "FBA or FBM": "FBM"}))
    filled = tmp_path / "filled.xlsx"
    wb.save(filled)
    rows = ecom_export.read_sheet(filled)
    assert rows == [{"brand": "Weakco", "email": "x@weakco.in", "contact_name": "Asha", "fulfillment": "FBM"}] or \
        rows[0]["brand"] == "Weakco" and rows[0]["contact_name"] == "Asha"


def test_read_sheet_loose_headers_csv_and_errors(tmp_path):
    p = _sheet(tmp_path, [["WeakCo", "a@weakco.in"]], "x.csv", headers=["BRAND", "e-mail"])
    assert ecom_export.read_sheet(p)[0]["brand"] == "WeakCo"
    nobrand = _sheet(tmp_path, [["a@weakco.in"]], "nb.xlsx", headers=["Email"])
    with pytest.raises(ValueError) as ei:
        ecom_export.read_sheet(nobrand)
    assert "Brand column" in str(ei.value)
    junk = tmp_path / "junk.xlsx"
    junk.write_bytes(b"not an excel file")
    with pytest.raises(ValueError):
        ecom_export.read_sheet(junk)
    with pytest.raises(ValueError):
        ecom_export.read_sheet(tmp_path / "x.txt")


def test_import_sheet_match_add_refuse(conn, tmp_path):
    store.add_dnc(conn, {"email": "stop@goodco.in"}, "asked")
    conn.commit()
    p = _sheet(tmp_path, [
        _row(Brand="weakco", Email="boss@weakco.in", **{"Contact person": "Boss", "Found via": "LinkedIn"}),  # match
        _row(Brand="BrandX", Photos=3, Rating="3.6", Email="hi@brandx.in", Phone="98765 43210"),                  # add
        _row(Brand="Goodco", Email="stop@goodco.in"),                                                              # DNC
        _row(Brand="Goodco", Email="a@nomail.example"),                                                            # MX
        _row(Brand="Goodco", Phone="12"),                                                                          # bad phone
        _row(Email="a@weakco.in"),                                                                                 # no brand
        _row(Brand="Unknownco", Email="a@weakco.in"),                                                              # unknown, no facts
        _row(Brand="Fineco", Photos=9, Rating=4.6, Email="a@weakco.in"),                                           # no problem
        _row(Brand="Goodco"),                                                                                      # nothing to save
    ])
    res = ecomleads.import_sheet(conn, p, mx=MX)
    assert res["updated"] == 1 and res["added"] == 1 and len(res["refused"]) == 7
    reasons = {r["row"]: r["reason"] for r in res["refused"]}
    assert "Do-Not-Contact" in reasons[4] and "cannot receive mail" in reasons[5] and "phone" in reasons[6]
    assert "No brand" in reasons[7] and "not in the list" in reasons[8] and "at least one problem" in reasons[9]
    assert "Nothing to save" in reasons[10]
    assert res["text"] == "1 updated, 1 added, 7 refused."
    w = conn.execute("SELECT * FROM ecom_candidates WHERE brand='Weakco'").fetchone()
    assert w["email"] == "boss@weakco.in" and w["found_via"] == "LinkedIn" and w["status"] == "ready"
    bx = conn.execute("SELECT * FROM ecom_candidates WHERE brand='BrandX'").fetchone()
    assert bx["added_by"] == "manual" and bx["phone_source"] == "manual" and bx["status"] == "ready"
    assert json.loads(bx["findings"])[0]["code"] == "few_images"
    assert conn.execute("SELECT COUNT(*) FROM ecom_candidates WHERE brand IN ('Unknownco','Fineco')").fetchone()[0] == 0


def test_import_sheet_csv_and_row_cap(conn, tmp_path, monkeypatch):
    p = _sheet(tmp_path, [_row(Brand="Weakco", Email="z@weakco.in")], "f.csv")
    assert ecomleads.import_sheet(conn, p, mx=MX)["updated"] == 1
    monkeypatch.setattr(ecom_export, "MAX_SHEET_ROWS", 1)
    big = _sheet(tmp_path, [_row(Brand="A"), _row(Brand="B")], "big.csv")
    with pytest.raises(ValueError) as ei:
        ecomleads.import_sheet(conn, big, mx=MX)
    assert "more than" in str(ei.value)
