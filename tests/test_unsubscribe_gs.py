"""The Apps Script template, filled in exactly the way unsubscribe.script_text fills it, run on node against a small
fake of Google's services (skipped when node is not installed)."""

import shutil
import subprocess
from pathlib import Path

import pytest

from reachout import unsubscribe

HERE = Path(__file__).parent
HARNESS = HERE / "unsub_gs_harness.js"
KEY = "k3y-Zx9_test"
HOSTILE = "Acme </script><b>\"Q\" & 'x' \u00e9"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def run_scenario(tmp_path: Path, scenario: str, business: str) -> str:
    cfg = {"unsubscribe": {"key": KEY}, "sender": {"business": business}}
    script = tmp_path / "filled.gs"
    script.write_text(unsubscribe.script_text(cfg), encoding="utf-8")
    result = subprocess.run(["node", str(HARNESS), str(script), scenario, KEY], capture_output=True, text=True,
                            timeout=60, encoding="utf-8")
    out = result.stdout + result.stderr
    assert result.returncode == 0 and "ALL OK" in result.stdout, out
    assert "FAIL" not in out
    return out


@needs_node
def test_main_page_key_codes_lock_and_one_click(tmp_path):
    out = run_scenario(tmp_path, "main", HOSTILE)
    for expected in ("hostile code refused", "business escaped", "viewport meta tag", "double click one row",
                     "post dup", "key ok, empty", "wrong key", "tab auto-created", "every lock is released"):
        assert expected in out


@needs_node
def test_blank_business_name(tmp_path):
    run_scenario(tmp_path, "blank", "")


@needs_node
def test_standalone_project_gets_a_clear_error(tmp_path):
    run_scenario(tmp_path, "nosheet", "Acme")


@needs_node
def test_tab_without_header_is_repaired(tmp_path):
    run_scenario(tmp_path, "header", "Acme")


@needs_node
def test_empty_tab_gets_header(tmp_path):
    run_scenario(tmp_path, "emptytab", "Acme")


def test_template_text_rules():
    text = unsubscribe.TEMPLATE.read_text(encoding="utf-8")
    assert text.lstrip().startswith("/** @OnlyCurrentDoc */")
    assert "__KEY__" in text and "__BUSINESS__" in text
    assert "getActiveSpreadsheet" in text
    filled = unsubscribe.script_text({"unsubscribe": {"key": KEY}, "sender": {"business": HOSTILE}})
    assert "__KEY__" not in filled and "__BUSINESS__" not in filled
    assert "</script><b>" not in filled
