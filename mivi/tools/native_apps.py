"""Dynamic universal Windows 11 app discovery, StartApps index, and URI maps."""
from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path

SETTINGS_URI_MAP: dict[str, str] = {
    "settings": "ms-settings:",
    "windows settings": "ms-settings:",
    "wifi settings": "ms-settings:network-wifisettings",
    "wi-fi settings": "ms-settings:network-wifisettings",
    "bluetooth settings": "ms-settings:bluetooth",
    "display settings": "ms-settings:display",
    "sound settings": "ms-settings:sound",
    "apps settings": "ms-settings:appsfeatures",
    "startup apps": "ms-settings:startupapps",
    "windows update": "ms-settings:windowsupdate",
}

SYSTEM_TOOLS_MAP: dict[str, str] = {
    "task manager": "taskmgr",
    "control panel": "control",
    "device manager": "devmgmt.msc",
    "snipping tool": "ms-screenclip:",
}

_cache: dict[str, tuple[float, str | None]] = {}
_NAMES = {"gemini": "gemini", "chatgpt": "chatgpt", "codex": "codex", "spotify": "spotify"}

_apps_lock = threading.Lock()
_apps_index: dict[str, str] = {}
_apps_loaded = False


def normalize_app_key(name: str) -> str:
    """Normalize app names by lowercasing and stripping hyphens, underscores, punctuation, and spaces."""
    return re.sub(r"[^a-z0-9]+", "", (name or "").strip().lower())


def _normalize(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def refresh_apps() -> dict[str, str]:
    """Query Windows Get-StartApps and refresh the in-memory {name.lower(): app_id} cache."""
    global _apps_loaded
    if os.name != "nt":
        with _apps_lock:
            _apps_loaded = True
            return dict(_apps_index)
    try:
        result = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Get-StartApps | ConvertTo-Json -Compress",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode != 0 or not (result.stdout or "").strip():
            with _apps_lock:
                _apps_loaded = True
                return dict(_apps_index)
        parsed = json.loads(result.stdout.strip())
        items = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
        index: dict[str, str] = {}
        for entry in items:
            if not isinstance(entry, dict):
                continue
            app_name = str(entry.get("Name") or "").strip()
            app_id = str(entry.get("AppID") or "").strip()
            if not app_name or not app_id or any(ch in app_id for ch in "\r\n"):
                continue
            index[app_name.lower()] = app_id
        with _apps_lock:
            _apps_index.clear()
            _apps_index.update(index)
            _apps_loaded = True
            return dict(_apps_index)
    except Exception as exc:
        print(f"[APPS] Get-StartApps index failed: {type(exc).__name__}")
        with _apps_lock:
            _apps_loaded = True
            return dict(_apps_index)


def get_apps_index(lazy_load: bool = True) -> dict[str, str]:
    """Return a copy of the cached StartApps index, loading it once on demand if needed."""
    with _apps_lock:
        loaded = _apps_loaded
        snapshot = dict(_apps_index)
    if not loaded and lazy_load:
        return refresh_apps()
    return snapshot


def find_start_app(name: str, lazy_load: bool = True) -> tuple[str, str] | None:
    """Resolve ``name`` against the cached Get-StartApps index (exact -> substring -> fuzzy)."""
    key = _normalize(name)
    norm_key = normalize_app_key(name)
    if not norm_key:
        return None
    index = get_apps_index(lazy_load=lazy_load)
    if not index:
        return None
    if key in index:
        return key, index[key]
    norm_map = {normalize_app_key(k): k for k in index}
    if norm_key in norm_map:
        matched = norm_map[norm_key]
        return matched, index[matched]
    substrings = sorted((k for k in index if norm_key in normalize_app_key(k)), key=len)
    if substrings:
        matched = substrings[0]
        return matched, index[matched]
    fuzzy = difflib.get_close_matches(norm_key, list(norm_map.keys()), n=1, cutoff=0.68)
    if fuzzy:
        matched = norm_map[fuzzy[0]]
        return matched, index[matched]
    return None


def find_shortcut(name: str) -> str | None:
    """Scan Start Menu .lnk shortcuts for an exact, substring, or fuzzy match."""
    key = _normalize(name)
    norm_key = normalize_app_key(name)
    if not norm_key:
        return None
    roots = [
        Path(os.environ[k]) / "Microsoft/Windows/Start Menu/Programs"
        for k in ("APPDATA", "PROGRAMDATA")
        if os.environ.get(k)
    ]
    shortcuts: dict[str, str] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for shortcut in root.rglob("*.lnk"):
            stem = _normalize(shortcut.stem)
            if stem == key or normalize_app_key(stem) == norm_key:
                return str(shortcut)
            shortcuts.setdefault(stem, str(shortcut))
    substrings = sorted((s for s in shortcuts if norm_key in normalize_app_key(s)), key=len)
    if substrings:
        return shortcuts[substrings[0]]
    norm_map = {normalize_app_key(s): s for s in shortcuts}
    fuzzy = difflib.get_close_matches(norm_key, list(norm_map.keys()), n=1, cutoff=0.72)
    return shortcuts[norm_map[fuzzy[0]]] if fuzzy else None


def _shortcut(name: str) -> str | None:
    return find_shortcut(name)


def open_via_start_search(app_name: str) -> tuple[bool, str]:
    """Open an app by searching the Windows Start Menu live and pressing Enter."""
    clean = _normalize(app_name)
    if not clean:
        return False, "Please specify an app name to search in Start."
    try:
        import pyautogui
        import pyperclip

        try:
            prev_clip = pyperclip.paste()
        except Exception:
            prev_clip = None
        try:
            pyautogui.press("win")
            time.sleep(0.4)
            pyperclip.copy(app_name.strip())
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.6)
            pyautogui.press("enter")
        finally:
            if prev_clip is not None:
                time.sleep(0.15)
                try:
                    pyperclip.copy(prev_clip)
                except Exception:
                    pass
        return True, f"Searched Start Menu for '{app_name.strip()}'."
    except Exception as exc:
        return False, f"Couldn't search Start Menu for '{app_name}': {exc}"


def find_native_app(name: str, candidates=()) -> str | None:
    """Return a shell launch target for curated web-backed apps, or None."""
    if name not in _NAMES:
        return None
    cached = _cache.get(name)
    if cached and time.monotonic() - cached[0] < 300:
        return cached[1]
    target = next((str(path) for path in candidates if path.is_file()), None)
    if not target:
        target = _shortcut(_NAMES[name])
    if not target and os.name == "nt":
        match = find_start_app(_NAMES[name])
        if match is not None:
            target = "shell:AppsFolder\\" + match[1]
    _cache[name] = (time.monotonic(), target)
    return target
