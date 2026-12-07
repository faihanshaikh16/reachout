"""Child process for ``maps_lookup``: ONE Google Maps text search with the user's installed MapsScraper Basic code.

Run with MapsScraper's own interpreter (``<dir>\\.venv\\Scripts\\python.exe -I maps_lookup_child.py --dir <dir>
--query "..." --gl in``). It is independent of the rest of Reachout (no ``reachout`` import) and prints exactly ONE
JSON line on stdout:

    {"ok": true, "places": [{"name","website","phone","maps_url","address"}, ...], "note": "..."}
    {"ok": false, "error": "plain-English message"}

It reuses Basic's own launch (installed Chrome/Edge, persistent profile), consent handling, hard-signal watcher,
parsing rules and safety store (daily cap + cooldown + single-run lock), and it stops after the first result list
(no scrolling). Basic's code is read-only here; it is never modified.
"""

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from urllib.parse import quote_plus


def _out(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _log(text: str) -> None:
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


_DOM_JS = """
() => {
  const h1 = document.querySelector('h1');
  const site = document.querySelector('a[data-item-id="authority"]');
  const phone = document.querySelector('button[data-item-id^="phone:tel:"]');
  const addr = document.querySelector('button[data-item-id="address"]');
  const clean = (s) => (s || '').replace(/[\\ue000-\\uf8ff]/g, '').trim();
  return {
    name: h1 ? clean(h1.innerText) : '',
    website: site ? site.href : '',
    phone: phone ? (phone.getAttribute('data-item-id') || '').replace('phone:tel:', '') : '',
    address: addr ? clean(addr.getAttribute('aria-label') || addr.innerText).replace(/^Address:\\s*/i, '') : '',
  };
}
"""


async def _search(base: Path, query: str, gl: str, stop_file: Path | None) -> dict:
    sys.path.insert(0, str(base / "src"))
    from mapsscraper.basic import browser as browser_mod
    from mapsscraper.basic.collect import PageWatcher, Stopped, collect_search
    from mapsscraper.basic.runner import load_rules, row_from_record
    from mapsscraper.basic.safety import HardSignal, Pacing, RunLock, RunLockError, SafetyStore, local_now
    from mapsscraper.extract.types import ExtractContext

    store = SafetyStore()
    refusal = store.refusal()
    if refusal is not None:
        return {"ok": False, "error": "MapsScraper is paused: " + refusal.message(local_now())}
    lock = RunLock()
    try:
        lock.acquire()
    except RunLockError:
        return {"ok": False, "error": "MapsScraper is busy with another search - try again when it has finished."}
    pw_cm = None
    session = None
    watcher = None
    rows: list[dict] = []
    try:
        rules = load_rules()
        gl = gl if len(gl) == 2 and gl.isalpha() else "us"
        ectx = ExtractContext(hl="en", gl=gl)
        refusal = store.consume_search()  # counts toward Basic's daily cap, like any Basic search
        if refusal is not None:
            return {"ok": False, "error": "MapsScraper is paused: " + refusal.message(local_now())}
        url = f"https://www.google.com/maps/search/{quote_plus(' '.join(query.split()))}?hl=en&gl={gl.lower()}"

        from playwright.async_api import async_playwright

        pw_cm = async_playwright()
        pw = await pw_cm.start()
        run_id = f"basic-lookup-{int(time.time())}"
        try:
            session = await browser_mod.launch(pw, run_id, headless=True, log=_log)
        except RuntimeError as exc:
            return {"ok": False, "error": f"The browser could not start: {exc}"}
        watcher = PageWatcher(session.page)
        got: list = []
        result = await collect_search(
            session.page,
            watcher,
            url,
            rules=rules,
            ectx=ectx,
            pacing=Pacing(),
            should_stop=lambda: bool(stop_file and stop_file.exists()),
            want_more=lambda: not got,  # stop after the first page of results: no scrolling
            on_records=lambda recs: got.extend(recs),
            log=_log,
        )
        for rec in got[:8]:
            row = row_from_record(rec, query)
            rows.append(
                {
                    "name": row.get("name") or "",
                    "website": row.get("website") or "",
                    "phone": row.get("phone") or "",
                    "maps_url": row.get("maps_url") or "",
                    "address": row.get("address") or "",
                }
            )
        note = f"{result.verdict or '-'} source={result.source} stop={result.stop_reason or result.error or '-'}"
        if not rows and "place" in session.page.url.split("?")[0]:  # single place page: read the page itself
            try:
                dom = await session.page.evaluate(_DOM_JS)
            except Exception:
                dom = None
            if isinstance(dom, dict) and dom.get("name"):
                rows.append(
                    {
                        "name": dom.get("name", ""),
                        "website": dom.get("website", ""),
                        "phone": dom.get("phone", ""),
                        "maps_url": session.page.url,
                        "address": dom.get("address", ""),
                    }
                )
                note += " dom"
        if not rows and result.error:
            return {"ok": False, "error": f"Google Maps did not load ({result.error})"}
        if not rows and result.verdict == "consent":
            return {"ok": False, "error": "Google asked for cookie consent and it could not be answered."}
        return {"ok": True, "places": rows, "note": note}
    except HardSignal as signal:
        reason = signal.verdict.reason
        until = store.start_cooldown(reason)
        return {
            "ok": False,
            "error": f"Google asked for a check ({reason}); MapsScraper pauses until {until:%Y-%m-%d %H:%M}.",
        }
    except Stopped:
        return {"ok": False, "error": "Stopped."}
    finally:
        if watcher is not None:
            watcher.detach()
        if session is not None:
            await browser_mod.close_session(session)
        if pw_cm is not None:
            try:
                await pw_cm.__aexit__(None, None, None)
            except Exception:
                pass
        lock.release()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", required=True, help="MapsScraper folder (contains src\\mapsscraper)")
    parser.add_argument("--query", required=True)
    parser.add_argument("--gl", default="us")
    parser.add_argument("--stop-file", default="")
    args = parser.parse_args()
    base = Path(args.dir)
    if not (base / "src" / "mapsscraper" / "basic" / "runner.py").is_file():
        _out({"ok": False, "error": f"MapsScraper code not found at {base}."})
        return 0
    try:
        out = asyncio.run(_search(base, args.query, args.gl, Path(args.stop_file) if args.stop_file else None))
    except Exception as exc:  # never a traceback on stdout
        _log(f"{type(exc).__name__}: {exc}")
        out = {"ok": False, "error": f"The Maps lookup failed ({type(exc).__name__}: {str(exc)[:200]})"}
    _out(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
