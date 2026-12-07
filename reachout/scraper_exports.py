"""The local scraper's finished jobs: which result files are in its data folder, and which job each one came from.

Pure helpers (the only network call is `fetch_jobs`, and only to the configured address on this computer).
Each finished job leaves `<job-uuid>.csv` (everything) and `<job-uuid>-leads.csv` (the leads file Reachout imports).
"""

import csv
import json
import os
import re
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_STEM = re.compile(rf"({_UUID})(-leads)?")
SETTLE_S = 120  # a file nobody has written to for this long is finished


def fetch_jobs(url: str, timeout: float = 2.0) -> list[dict[str, Any]] | None:
    """The scraper's job list, or None when it is not running / not on this computer / not what we expect."""
    try:
        parts = urlsplit(url.strip())
        if parts.scheme not in ("http", "https") or parts.hostname not in ("127.0.0.1", "localhost"):
            return None
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never through a proxy
        with opener.open(f"{url.strip().rstrip('/')}/api/v1/jobs", timeout=timeout) as response:
            data = json.loads(response.read(20_000_000))
    except Exception:
        return None
    return [j for j in data if isinstance(j, dict)] if isinstance(data, list) else None


def job_name_for(path: Path, jobs: list[dict[str, Any]] | None) -> str:
    """The scraper job name of `<uuid>.csv` / `<uuid>-leads.csv`; "" when unknown."""
    match = _STEM.fullmatch(path.stem)
    if not match or not jobs:
        return ""
    for job in jobs:
        if str(job.get("ID", "")).lower() == match.group(1).lower():
            return str(job.get("Name") or "").strip()
    return ""


def is_job_file(path: Path) -> bool:
    return path.suffix.lower() == ".csv" and _STEM.fullmatch(path.stem) is not None


def in_folder(path: Path, folder: str) -> bool:
    try:
        return bool(folder.strip()) and os.path.normcase(str(path.resolve().parent)) == os.path.normcase(
            str(Path(folder.strip()).resolve()))
    except OSError:
        return False


def count_places(path: Path) -> int:
    """Data rows of a CSV (quoted line breaks and huge cells are fine)."""
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        rows = csv.reader(fh)
        next(rows, None)
        return sum(1 for row in rows if any(cell.strip() for cell in row))


def list_exports(folder: Path, jobs: list[dict[str, Any]] | None, imported_batches: set[str],
                 now: float | None = None, *, imported_names: set[str] | None = None,
                 since: float | None = None) -> list[dict[str, Any]]:
    """One entry per `<uuid>-leads.csv` in `folder`, newest first (see the rules in the module's tests).

    `imported_names` (case-folded file names) switches on the file-name mark: a file is "imported" when its name is
    recorded, or when it is older than `since` (epoch seconds) and its batch name is among `imported_batches` (files
    imported before names were recorded). With `imported_names=None` only the old batch-name rule applies.
    """
    now = time.time() if now is None else now
    by_id = {str(j.get("ID", "")).lower(): j for j in jobs or []}
    out: list[tuple[datetime, dict[str, Any]]] = []
    try:
        files = [p for p in Path(folder).iterdir() if p.is_file() and p.name.lower().endswith("-leads.csv")]
    except OSError:
        return []
    for path in files:
        try:
            match = _STEM.fullmatch(path.stem)
            if not match:
                continue
            mtime = path.stat().st_mtime
            job = by_id.get(match.group(1).lower())
            if job is not None:
                if jobs is not None and str(job.get("Status", "")).lower() != "ok":
                    continue
            elif now - mtime < SETTLE_S:
                continue
            places = count_places(path)
            if places <= 0:
                continue
            when = datetime.fromtimestamp(mtime, timezone.utc)
            if job is not None and job.get("Date"):
                try:
                    parsed = datetime.fromisoformat(str(job["Date"]))
                    when = parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
                except ValueError:
                    pass
            name = str((job or {}).get("Name") or "").strip() or path.stem
            recorded = imported_names is not None and path.name.casefold() in imported_names
            legacy_ok = imported_names is None or (since is not None and mtime < since)
            out.append((when, {
                "path": str(path), "job_id": match.group(1), "name": name,
                "date": when.astimezone(timezone.utc).isoformat(timespec="seconds"), "places": places, "batch": name,
                "imported": recorded or (legacy_ok and name in imported_batches), "status": str((job or {}).get("Status") or ""),
                "_recorded": recorded, "_legacy_ok": legacy_ok,
            }))
        except Exception:
            continue  # a broken file never breaks the list
    out.sort(key=lambda item: item[0], reverse=True)
    # two jobs with the same name would share one import batch: add the job's local date and time to tell them apart
    names = [entry["name"] for _when, entry in out]
    for when, entry in out:
        if names.count(entry["name"]) > 1:
            entry["batch"] = f"{entry['name']} ({when.astimezone().strftime('%d %b %H:%M')})"
            entry["imported"] = entry["_recorded"] or (entry["_legacy_ok"] and entry["batch"] in imported_batches)
    for _when, entry in out:
        entry.pop("_recorded", None)
        entry.pop("_legacy_ok", None)
    return [entry for _when, entry in out]
