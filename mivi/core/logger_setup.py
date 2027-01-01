"""Rotating file logging and crash hooks for Mivi (works under pythonw.exe)."""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from mivi.core.paths import PROJECT_ROOT

BASE_DIR = PROJECT_ROOT
LOGS_DIR = BASE_DIR / "logs"
LOG_FILE = LOGS_DIR / "mivi.log"

_MAX_BYTES = 2_000_000
_BACKUP_COUNT = 3
_configured = False
_lock = threading.Lock()


def is_test_run() -> bool:
    """Return True during unittest/pytest runs or when MIVI_TESTING=1 is set."""
    return (
        os.getenv("MIVI_TESTING", "").strip() == "1"
        or "unittest" in sys.modules
        or "pytest" in sys.modules
    )


def setup_logging(level: int = logging.INFO) -> logging.Logger:
    """Configure Mivi's rotating file logger (isolated from logs/mivi.log during tests)."""
    global _configured
    logger = logging.getLogger("mivi")
    with _lock:
        if _configured:
            return logger
        testing = is_test_run()
        target_file = (
            Path(tempfile.gettempdir()) / "mivi_test.log"
            if testing
            else LOG_FILE
        )
        target_file.parent.mkdir(parents=True, exist_ok=True)
        logger.setLevel(level)
        logger.propagate = False
        formatter = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )

        file_handler = RotatingFileHandler(
            target_file,
            maxBytes=_MAX_BYTES,
            backupCount=_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

        # Avoid crashes under pythonw.exe where sys.stdout is None.
        if sys.stdout is not None and hasattr(sys.stdout, "write"):
            console_handler = logging.StreamHandler(sys.stdout)
            console_handler.setFormatter(formatter)
            logger.addHandler(console_handler)

        _configured = True
    return logger


def get_logger(name: str = "mivi") -> logging.Logger:
    return logging.getLogger("mivi" if not name or name == "mivi" else f"mivi.{name}")


def install_crash_hooks(logger: logging.Logger | None = None) -> None:
    """Capture unhandled main-thread and worker-thread exceptions with full tracebacks."""
    target = logger if logger is not None else setup_logging()

    def _sys_hook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        target.critical("[ERROR] Unhandled exception", exc_info=(exc_type, exc_value, exc_tb))

    def _thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit:
            return
        name = args.thread.name if args.thread else "unknown"
        target.critical(
            "[ERROR] Unhandled thread exception in %s",
            name,
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook
