"""Maps lookup: name matching, parsing the child's JSON, errors, timeout kill, missing install (no network/browser)."""

import json
import sys
import time
from pathlib import Path

import pytest

from reachout import maps_lookup
from reachout.maps_lookup import MapsLookupError, lookup, name_matches


def test_name_matches_strips_company_words():
    assert name_matches("Bombay Shaving Company Pvt Ltd", "Bombay Shaving Company")
    assert name_matches("Allbirds, Inc.", "Allbirds")
    assert name_matches("Acme Technologies Private Limited", "Acme India")
    assert name_matches("Tata Consultancy Services", "Tata Consultancy Services Ltd.")


def test_name_matches_ampersand_vs_and():
    assert name_matches("Johnson & Johnson", "Johnson and Johnson")
    assert name_matches("Procter and Gamble", "Procter & Gamble India")


def test_name_matches_subset_either_way_and_mismatch():
    assert name_matches("The Souled Store", "The Souled Store - Phoenix Mall")
    assert not name_matches("Bombay Shaving Company", "Bombay Salon")
    assert not name_matches("Allbirds", "Adidas")
    assert not name_matches("", "Allbirds")
    assert not name_matches("Pvt Ltd", "Allbirds")


def _child(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "fake_child.py"
    script.write_text(body, encoding="utf-8")
    return script


def _install(tmp_path: Path) -> str:
    """A fake MapsScraper folder whose interpreter is this test's Python (copied launcher is not needed: patch)."""
    (tmp_path / "src" / "mapsscraper" / "basic").mkdir(parents=True)
    return str(tmp_path)


@pytest.fixture
def fake_python(monkeypatch):
    monkeypatch.setattr(maps_lookup, "_python_for", lambda _d: Path(sys.executable))


def _emit(obj) -> str:
    return "import json,sys\nprint('noise line')\nprint(json.dumps(%r))\n" % (obj,)


def test_lookup_returns_matching_place(tmp_path, fake_python):
    places = [
        {"name": "Bombay Salon", "website": "https://salon.example", "phone": "1", "maps_url": "m1", "address": "a1"},
        {"name": "Bombay Shaving Company", "website": "https://bombayshavingcompany.com", "phone": "+91 98 1",
         "maps_url": "m2", "address": "Andheri"},
    ]  # fmt: skip
    child = _child(tmp_path, _emit({"ok": True, "places": places}))
    got = lookup("Bombay Shaving Company Pvt Ltd", "Mumbai", "IN", mapsscraper_dir=str(tmp_path), child=child)
    assert got == places[1]


def test_lookup_single_result_is_returned_even_if_name_differs(tmp_path, fake_python):
    places = [{"name": "BSC Grooming", "website": "https://bsc.example", "phone": "", "maps_url": "m", "address": ""}]
    child = _child(tmp_path, _emit({"ok": True, "places": places}))
    got = lookup("Bombay Shaving Company", "Mumbai", "IN", mapsscraper_dir=str(tmp_path), child=child)
    assert got["website"] == "https://bsc.example"


def test_lookup_several_without_match_is_none(tmp_path, fake_python):
    places = [{"name": "Foo"}, {"name": "Bar"}]
    child = _child(tmp_path, _emit({"ok": True, "places": places}))
    assert lookup("Zed Corp", "X", "US", mapsscraper_dir=str(tmp_path), child=child) is None


def test_lookup_no_places_is_none(tmp_path, fake_python):
    child = _child(tmp_path, _emit({"ok": True, "places": []}))
    assert lookup("Zed Corp", "X", "US", mapsscraper_dir=str(tmp_path), child=child) is None


def test_child_receives_query_and_country(tmp_path, fake_python):
    body = (
        "import json,sys\na=sys.argv\n"
        "print(json.dumps({'ok':True,'places':[{'name':'Zed','website':a[a.index('--query')+1]"
        "+'|'+a[a.index('--gl')+1]}]}))\n"
    )
    child = _child(tmp_path, body)
    got = lookup("Zed", "Mumbai", "IN", mapsscraper_dir=str(tmp_path), child=child)
    assert got["website"] == "Zed Mumbai|in"


def test_error_json_raises_plain_message(tmp_path, fake_python):
    child = _child(tmp_path, _emit({"ok": False, "error": "Google asked for a check (captcha)."}))
    with pytest.raises(MapsLookupError, match="Google asked for a check"):
        lookup("Zed", "X", "US", mapsscraper_dir=str(tmp_path), child=child)


def test_no_json_output_raises(tmp_path, fake_python):
    child = _child(tmp_path, "print('Traceback boom')\n")
    with pytest.raises(MapsLookupError, match="no answer"):
        lookup("Zed", "X", "US", mapsscraper_dir=str(tmp_path), child=child)


def test_timeout_kills_child(tmp_path, fake_python):
    marker = tmp_path / "alive.txt"
    child = _child(tmp_path, f"import time\nopen(r'{marker}','w').write('x')\ntime.sleep(60)\n")
    t0 = time.monotonic()
    with pytest.raises(MapsLookupError, match="longer than 1 seconds"):
        lookup("Zed", "X", "US", mapsscraper_dir=str(tmp_path), timeout=1, child=child)
    assert time.monotonic() - t0 < 20


def test_should_stop_kills_child(tmp_path, fake_python):
    child = _child(tmp_path, "import time\ntime.sleep(60)\n")
    t0 = time.monotonic()
    with pytest.raises(MapsLookupError, match="stopped"):
        lookup("Zed", "X", "US", mapsscraper_dir=str(tmp_path), should_stop=lambda: True, child=child)
    assert time.monotonic() - t0 < 20


def test_missing_install_message(tmp_path):
    with pytest.raises(MapsLookupError) as exc:
        lookup("Zed", "X", "US", mapsscraper_dir=str(tmp_path / "nope"))
    assert "MapsScraper not found at" in str(exc.value)
    assert "change the folder in Settings" in str(exc.value)


def test_missing_venv_message(tmp_path):
    folder = _install(tmp_path)  # source present, no .venv
    with pytest.raises(MapsLookupError, match="MapsScraper not found at"):
        lookup("Zed", "X", "US", mapsscraper_dir=folder)


def test_blank_company_is_none(tmp_path):
    assert lookup("  ", "X", "US", mapsscraper_dir=str(tmp_path)) is None


def test_child_script_is_standalone():
    text = maps_lookup.CHILD.read_text(encoding="utf-8")
    assert "from reachout" not in text and "import reachout" not in text
    json.loads('{"x":1}')
