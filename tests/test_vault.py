"""vault.py: Windows DPAPI round trip (skipped off Windows)."""
import pytest

from reachout import vault

pytestmark = pytest.mark.skipif(not vault.available(), reason="Windows DPAPI only")


def test_text_round_trip_and_prefix():
    blob = vault.protect("s3cret pass é₹")
    assert blob.startswith("dpapi:") and "s3cret" not in blob
    assert vault.is_protected(blob) and not vault.is_protected("plain")
    assert vault.unprotect(blob) == "s3cret pass é₹"


def test_plain_value_passes_through():
    assert vault.unprotect("old plain value") == "old plain value"
    assert vault.unprotect("") == ""


def test_bytes_round_trip_and_not_plain():
    data = bytes(range(256)) * 3
    a = vault.protect_bytes(data)
    assert a != data and vault.unprotect_bytes(a) == data
    assert vault.unprotect_bytes(vault.protect_bytes(b"")) == b""


def test_bad_blob_raises_vault_error():
    with pytest.raises(vault.VaultError):
        vault.unprotect_bytes(b"not a dpapi blob")
    with pytest.raises(vault.VaultError):
        vault.unprotect("dpapi:@@@not base64@@@")
    with pytest.raises(vault.VaultError):
        vault.unprotect("dpapi:" + "QUJDRA==")


def test_other_entropy_blob_is_refused(monkeypatch):
    blob = vault.protect("x")
    monkeypatch.setattr(vault, "_ENTROPY", b"other")
    with pytest.raises(vault.VaultError):
        vault.unprotect(blob)
