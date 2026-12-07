"""settings.json keeps secrets DPAPI-protected on disk; callers still see plain values."""
import json

import pytest

from reachout import config, vault
from reachout.config import Settings

pytestmark = pytest.mark.skipif(not vault.available(), reason="Windows DPAPI only")

BAD = "dpapi:" + "QUJDREVGRw=="


def _plain_file(path, extra=None):
    data = {"gemini": {"api_key": "gem-KEY-111"}, "smtp": {"password": "smtp-PASS-222"},
            "jobs": {"adzuna_app_key": "adz-KEY-333", "keywords": ["shopify"], "alerts": {"app_password": "gmail-APP-444"}},
            "unsubscribe": {"key": "unsub-KEY-555", "test_token": "tok-666"}}
    if extra:
        data.update(extra)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_saved_file_has_no_plain_secret(tmp_path):
    p = tmp_path / "settings.json"
    s = Settings(p)
    s.update({"gemini": {"api_key": "gem-KEY-111"}, "custom": {"api_key": "cust-777"},
              "jobs": {"alerts": {"app_password": "gmail-APP-444"}, "keywords": ["abc"]}, "test_email": "a@b.com"})
    text = p.read_text(encoding="utf-8")
    for plain in ("gem-KEY-111", "cust-777", "gmail-APP-444"):
        assert plain not in text
    raw = json.loads(text)
    assert raw["gemini"]["api_key"].startswith("dpapi:") and raw["jobs"]["keywords"] == ["abc"]
    assert raw["test_email"] == "a@b.com"
    loaded = s.load()
    assert loaded["gemini"]["api_key"] == "gem-KEY-111" and loaded["custom"]["api_key"] == "cust-777"
    assert loaded["jobs"]["alerts"]["app_password"] == "gmail-APP-444"
    assert s.raw_secrets_plain() is False
    assert "gem-KEY-111" not in json.dumps(s.masked())


def test_first_load_migrates_plain_file(tmp_path):
    p = tmp_path / "settings.json"
    _plain_file(p)
    assert Settings(p).raw_secrets_plain() is True
    loaded = Settings(p).load()
    assert loaded["smtp"]["password"] == "smtp-PASS-222" and loaded["unsubscribe"]["test_token"] == "tok-666"
    text = p.read_text(encoding="utf-8")
    for plain in ("gem-KEY-111", "smtp-PASS-222", "adz-KEY-333", "gmail-APP-444", "unsub-KEY-555", "tok-666"):
        assert plain not in text
    assert Settings(p).load()["unsubscribe"]["key"] == "unsub-KEY-555"
    before = p.read_text(encoding="utf-8")
    Settings(p).load()
    assert p.read_text(encoding="utf-8") == before  # second start: no change


def test_empty_secret_stays_empty_and_env_override_wins(tmp_path, monkeypatch):
    p = tmp_path / "settings.json"
    s = Settings(p)
    s.update({"test_email": "x@y.com"})
    assert json.loads(p.read_text(encoding="utf-8"))["gemini"]["api_key"] == ""
    monkeypatch.setenv("GEMINI_API_KEY", "from-env")
    assert s.load()["gemini"]["api_key"] == "from-env"


def test_undecryptable_value_reads_empty_and_stays_on_disk(tmp_path):
    p = tmp_path / "settings.json"
    s = Settings(p)
    s.update({"gemini": {"api_key": "gem-KEY-111"}, "smtp": {"password": "smtp-PASS-222"}})
    raw = json.loads(p.read_text(encoding="utf-8"))
    raw["gemini"]["api_key"] = BAD
    p.write_text(json.dumps(raw), encoding="utf-8")
    s2 = Settings(p)
    loaded = s2.load()
    assert loaded["gemini"]["api_key"] == "" and loaded["smtp"]["password"] == "smtp-PASS-222"
    s2.update({"test_email": "q@r.com"})  # an unrelated save must not touch the unreadable blob
    assert json.loads(p.read_text(encoding="utf-8"))["gemini"]["api_key"] == BAD
    s2.update({"gemini": {"api_key": "new-key"}})  # typing it again replaces it
    assert Settings(p).load()["gemini"]["api_key"] == "new-key"


def test_undecryptable_unsubscribe_key_is_not_regenerated_on_disk(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"unsubscribe": {"key": BAD}}), encoding="utf-8")
    s = Settings(p)
    assert s.load()["unsubscribe"]["key"]  # a key in memory only
    assert json.loads(p.read_text(encoding="utf-8"))["unsubscribe"]["key"] == BAD


def test_backups_encryption_is_idempotent(tmp_path):
    b = tmp_path / "backups"
    b.mkdir()
    _plain_file(b / "settings-pre-x.json")
    _plain_file(b / "other-copy.json", {"sender": {}, "channels": {}, "caps": {}})
    (b / "notes.json").write_text(json.dumps({"hello": "gem-KEY-111"}), encoding="utf-8")
    (b / "broken-settings.json").write_text("{ nope", encoding="utf-8")
    (b / "x.db").write_bytes(b"data")
    assert config.encrypt_settings_backups(b) == 2
    for name in ("settings-pre-x.json", "other-copy.json"):
        t = (b / name).read_text(encoding="utf-8")
        assert "gem-KEY-111" not in t and "smtp-PASS-222" not in t and '"keywords"' in t
    assert "gem-KEY-111" in (b / "notes.json").read_text(encoding="utf-8")
    assert config.encrypt_settings_backups(b) == 0
    assert config.encrypt_settings_backups(tmp_path / "missing") == 0
