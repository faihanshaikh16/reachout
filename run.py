"""Bootstrap for ``python -I run.py [--background] [--port N]`` (run_reachout.bat).

Isolated mode (-I) ignores PYTHONPATH and the script folder, so this puts ``tools/reachout`` (the ``reachout``
package), ``tools/sitecheck`` (``sitecheck``) and ``../../src`` (the product's ``mapsscraper`` package, imported
read-only) on the path itself, then starts the app.
"""

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _path in (_HERE.parent.parent / "src", _HERE.parent / "sitecheck", _HERE):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

if __name__ == "__main__":
    if "--recover" in sys.argv:
        from reachout.recover import main as recover_main

        sys.exit(recover_main())

    from reachout.server import main
    from reachout.store import RECOVER_HINT, DbKeyError

    try:
        sys.exit(main())
    except DbKeyError as exc:  # the protected key cannot be read: say what to do (the .bat files pause on exit 3)
        message = f"Reachout could not open its database." + chr(10) + str(exc)
        print(message, flush=True)
        try:
            from reachout.config import data_dir

            (data_dir() / "logs").mkdir(exist_ok=True)
            (data_dir() / "logs" / "startup-error.txt").write_text(message + chr(10) * 2 + RECOVER_HINT, encoding="utf-8")
        except Exception:
            pass
        sys.exit(3)
