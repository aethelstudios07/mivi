"""Custom voice/text-triggered macro loader and runner backed by macros.yaml."""

from __future__ import annotations

import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import yaml

from mivi.core.config import BASE_DIR
from mivi.core.logger_setup import get_logger

log = get_logger("macros")

MACROS_FILE = BASE_DIR / "macros.yaml"
MACROS_EXAMPLE_FILE = BASE_DIR / "macros.example.yaml"

SAFE_MACRO_ACTIONS = frozenset({
    "open_app",
    "open_url",
    "snap_window",
    "minimize_app",
    "set_volume",
    "set_brightness",
    "wait",
    "night_mode",
})

_lock = threading.Lock()
_macros_cache: dict[str, dict[str, Any]] = {}
_loaded = False


def _ensure_macros_file() -> Path:
    if not MACROS_FILE.is_file() and MACROS_EXAMPLE_FILE.is_file():
        shutil.copyfile(MACROS_EXAMPLE_FILE, MACROS_FILE)
        log.info("[FAST] Created macros.yaml from macros.example.yaml.")
    return MACROS_FILE


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower()).rstrip(".!?")


def load_macros(force: bool = False) -> dict[str, dict[str, Any]]:
    """Load and validate macros from macros.yaml (auto-copying template on first run)."""
    global _loaded
    with _lock:
        if _loaded and not force:
            return {k: dict(v) for k, v in _macros_cache.items()}
    path = _ensure_macros_file()
    parsed_macros: dict[str, dict[str, Any]] = {}
    if path.is_file():
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            items = raw.get("macros", {}) if isinstance(raw, dict) else {}
            if isinstance(items, dict):
                for raw_name, spec in items.items():
                    name = _norm(str(raw_name)).replace(" ", "_")
                    if not name or not isinstance(spec, dict):
                        continue
                    triggers = [
                        _norm(str(t)) for t in (spec.get("triggers") or []) if _norm(str(t))
                    ]
                    reply = str(spec.get("reply") or f"Running {raw_name}.").strip()
                    steps: list[dict[str, Any]] = []
                    from mivi.core.safety import validate_macro_step

                    for step in spec.get("steps") or []:
                        if not isinstance(step, dict):
                            continue
                        ok_step, reason_step = validate_macro_step(step)
                        if not ok_step:
                            log.warning("[SECURITY] Macro '%s' skipped unsafe step: %s", name, reason_step)
                            continue
                        steps.append(dict(step))
                    if triggers or steps:
                        parsed_macros[name] = {
                            "name": name,
                            "triggers": triggers,
                            "reply": reply,
                            "steps": steps,
                        }
        except Exception as exc:
            log.warning("[ERROR] Failed to parse macros.yaml: %s", exc)
    with _lock:
        _macros_cache.clear()
        _macros_cache.update(parsed_macros)
        _loaded = True
        return {k: dict(v) for k, v in _macros_cache.items()}


def match_macro(text: str) -> dict[str, Any] | None:
    """Match a normalized voice/text phrase to a configured macro trigger."""
    key = _norm(text)
    key = re.sub(r"^please ", "", key)
    if not key:
        return None
    macros = load_macros()
    for spec in macros.values():
        if key in spec.get("triggers", ()):
            return spec
    return None


def list_macros() -> tuple[bool, str]:
    """List configured macros and their trigger phrases."""
    macros = load_macros()
    if not macros:
        return True, "No macros configured in macros.yaml."
    lines = [
        f"- {name}: {', '.join(spec.get('triggers') or ['(no trigger)'])}"
        for name, spec in sorted(macros.items())
    ]
    return True, f"Configured macros ({len(lines)}):\n" + "\n".join(lines)


def run_macro(
    name: str,
    cancel_event: threading.Event | None = None,
    confirm_action=None,
) -> tuple[bool, str]:
    """Execute a named macro's ordered safe built-in steps sequentially."""
    macros = load_macros()
    key = _norm(name).replace(" ", "_")
    spec = macros.get(key)
    if spec is None:
        return False, f"Unknown macro: {name}."

    import mivi.tools.tools as tools
    from mivi.core.safety import validate_macro_step

    steps = spec.get("steps") or []
    failures: list[str] = []
    for step in steps:
        if cancel_event is not None and cancel_event.is_set():
            return False, f"Macro '{key}' canceled."
        ok_step, reason_step = validate_macro_step(step)
        if not ok_step:
            failures.append(reason_step)
            log.warning("[SECURITY] Macro '%s' blocked step at runtime: %s", key, reason_step)
            continue
        action = str(step.get("action") or "").strip().lower()
        try:
            if action == "open_app":
                ok, status = tools.open_app(str(step.get("name") or ""))
            elif action == "open_url":
                ok, status = tools.open_url(str(step.get("url") or ""))
            elif action == "snap_window":
                ok, status = tools.snap_window(
                    str(step.get("name") or ""), str(step.get("side") or "")
                )
            elif action == "minimize_app":
                ok, status = tools.window_action(str(step.get("name") or ""), "minimize")
            elif action == "set_volume":
                ok, status = tools.set_volume(step.get("level"))
            elif action == "set_brightness":
                ok, status = tools.set_brightness(step.get("level"))
            elif action == "wait":
                delay = max(0.0, min(10.0, float(step.get("seconds", 0.5))))
                if cancel_event is not None:
                    cancel_event.wait(delay)
                else:
                    time.sleep(delay)
                ok, status = True, f"Waited {delay:g}s"
            elif action == "night_mode":
                ok, status = tools.night_mode(
                    sleep=bool(step.get("sleep", False)) if "sleep" in step else None,
                    confirm=confirm_action,
                    cancel_event=cancel_event,
                )
            else:
                ok, status = False, f"Unsupported macro action: {action}"
        except Exception as exc:
            ok, status = False, f"{action} failed: {exc}"
        if cancel_event is not None and cancel_event.is_set():
            return False, f"Macro '{key}' canceled."
        if not ok:
            failures.append(status)

    if failures:
        return False, f"Macro '{key}' finished with issues: {'; '.join(failures[:3])}"
    return True, str(spec.get("reply") or f"Completed macro '{key}'.")
