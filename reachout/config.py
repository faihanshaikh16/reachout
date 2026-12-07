"""Settings (settings.json in the data folder), the data folder itself, and IST clock helpers.

Secrets (AI keys for Gemini, ChatGPT, Groq, OpenRouter, Mistral, Amazon Bedrock and a custom provider, plus the SMTP password) live in the same settings file under %LOCALAPPDATA%\\Reachout, are masked
whenever settings leave this module for the browser, and can be overridden by the environment variables
GEMINI_API_KEY / OPENAI_API_KEY / GROQ_API_KEY / OPENROUTER_API_KEY / MISTRAL_API_KEY / AWS_BEARER_TOKEN_BEDROCK /
REACHOUT_CUSTOM_AI_KEY / REACHOUT_SMTP_PASSWORD.
"""

import copy
import json
import logging
import os
import secrets
import threading
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Final

from . import vault

_log = logging.getLogger("reachout.config")

IST: Final = timezone(timedelta(hours=5, minutes=30), "IST")  # India has no DST; the venv has no tzdata

DEFAULTS: Final[dict[str, Any]] = {
    "sender": {"name": "", "business": "", "city": "Pune", "role": "", "address": "", "phone": "", "email": "",
               "website": "", "place_abroad": ""},  # place_abroad: place shown to leads outside India (empty = none)
    "gemini": {"api_key": "", "model": "gemini-3.5-flash-lite"},
    "openai": {"api_key": "", "model": "gpt-5-mini"},
    "groq": {"api_key": "", "model": "openai/gpt-oss-20b"},
    "openrouter": {"api_key": "", "model": "google/gemma-4-26b-a4b-it:free"},
    "mistral": {"api_key": "", "model": "mistral-small-latest"},
    "bedrock": {"api_key": "", "region": "us-east-1", "model": "amazon.nova-micro-v1:0"},
    "custom": {"api_key": "", "name": "", "base_url": "", "model": ""},
    # "alternate" | "<provider>_first" (gemini, chatgpt, groq, openrouter, mistral, bedrock, custom); models may be comma lists
    "ai": {"use": "alternate"},
    "smtp": {"host": "", "port": 465, "security": "ssl", "user": "", "password": "", "from_email": ""},
    "channels": {"whatsapp": True, "email": True, "prefer": "whatsapp", "email_personal_only": False,
                 "followup_other": True},
    "caps": {"whatsapp": 50, "email": 25},
    "min_gap_s": {"whatsapp": 120, "email": 180},
    "window": {"days": [0, 1, 2, 3, 4, 5], "start": "10:00", "end": "18:30"},
    "followup_days": {"whatsapp": 3, "email": 5},
    "test_mode": True,
    "test_phone": "",
    "test_email": "",
    "sending_enabled": False,
    "warmup": {"manual": True},  # mailboxes also warm up by mailing each other and the user's warm-up list
    "replies": {"auto": True, "every_min": 30},  # read WhatsApp replies from the chat list during the send window
    "email_replies": {"on": False},  # read email replies from the one Gmail named in jobs.alerts (Reply-To of outreach)
    "learning": {"on": True, "every_days": 7},  # new drafts learn from replies, edits, rejects; weekly lessons
    "jobs": {"adzuna_app_id": "", "adzuna_app_key": "", "countries": ["IN", "US"],
             "keywords": ["shopify", "ecommerce manager", "e-commerce executive", "marketplace manager",
                          "amazon seller central", "d2c growth"],
             "days": 14, "pages": 2, "maps_fallback": True, "maps_daily_cap": 40,
             "mapsscraper_dir": r"C:\MapsScraper",
             "jooble_key": "", "jooble_daily_cap": 90, "careerjet_key": "", "careerjet_daily_cap": 200,
             "alerts": {"on": False, "imap_host": "imap.gmail.com", "imap_port": 993, "imap_user": "",
                        "app_password": "", "folder": "INBOX", "days": 7, "ai_cap": 40,
                        "senders": ["jobalerts-noreply@linkedin.com", "jobs-listings@linkedin.com",
                                    "alert@indeed.com", "donotreply@jobalert.indeed.com",
                                    "naukrialerts@naukri.com", "jobs@naukri.com"]},
             # extra Gmails #2-#10 for job alerts (host / folder / days / senders come from "alerts")
             **{f"alerts_{n}": {"on": False, "imap_user": "", "app_password": ""} for n in range(2, 11)}},  # hiring brands finder (Adzuna job search)
    # clickable unsubscribe link (Google Apps Script web page): url = the pasted Web app URL, key = our own secret for
    # reading the list, verified_url = the url that passed a test (the link is only used then), test_token = the code
    # in the "Send test email" link
    "unsubscribe": {"url": "", "key": "", "verified_url": "", "every_min": 30, "test_token": ""},
    "ecom": {"skip_brands": ["Pesco", "iScale", "Tynor"]},  # Amazon sellers never pitched (same as ecomleads.DEFAULT_SKIP)
    "wa_browser": "chrome",
    "scraper": {"folder": r"C:\GosomKit\data", "url": "http://127.0.0.1:8080"},  # the local Maps scraper's results
}
SECRETS: Final = (("gemini", "api_key"), ("openai", "api_key"), ("groq", "api_key"), ("openrouter", "api_key"),
                  ("mistral", "api_key"), ("bedrock", "api_key"), ("custom", "api_key"), ("smtp", "password"),
                  ("jobs", "adzuna_app_key"), ("jobs", "jooble_key"), ("jobs", "careerjet_key"),
                  ("jobs", "alerts", "app_password"), ("jobs", "careerjet_affid"), ("unsubscribe", "key"),
                  ("unsubscribe", "test_token"),
                  *(("jobs", f"alerts_{n}", "app_password") for n in range(2, 11)))  # a path of 2 or 3 names; stored DPAPI-protected on disk (vault.py)
_ENV: Final = {("gemini", "api_key"): "GEMINI_API_KEY", ("openai", "api_key"): "OPENAI_API_KEY",
              ("groq", "api_key"): "GROQ_API_KEY", ("openrouter", "api_key"): "OPENROUTER_API_KEY",
              ("mistral", "api_key"): "MISTRAL_API_KEY", ("bedrock", "api_key"): "AWS_BEARER_TOKEN_BEDROCK",
              ("custom", "api_key"): "REACHOUT_CUSTOM_AI_KEY", ("smtp", "password"): "REACHOUT_SMTP_PASSWORD",
              ("jobs", "adzuna_app_key"): "ADZUNA_APP_KEY"}
MASK: Final = "••••"


def alert_accounts(jobs: dict[str, Any]) -> list[dict[str, str]]:
    """Gmails for job alerts: Gmail #1 (``alerts``) if address and password are set, then each extra slot
    (``alerts_2`` ... ``alerts_10``) that is on and has both."""
    jobs = jobs or {}
    out = []
    first = jobs.get("alerts") or {}
    if str(first.get("imap_user") or "").strip() and str(first.get("app_password") or "").strip():
        out.append({"user": str(first["imap_user"]).strip(), "password": str(first["app_password"])})
    for n in range(2, 11):
        slot = jobs.get(f"alerts_{n}") or {}
        user, pw = str(slot.get("imap_user") or "").strip(), str(slot.get("app_password") or "")
        if slot.get("on") and user and pw.strip():
            out.append({"user": user, "password": pw})
    return out


def data_dir() -> Path:
    """%LOCALAPPDATA%\\Reachout (REACHOUT_DATA_DIR overrides it, e.g. for a throwaway test folder)."""
    override = os.environ.get("REACHOUT_DATA_DIR")
    base = Path(override) if override else Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Reachout"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _holder(data: dict[str, Any], path: tuple[str, ...]) -> dict[str, Any] | None:
    """The dict that holds the secret named by ``path`` (None when a level is missing or not an object)."""
    node: Any = data
    for name in path[:-1]:
        node = node.get(name) if isinstance(node, dict) else None
    return node if isinstance(node, dict) else None


def _get(data: dict[str, Any], path: tuple[str, ...]) -> Any:
    holder = _holder(data, path)
    return holder.get(path[-1]) if holder is not None else None


def _plain_on_disk(data: dict[str, Any]) -> bool:
    """True when some secret in the raw settings is still stored as readable text."""
    for path in SECRETS:
        value = _get(data, path)
        if isinstance(value, str) and value.strip() and not vault.is_protected(value):
            return True
    return False


def _wrap_secrets(data: dict[str, Any]) -> bool:
    """Protect every plain non-empty secret in ``data`` in place (already protected values are left alone, so a value
    that cannot be decrypted here is never changed). Returns True when something changed. Without DPAPI (not
    Windows) nothing is changed."""
    if not vault.available():
        return False
    changed = False
    for path in SECRETS:
        holder = _holder(data, path)
        if holder is None:
            continue
        value = holder.get(path[-1])
        if isinstance(value, str) and value.strip() and not vault.is_protected(value):
            try:
                holder[path[-1]] = vault.protect(value)
                changed = True
            except vault.VaultError as exc:
                _log.warning("could not protect %s in settings (%s): kept as it was", ".".join(path), exc)
    return changed


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def encrypt_settings_backups(folder: Path) -> int:
    """Protect the secrets inside every settings copy in ``folder`` (the backups folder). Idempotent; returns how many
    files changed. A file that is not valid JSON, not an object, or does not look like settings is left alone."""
    changed_files = 0
    if not vault.available():
        return 0
    try:
        files = sorted(Path(folder).glob("*.json"))
    except OSError:
        return 0
    for file in files:
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        looks_like_settings = "settings" in file.name.lower() or sum(1 for k in DEFAULTS if k in data) >= 3
        if not looks_like_settings:
            continue
        try:
            if _wrap_secrets(data):
                _atomic_write_json(file, data)
                changed_files += 1
        except OSError as exc:
            _log.warning("could not protect %s: %s", file.name, exc)
    return changed_files


class Settings:
    """Thread-safe settings file. ``load()`` returns a fresh dict with secrets filled in (never send it to the UI).
    On disk the secrets are Windows-DPAPI protected ("dpapi:..."); a value that cannot be unprotected (file copied to
    another Windows user) reads as empty and stays on disk untouched."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._mem_key = ""  # the unsubscribe key while settings.json cannot be read (never written)
        self._warned: set[str] = set()

    def _read_state(self) -> tuple[dict[str, Any], str]:
        """The RAW settings (secrets as stored) plus how the file read went: 'ok' (read, or no file yet), 'unreadable'
        (the file is there but could not be opened) or 'corrupt' (it opened but is not a JSON object)."""
        state = "ok"
        stored: Any = {}
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            pass
        except OSError:
            state = "unreadable"
        except ValueError:
            state = "corrupt"
        if not isinstance(stored, dict):
            stored, state = {}, "corrupt"
        return _merge(DEFAULTS, stored), state

    def _read(self) -> dict[str, Any]:
        return self._decrypted(self._read_state()[0])[0]

    def _decrypted(self, raw: dict[str, Any]) -> tuple[dict[str, Any], list[tuple[str, ...]]]:
        """A copy of ``raw`` with the secrets unprotected, plus the paths whose stored value could not be."""
        data = copy.deepcopy(raw)
        bad: list[tuple[str, ...]] = []
        for path in SECRETS:
            holder = _holder(data, path)
            if holder is None:
                continue
            value = holder.get(path[-1])
            if vault.is_protected(value):
                try:
                    holder[path[-1]] = vault.unprotect(value)
                except vault.VaultError as exc:
                    holder[path[-1]] = ""
                    bad.append(path)
                    name = ".".join(path)
                    if name not in self._warned:
                        self._warned.add(name)
                        _log.warning("settings.json: %s cannot be unlocked on this Windows account (%s); treated as "
                                     "empty, the stored value is kept as it is. Type it again in Settings.", name, exc)
        return data, bad

    def _write(self, data: dict[str, Any]) -> None:
        """Write raw settings: plain secrets are protected on the way out (a copy; ``data`` itself is not changed)."""
        out = copy.deepcopy(data)
        _wrap_secrets(out)
        _atomic_write_json(self.path, out)

    def load(self) -> dict[str, Any]:
        with self._lock:
            raw, state = self._read_state()
            data, bad = self._decrypted(raw)
            if not str(data["unsubscribe"].get("key") or "").strip():  # our own secret for the unsubscribe page
                if state != "ok" or ("unsubscribe", "key") in bad:  # file unreadable / key cannot be unlocked: memory only
                    self._mem_key = self._mem_key or secrets.token_urlsafe(24)
                    data["unsubscribe"]["key"] = self._mem_key
                else:
                    data["unsubscribe"]["key"] = self._mem_key or secrets.token_urlsafe(24)
                    raw["unsubscribe"]["key"] = data["unsubscribe"]["key"]
                    try:
                        self._write(raw)
                    except OSError:
                        pass
            elif state == "ok" and _plain_on_disk(raw) and vault.available():  # first start: protect old plain secrets
                try:
                    self._write(raw)
                except OSError:
                    pass
        for (group, key), env in _ENV.items():
            if os.environ.get(env):
                data[group][key] = os.environ[env]
        return data

    def raw_secrets_plain(self) -> bool:
        """True when some secret is still stored readable in settings.json (for the Security box)."""
        with self._lock:
            return _plain_on_disk(self._read_state()[0])

    def masked(self) -> dict[str, Any]:
        data = self.load()
        for path in SECRETS:
            holder = _holder(data, path)
            if holder is not None:
                value = str(holder.get(path[-1]) or "")
                holder[path[-1]] = f"set {MASK}{value[-4:]}" if value else ""
        return data

    def update(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Merge ``patch`` (from the UI) into the file. Masked or empty secret values keep the stored secret."""
        patch = copy.deepcopy(patch)
        for path in SECRETS:
            holder = _holder(patch, path)
            if holder is not None and path[-1] in holder:
                value = holder[path[-1]]
                if value is not None and (not str(value).strip() or MASK in str(value)):
                    del holder[path[-1]]
        with self._lock:
            base, state = self._read_state()
            if state == "unreadable":  # a lock by another program: saving now could wipe every saved key
                raise OSError("settings.json could not be read just now (another program may be using it): "
                              "nothing was saved, try again in a moment")
            if state == "corrupt":  # keep what is there so nothing is lost for good, then start from the defaults
                try:
                    self.path.replace(self.path.with_suffix(".bad"))
                except OSError:
                    pass
            data = _merge(base, patch)  # base secrets stay as stored (protected), so an unreadable one is kept
            self._write(data)
            return self._decrypted(data)[0]


# ----------------------------------------------------------------------------------------------------------------
# clock
# ----------------------------------------------------------------------------------------------------------------
def plural(n: Any, one: str, many: str | None = None) -> str:
    """'1 agency' / '2 agencies' (many defaults to one + 's')."""
    n = int(n or 0)
    return f"{n} {one if n == 1 else (many or one + 's')}"


def now_ist() -> datetime:
    return datetime.now(IST)


def iso(dt: datetime | None = None) -> str:
    return (dt or now_ist()).isoformat(timespec="seconds")


def _hm(text: str, fallback: str) -> time:
    try:
        hours, minutes = (int(part) for part in str(text).split(":", 1))
        return time(hours, minutes)
    except ValueError:
        hours, minutes = (int(part) for part in fallback.split(":", 1))
        return time(hours, minutes)


def window_bounds(settings: dict[str, Any], now: datetime) -> tuple[datetime, datetime] | None:
    """Today's send window as (start, end) in IST, or None when today is not a send day."""
    window = settings["window"]
    if now.weekday() not in [int(d) for d in window.get("days", [])]:
        return None
    start = datetime.combine(now.date(), _hm(window.get("start", "10:00"), "10:00"), IST)
    end = datetime.combine(now.date(), _hm(window.get("end", "18:30"), "18:30"), IST)
    return (start, end) if end > start else None


def in_window(settings: dict[str, Any], now: datetime) -> bool:
    bounds = window_bounds(settings, now)
    return bounds is not None and bounds[0] <= now < bounds[1]
