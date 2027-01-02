"""Root launcher entrypoint for Mivi (preserves existing shortcuts and CLI commands)."""

from __future__ import annotations

import faulthandler
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

_crash_log_fh = None
if (
    os.getenv("MIVI_TESTING", "").strip() != "1"
    and "unittest" not in sys.modules
    and "pytest" not in sys.modules
):
    try:
        _crash_dir = _ROOT / "logs"
        _crash_dir.mkdir(parents=True, exist_ok=True)
        _crash_log_fh = (_crash_dir / "crash.log").open("a", encoding="utf-8")
        faulthandler.enable(file=_crash_log_fh)
    except OSError:
        _crash_log_fh = None

from mivi.app import main

if __name__ == "__main__":
    raise SystemExit(main())
