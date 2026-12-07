"""Look a company up on Google Maps (website + phone) through the user's installed MapsScraper Basic.

``lookup(company, city, country)`` runs ONE Maps text search in a child process using MapsScraper's own Python
(``<mapsscraper_dir>\\.venv\\Scripts\\python.exe -I maps_lookup_child.py ...``). Reachout never imports Basic (its own
``mapsscraper`` import is an older version). The child uses Basic's launch, consent answer, hard-signal watcher and
safety store (daily cap + cooldown), reads only the first result list and prints one JSON line.

Errors (MapsScraper missing, browser failed, Google check, timeout) raise ``MapsLookupError`` with a plain-English
message; the caller treats that as "not found" and shows the message.
"""

import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Final

__all__ = ["MapsLookupError", "lookup", "name_matches", "DEFAULT_DIR"]

DEFAULT_DIR: Final = r"C:\MapsScraper"
CHILD: Final = Path(__file__).with_name("maps_lookup_child.py")
_IGNORED: Final = frozenset(
    {
        "pvt", "private", "limited", "ltd", "llc", "inc", "co", "india", "technologies", "technology",
        "and", "the", "company", "corp", "corporation",
    }
)  # fmt: skip


class MapsLookupError(Exception):
    """A plain-English reason the Maps lookup could not be done."""


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower().replace("&", " and "))
    return {w for w in words if w not in _IGNORED}


def name_matches(company: str, maps_name: str) -> bool:
    """True when every significant word of the shorter name is in the longer one (Pvt/Ltd/LLC/India/&... ignored)."""
    a, b = _tokens(company), _tokens(maps_name)
    if not a or not b:
        return False
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    return short <= long_


def _python_for(mapsscraper_dir: str) -> Path:
    py = Path(mapsscraper_dir) / ".venv" / "Scripts" / "python.exe"
    if not py.is_file() or not (Path(mapsscraper_dir) / "src" / "mapsscraper" / "basic").is_dir():
        raise MapsLookupError(
            f"MapsScraper not found at {mapsscraper_dir} - install it or change the folder in Settings."
        )
    return py


def _kill_tree(proc: "subprocess.Popen[Any]") -> None:
    """Kill the child and the browser it started."""
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW,
            )  # fmt: skip
        proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=10)
    except Exception:
        pass


def _parse(stdout: str) -> dict[str, Any]:
    """The last JSON object line of the child's stdout."""
    for line in reversed((stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict):
                return data
    raise MapsLookupError("The Maps lookup gave no answer (the browser may have failed to start).")


def _pick(company: str, places: list[dict[str, Any]]) -> dict[str, str] | None:
    clean = [
        {k: str(p.get(k) or "").strip() for k in ("name", "website", "phone", "maps_url", "address")}
        for p in places
        if isinstance(p, dict) and str(p.get("name") or "").strip()
    ]
    if not clean:
        return None
    for place in clean:
        if name_matches(company, place["name"]):
            return place
    return clean[0] if len(clean) == 1 else None


def lookup(
    company: str,
    city: str,
    country: str,
    *,
    mapsscraper_dir: str = DEFAULT_DIR,
    timeout: float = 240,
    should_stop: Callable[[], bool] | None = None,
    child: Path | None = None,
) -> dict[str, str] | None:
    """Best Maps listing for ``company`` -> ``{name, website, phone, maps_url, address}``, or None if none found."""
    company = " ".join((company or "").split())
    if not company:
        return None
    py = _python_for(mapsscraper_dir)
    query = " ".join(f"{company} {city or ''}".split())
    cmd = [str(py), "-I", str(child or CHILD), "--dir", str(mapsscraper_dir), "--query", query,
           "--gl", (country or "us").strip().lower()[:2] or "us"]  # fmt: skip
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", creationflags=flags,
        )  # fmt: skip
    except OSError as exc:
        raise MapsLookupError(f"MapsScraper could not be started ({exc}).") from exc
    # stdout is read by a thread-free poll: communicate with short timeouts so should_stop is honoured
    deadline = time.monotonic() + float(timeout)
    out = ""
    while True:
        try:
            out, _ = proc.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            pass
        if should_stop is not None and should_stop():
            _kill_tree(proc)
            raise MapsLookupError("The Maps lookup was stopped.")
        if time.monotonic() >= deadline:
            _kill_tree(proc)
            raise MapsLookupError(f"The Maps lookup took longer than {int(timeout)} seconds and was cancelled.")
    data = _parse(out)
    if not data.get("ok"):
        raise MapsLookupError(str(data.get("error") or "The Maps lookup failed."))
    places = data.get("places")
    return _pick(company, places if isinstance(places, list) else [])
