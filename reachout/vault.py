"""Windows DPAPI wrapper (ctypes, no dependency) for secrets kept on disk.

Values are tied to the current Windows user. protect()/unprotect() work on text
("dpapi:" + base64); protect_bytes()/unprotect_bytes() on raw bytes.
"""
import base64
import sys

PREFIX = "dpapi:"
_ENTROPY = b"Reachout-vault-v1"
_UI_FORBIDDEN = 0x1


class VaultError(Exception):
    pass


def available() -> bool:
    return sys.platform == "win32"


def _call(data: bytes, encrypt: bool) -> bytes:
    if not available():
        raise VaultError("Windows data protection is not available here")
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_char))]

    def make(b: bytes):
        buf = ctypes.create_string_buffer(b, len(b)) if b else ctypes.create_string_buffer(1)
        return BLOB(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    fn = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    fn.restype = wintypes.BOOL
    blob_in, keep1 = make(data)
    ent, keep2 = make(_ENTROPY)
    blob_out = BLOB()
    if encrypt:
        ok = fn(ctypes.byref(blob_in), None, ctypes.byref(ent), None, None,
                _UI_FORBIDDEN, ctypes.byref(blob_out))
    else:
        ok = fn(ctypes.byref(blob_in), None, ctypes.byref(ent), None, None,
                _UI_FORBIDDEN, ctypes.byref(blob_out))
    if not ok:
        raise VaultError("Windows data protection failed (error %d)"
                         % ctypes.GetLastError())
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


def protect_bytes(data: bytes) -> bytes:
    return _call(bytes(data), True)


def unprotect_bytes(blob: bytes) -> bytes:
    return _call(bytes(blob), False)


def is_protected(value) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def protect(text: str) -> str:
    return PREFIX + base64.b64encode(protect_bytes(text.encode("utf-8"))).decode("ascii")


def unprotect(value: str) -> str:
    if not is_protected(value):
        return value
    try:
        raw = base64.b64decode(value[len(PREFIX):].encode("ascii"), validate=True)
    except Exception as e:
        raise VaultError("stored value is not valid") from e
    try:
        return unprotect_bytes(raw).decode("utf-8")
    except UnicodeDecodeError as e:
        raise VaultError("stored value is not valid") from e
