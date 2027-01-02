"""Windows 11 desktop automation and safe file tools for Mivi."""

from __future__ import annotations

import ctypes
import csv
import difflib
import json
import math
import os
import re
import shutil
import stat
import subprocess
import threading
import time
import webbrowser
from urllib.parse import quote, quote_plus
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import psutil
import pyautogui
import pygetwindow as gw
import pyperclip

from mivi.core.config import (ALLOWED_DIRS, APP_MAP, APP_FALLBACK_URLS, CHROME_DEBUG_ENABLED,
                    CHROME_DEBUG_PROFILE, CHROME_DEBUG_PORT, NOTES_DIR, PROJECTS_MAP,
                    SNIPPETS_FILE, WORKSPACES, JOURNAL_DIR, LISTS_DIR, PERSONAL_LISTS,
                    EXPENSE_CURRENCY, BANSURI_DRONE_PATH, BANSURI_OPEN_YOUTUBE, BANSURI_YOUTUBE_URL,
                    NIGHT_MODE_SLEEP)

pyautogui.PAUSE = 0.04
pyautogui.FAILSAFE = True

# Common aliases -> canonical APP_MAP key
APP_ALIASES: dict[str, str] = {
    "google chrome": "chrome",
    "browser": "chrome",
    "vs code": "vscode",
    "visual studio code": "vscode",
    "code": "vscode",
    "anti gravity": "antigravity",
    "note pad": "notepad",
    "file explorer": "explorer",
    "files": "explorer",
    "windows explorer": "explorer",
    "windows terminal": "terminal",
    "wt": "terminal",
    "cmd": "terminal",
    "command prompt": "terminal",
    "powershell": "terminal",
    "calc": "calculator",
}

PROCESS_ALIASES: dict[str, str] = {
    "settings": "SystemSettings.exe",
    "windows settings": "SystemSettings.exe",
    "calculator": "CalculatorApp.exe",
    "store": "WinStore.App.exe",
    "microsoft store": "WinStore.App.exe",
    "photos": "Photos.exe",
    "whatsapp": "WhatsApp.exe",
    "task manager": "Taskmgr.exe",
}

# Canonical app -> process executable hints for close_app / switch_app
PROCESS_HINTS: dict[str, tuple[str, ...]] = {
    "chrome": ("chrome.exe",),
    "vscode": ("code.exe",),
    "antigravity": ("antigravity.exe",),
    "notepad": ("notepad.exe",),
    "explorer": ("explorer.exe",),
    "terminal": ("windowsterminal.exe", "wt.exe", "powershell.exe", "pwsh.exe", "cmd.exe"),
    "calculator": ("calculatorapp.exe", "calc.exe"),
    "spotify": ("spotify.exe",),
    "chatgpt": ("chatgpt.exe",),
    "gemini": ("gemini.exe",),
    "codex": ("codex.exe",),
    "settings": ("systemsettings.exe",),
    "store": ("winstore.app.exe",),
    "microsoft store": ("winstore.app.exe",),
    "photos": ("photos.exe",),
    "whatsapp": ("whatsapp.exe",),
    "task manager": ("taskmgr.exe",),
}

# Window title hints for switch_app
TITLE_HINTS: dict[str, tuple[str, ...]] = {
    "chrome": ("google chrome", "chrome"),
    "vscode": ("visual studio code",),
    "antigravity": ("antigravity",),
    "notepad": ("notepad",),
    "explorer": ("file explorer",),
    "terminal": ("windows powershell", "powershell", "terminal", "command prompt"),
    "calculator": ("calculator",),
    "spotify": ("spotify",),
    "chatgpt": ("chatgpt",),
    "gemini": ("gemini",),
    "codex": ("codex",),
    "settings": ("settings",),
    "store": ("microsoft store",),
    "microsoft store": ("microsoft store",),
    "photos": ("photos",),
    "whatsapp": ("whatsapp",),
    "task manager": ("task manager",),
}

SKIP_SEARCH_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "$recycle.bin",
    "system volume information",
}

KEY_ALIASES: dict[str, str] = {
    "control": "ctrl",
    "escape": "esc",
    "return": "enter",
    "del": "delete",
    "bksp": "backspace",
    "windows": "win",
    "super": "win",
    "cmd": "win",
    "pgup": "pageup",
    "pgdn": "pagedown",
}


def _canonical_app_name(name: str) -> str:
    from mivi.tools.native_apps import normalize_app_key

    cleaned = re.sub(r"\s+", " ", (name or "").strip().lower())
    if cleaned in APP_ALIASES:
        return APP_ALIASES[cleaned]
    norm = normalize_app_key(cleaned)
    for alias, target in APP_ALIASES.items():
        if normalize_app_key(alias) == norm:
            return target
    if norm in APP_MAP:
        return norm
    return cleaned


def _candidate_exe_paths(app_key: str) -> list[Path]:
    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    roaming_app = Path(os.environ.get("APPDATA", ""))
    prog_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    prog_x86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))

    candidates: dict[str, list[Path]] = {
        "chrome": [
            prog_files / "Google" / "Chrome" / "Application" / "chrome.exe",
            prog_x86 / "Google" / "Chrome" / "Application" / "chrome.exe",
            local_app / "Google" / "Chrome" / "Application" / "chrome.exe",
        ],
        "vscode": [
            local_app / "Programs" / "Microsoft VS Code" / "Code.exe",
            prog_files / "Microsoft VS Code" / "Code.exe",
        ],
        "antigravity": [
            local_app / "Programs" / "Antigravity" / "Antigravity.exe",
            local_app / "Antigravity" / "Antigravity.exe",
        ],
        "spotify": [
            roaming_app / "Spotify" / "Spotify.exe",
            local_app / "Microsoft" / "WindowsApps" / "Spotify.exe",
        ],
        "chatgpt": [local_app / "Programs" / "ChatGPT" / "ChatGPT.exe"],
        "codex": [local_app / "Programs" / "Codex" / "Codex.exe",
                  local_app / "Programs" / "OpenAI" / "Codex.exe"],
        "gemini": [local_app / "Programs" / "Gemini" / "Gemini.exe"],
    }
    return candidates.get(app_key, [])


def _resolve_launch_target(app_key: str) -> str | None:
    """Resolve an app key or executable name to a launchable path/command."""
    cmd = APP_MAP.get(app_key, app_key)
    if cmd.endswith(":"):
        return cmd

    # Prefer direct GUI executable paths first (avoids .cmd console flashes like code.cmd)
    for candidate in _candidate_exe_paths(app_key):
        if candidate.is_file():
            return str(candidate)

    which_hit = shutil.which(cmd)
    if which_hit:
        return which_hit

    # Check if caller passed a direct existing path
    raw_path = Path(cmd)
    if raw_path.is_file():
        return str(raw_path)

    return cmd if app_key in APP_MAP else None


def _hwnd_to_pid(hwnd: int) -> int:
    pid = ctypes.c_ulong(0)
    ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _unlock_and_focus_hwnd(hwnd: int) -> None:
    """Bypass Windows 11 SetForegroundWindow restrictions cleanly."""
    import win32con
    import win32gui

    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(0.08)

    user32 = ctypes.windll.user32
    fg_hwnd = win32gui.GetForegroundWindow()
    cur_thread = ctypes.windll.kernel32.GetCurrentThreadId()
    fg_thread = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
    target_thread = user32.GetWindowThreadProcessId(hwnd, None)

    attached_fg = False
    attached_target = False
    try:
        if fg_thread and fg_thread != cur_thread:
            attached_fg = bool(user32.AttachThreadInput(cur_thread, fg_thread, True))
        if target_thread and target_thread not in (cur_thread, fg_thread):
            attached_target = bool(user32.AttachThreadInput(cur_thread, target_thread, True))
        try:
            win32gui.BringWindowToTop(hwnd)
        except Exception:
            pass
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
    finally:
        if attached_target:
            user32.AttachThreadInput(cur_thread, target_thread, False)
        if attached_fg:
            user32.AttachThreadInput(cur_thread, fg_thread, False)

    if win32gui.GetForegroundWindow() != hwnd:
        # Synthetic Alt tap satisfies Windows foreground activation lock as a fallback.
        try:
            user32.keybd_event(0x12, 0, 0, 0)  # VK_MENU
            win32gui.SetForegroundWindow(hwnd)
            win32gui.BringWindowToTop(hwnd)
        except Exception:
            pass
        finally:
            try:
                user32.keybd_event(0x12, 0, 0x0002, 0)  # KEYEVENTF_KEYUP
            except Exception:
                pass


def _enum_visible_windows() -> list[tuple[int, str]]:
    """Return [(hwnd, title)] for visible, non-zero-size, top-level app windows (excluding Mivi)."""
    import win32con
    import win32gui

    found: list[tuple[int, str]] = []

    def callback(hwnd, _extra):
        if not win32gui.IsWindowVisible(hwnd):
            return True
        try:
            ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            if ex_style & win32con.WS_EX_TOOLWINDOW:
                return True
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            if (right - left) <= 0 or (bottom - top) <= 0:
                return True
        except Exception:
            pass
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not title or title.lower() == "mivi":
            return True
        found.append((int(hwnd), title))
        return True

    win32gui.EnumWindows(callback, None)
    return found


def _find_best_hwnd(name: str) -> tuple[int, str] | None:
    """Find best-matching visible window handle via normalized substring then fuzzy title match."""
    from mivi.tools.native_apps import normalize_app_key

    app_key = _canonical_app_name(name)
    norm_key = normalize_app_key(app_key)
    hints = TITLE_HINTS.get(app_key, (app_key,))
    norm_hints = tuple(normalize_app_key(h) for h in hints if h)
    windows = _enum_visible_windows()
    for hwnd, title in windows:
        tl = title.lower()
        tnorm = normalize_app_key(title)
        if app_key != "chrome" and "google chrome" in tl:
            continue
        if any(h and h in tl for h in hints) or any(nh and nh in tnorm for nh in norm_hints):
            return hwnd, title
        if norm_key and hwnd:
            try:
                pid = _hwnd_to_pid(hwnd)
                if pid and norm_key in normalize_app_key(psutil.Process(pid).name()):
                    return hwnd, title
            except (psutil.Error, OSError):
                pass
    candidates = [
        (hwnd, title)
        for hwnd, title in windows
        if not (app_key != "chrome" and "google chrome" in title.lower())
    ]
    lower_titles = [t.lower() for _, t in candidates]
    hits = difflib.get_close_matches(app_key.lower(), lower_titles, n=1, cutoff=0.68)
    if hits:
        for hwnd, title in candidates:
            if title.lower() == hits[0]:
                return hwnd, title
    return None


def _force_foreground(win) -> None:
    """Restore and bring a window cleanly to the foreground on Windows 11."""
    hwnd = getattr(win, "_hWnd", None)
    if hwnd and os.name == "nt":
        try:
            _unlock_and_focus_hwnd(int(hwnd))
            return
        except Exception:
            pass
    try:
        if win.isMinimized:
            win.restore()
            time.sleep(0.08)
    except Exception:
        pass
    win.activate()


_last_window_lock = threading.Lock()
_last_non_mivi_window: dict[str, Any] = {"title": "", "process": "", "hwnd": 0}


def get_active_window_context() -> dict[str, Any]:
    """Return {title, process, hwnd} for the foreground app, remembering last non-Mivi window."""
    if os.name != "nt":
        with _last_window_lock:
            return dict(_last_non_mivi_window)
    try:
        import win32gui
        import win32process

        hwnd = int(win32gui.GetForegroundWindow() or 0)
        if not hwnd:
            with _last_window_lock:
                return dict(_last_non_mivi_window)
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
        proc_name = ""
        if pid:
            try:
                proc_name = psutil.Process(int(pid)).name()
            except (psutil.Error, OSError):
                proc_name = ""
        if title.lower() == "mivi" or (pid and int(pid) == os.getpid()):
            with _last_window_lock:
                return dict(_last_non_mivi_window)
        ctx = {"title": title, "process": proc_name, "hwnd": hwnd}
        with _last_window_lock:
            _last_non_mivi_window.clear()
            _last_non_mivi_window.update(ctx)
        return dict(ctx)
    except Exception:
        with _last_window_lock:
            return dict(_last_non_mivi_window)


ACTION_HISTORY_FILE = NOTES_DIR / "action_history.json"
_history_lock = threading.Lock()
_MAX_ACTION_HISTORY = 10


def _load_action_history() -> list[dict[str, Any]]:
    try:
        if not ACTION_HISTORY_FILE.is_file():
            return []
        data = json.loads(ACTION_HISTORY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_action_history(entries: list[dict[str, Any]]) -> None:
    ACTION_HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    ACTION_HISTORY_FILE.write_text(
        json.dumps(entries[-_MAX_ACTION_HISTORY:], indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def _record_file_action(
    action: str,
    moves: list[dict[str, str]],
    created_dirs: list[str] | None = None,
) -> None:
    if not moves:
        return
    entry = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "action": action,
        "moves": moves,
        "created_dirs": list(created_dirs or []),
    }
    with _history_lock:
        entries = _load_action_history()
        entries.append(entry)
        _save_action_history(entries)


def undo_last_file_action() -> tuple[bool, str]:
    """Undo the most recent reversible move_file or organize_folder action safely."""
    with _history_lock:
        entries = _load_action_history()
        if not entries:
            return False, "No recent file move or organize action to undo."
        last = entries.pop()
        _save_action_history(entries)

    action_name = str(last.get("action") or "file action")
    moves = last.get("moves") or []
    created_dirs = last.get("created_dirs") or []
    restored = 0
    skipped: list[str] = []

    for pair in reversed(moves):
        src = Path(str(pair.get("src") or ""))
        dst = Path(str(pair.get("dst") or ""))
        if not dst.exists() and not dst.is_symlink():
            skipped.append(dst.name or str(dst))
            continue
        if src.exists() or src.is_symlink():
            skipped.append(f"{src.name} (already exists)")
            continue
        if not _is_path_allowed(src) or not _is_path_allowed(dst):
            skipped.append(f"{dst.name} (outside allowed dirs)")
            continue
        try:
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
            restored += 1
        except Exception as exc:
            skipped.append(f"{dst.name} ({exc})")

    removed_dirs = 0
    for raw_dir in reversed(created_dirs):
        folder = Path(str(raw_dir))
        try:
            if folder.is_dir() and _is_path_allowed(folder) and not any(folder.iterdir()):
                folder.rmdir()
                removed_dirs += 1
        except OSError:
            continue

    summary = f"Undid {action_name}: restored {restored} file(s)"
    if removed_dirs:
        summary += f", removed {removed_dirs} empty folder(s)"
    if skipped:
        summary += f"; skipped {len(skipped)} ({', '.join(skipped[:3])})"
    return (restored > 0 or not skipped), summary + "."


def _foreground_window_title() -> str:
    """Return the title of the current foreground window on Windows."""
    try:
        import win32gui

        hwnd = win32gui.GetForegroundWindow()
        return (win32gui.GetWindowText(hwnd) or "").strip() if hwnd else ""
    except Exception:
        return ""


def _title_matches_target(fg_title: str, name: str) -> bool:
    title_l = (fg_title or "").strip().lower()
    if not title_l:
        return False
    app_key = _canonical_app_name(name)
    hints = TITLE_HINTS.get(app_key, (app_key,))
    return any(hint and hint in title_l for hint in hints)


def _confirm_app_foreground(
    name: str, verb: str = "opened", timeout_s: float = 2.5
) -> tuple[bool, str]:
    """Poll up to ``timeout_s`` for target foreground focus and report honestly."""
    label = _canonical_app_name(name).title() or name
    deadline = time.monotonic() + max(0.2, float(timeout_s))
    fg = ""
    while True:
        fg = _foreground_window_title()
        if _title_matches_target(fg, name):
            return True, f"Done — {label} is {verb} and focused."
        if time.monotonic() >= deadline:
            break
        time.sleep(0.2)
    if verb == "switched to":
        current = fg or "another window"
        return False, f"Tried to switch to {label}, but {current} is still focused."
    return ToolResult(
        False,
        f"{label} {verb}, but it isn't focused yet.",
        verified=False,
        reason=f"{label} {verb}, but foreground stayed '{fg or 'unknown'}'.",
    )


def _focus_existing_app_window(name: str, timeout_s: float = 2.5) -> tuple[bool, str] | None:
    """If ``name`` already has a visible window, focus it via _unlock_and_focus_hwnd and verify up to 2.5s."""
    app_key = _canonical_app_name(name)
    if not app_key:
        return None
    if os.name == "nt":
        try:
            import win32gui

            best = _find_best_hwnd(app_key)
            if best is None:
                return None
            hwnd, title = best
            _unlock_and_focus_hwnd(hwnd)
            deadline = time.monotonic() + max(0.4, float(timeout_s))
            retried = False
            fg_title = ""
            while True:
                fg_hwnd = int(win32gui.GetForegroundWindow() or 0)
                fg_title = (win32gui.GetWindowText(fg_hwnd) or "").strip() if fg_hwnd else ""
                if fg_hwnd == hwnd or _title_matches_target(fg_title, app_key):
                    label = app_key.title() if len(app_key) <= 14 else title[:24]
                    return ToolResult(True, f"Done — {label} is opened and focused.", verified=True)
                now = time.monotonic()
                if now >= deadline:
                    break
                if not retried and (deadline - now) <= (timeout_s * 0.5):
                    _unlock_and_focus_hwnd(hwnd)
                    retried = True
                time.sleep(0.2)
            label = app_key.title() if len(app_key) <= 14 else title[:24]
            reason = f"Tried to focus {label}, but '{fg_title or 'another window'}' stayed focused."
            return ToolResult(False, reason, verified=False, reason=reason)
        except Exception:
            return None
    wins = _find_matching_windows(app_key)
    if not wins:
        return None
    try:
        _force_foreground(wins[0])
    except Exception:
        return None
    return _confirm_app_foreground(app_key, "opened", timeout_s=timeout_s)


def _find_matching_windows(name: str) -> list[Any]:
    from mivi.tools.native_apps import normalize_app_key

    app_key = _canonical_app_name(name)
    norm_key = normalize_app_key(app_key)
    proc_hints = PROCESS_HINTS.get(app_key, (f"{app_key}.exe", app_key))
    norm_proc_hints = tuple(normalize_app_key(h) for h in proc_hints if h)
    title_hints = TITLE_HINTS.get(app_key, (app_key,))
    norm_title_hints = tuple(normalize_app_key(h) for h in title_hints if h)

    matches: list[Any] = []
    for win in gw.getAllWindows():
        title = (win.title or "").strip()
        if not title:
            continue
        title_l = title.lower()
        title_norm = normalize_app_key(title)
        hwnd = getattr(win, "_hWnd", None)

        # Skip Mivi's own notch pill
        if title_l == "mivi":
            continue

        matched = (
            any(hint in title_l for hint in title_hints)
            or any(nh and nh in title_norm for nh in norm_title_hints)
            or (len(norm_key) >= 4 and norm_key in title_norm)
        )
        if not matched and hwnd:
            try:
                pid = _hwnd_to_pid(hwnd)
                if pid:
                    pname = psutil.Process(pid).name().lower()
                    pnorm = normalize_app_key(pname)
                    matched = (
                        any(h in pname for h in proc_hints)
                        or any(nh and nh in pnorm for nh in norm_proc_hints)
                        or (len(norm_key) >= 4 and norm_key in pnorm)
                    )
                    # Avoid matching desktop shell window for explorer
                    if app_key == "explorer" and title_l in {"program manager", ""}:
                        matched = False
            except (psutil.Error, OSError):
                pass

        if matched:
            matches.append(win)
    return matches


def _is_path_allowed(path: Path) -> bool:
    from mivi.core.safety import is_blocked_secret_path

    if is_blocked_secret_path(path):
        return False
    try:
        resolved = path.resolve()
    except OSError:
        return False
    if is_blocked_secret_path(resolved):
        return False
    for allowed in ALLOWED_DIRS:
        try:
            if resolved.is_relative_to(allowed.resolve()):
                return True
        except (OSError, ValueError):
            continue
    return False


def _resolve_folder_alias(folder: str | None) -> list[Path]:
    """Resolve friendly folder names or explicit paths strictly inside ALLOWED_DIRS."""
    if not folder:
        return [p for p in ALLOWED_DIRS if p.exists()]

    key = folder.strip().lower()
    alias_tokens = {
        "desktop": "desktop",
        "downloads": "downloads",
        "download": "downloads",
        "documents": "documents",
        "docs": "documents",
        "document": "documents",
        "workspace": "workspace",
    }
    if key in alias_tokens:
        token = alias_tokens[key]
        matched = [p for p in ALLOWED_DIRS if p.name.lower() == token and p.exists()]
        if matched:
            return matched
        raise PermissionError(f"Folder '{folder}' was not found on disk.")

    candidate = Path(os.path.expandvars(os.path.expanduser(folder.strip())))
    if not _is_path_allowed(candidate):
        raise PermissionError(f"Folder is outside allowed directories: {folder}")
    if not candidate.is_dir():
        raise FileNotFoundError(f"Folder does not exist: {candidate}")
    return [candidate.resolve()]


def _sanitize_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    if not url:
        raise ValueError("URL is empty")
    if "://" not in url:
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Unsupported or invalid URL: {raw_url}")
    return url


# ---------------------------------------------------------------------------
# Public Tool Functions
# ---------------------------------------------------------------------------

def window_action(name: str, action: str) -> tuple[bool, str]:
    action = (action or "").strip().lower()
    if action not in {"minimize", "maximize", "restore"}:
        return False, "Window action must be minimize, maximize, or restore"
    if not (name or "").strip():
        return False, "Specify a window name"
    try:
        windows = _find_matching_windows(name)
        if not windows:
            return False, f"No window found for {name}"
        win = windows[0]
        getattr(win, action)()
        time.sleep(0.4)
        fg = _foreground_window_title()
        is_min = getattr(win, "isMinimized", None)
        is_max = getattr(win, "isMaximized", None)
        if action == "minimize":
            if (is_min is True) or not _title_matches_target(fg, name):
                return True, f"Done — minimized {name}."
            return True, f"Requested minimize for {name}, but it still appears focused."
        if action == "maximize":
            if (is_max is True) or _title_matches_target(fg, name):
                return True, f"Done — maximized {name}."
            return True, f"Requested maximize for {name}, but it isn't focused yet."
        if (is_min is False) or _title_matches_target(fg, name):
            return True, f"Done — restored {name}."
        return True, f"Requested restore for {name}, but it isn't focused yet."
    except Exception as exc:
        return False, f"Couldn't {action} {name}: {exc}"


def open_folder(folder: str) -> tuple[bool, str]:
    """Open an allowed folder in File Explorer and verify it took focus."""
    try:
        root = _resolve_single_folder(folder)
        os.startfile(str(root))
        time.sleep(0.4)
        fg = _foreground_window_title()
        fg_l = fg.lower()
        if root.name.lower() in fg_l or "file explorer" in fg_l:
            return True, f"Done — opened {root.name} folder."
        return True, f"Opened {root.name} folder, but File Explorer isn't focused yet."
    except (OSError, ValueError) as exc:
        return False, f"Couldn't open folder: {exc}"


def _resolve_single_folder(folder: str) -> Path:
    if not (folder or "").strip():
        raise ValueError("Specify a folder")
    paths = _resolve_folder_alias(folder)
    if not paths:
        raise FileNotFoundError(f"Folder not found: {folder}")
    root = paths[0].resolve()
    if not root.is_dir() or not _is_path_allowed(root):
        raise PermissionError(f"Folder is unavailable or outside allowed directories: {folder}")
    return root


def list_folder(folder: str) -> tuple[bool, str]:
    """List the immediate contents of an allowed folder."""
    try:
        from mivi.core.safety import is_blocked_secret_path

        root = _resolve_single_folder(folder)
        entries = sorted(
            (p for p in root.iterdir() if not is_blocked_secret_path(p)),
            key=lambda p: (not p.is_dir(), p.name.casefold()),
        )
        if not entries:
            return True, f"{root.name} is empty"
        items = [p.name + ("/" if p.is_dir() else "") for p in entries]
        return True, f"{root.name} ({len(items)} items): " + ", ".join(items)
    except (OSError, ValueError) as exc:
        return False, str(exc)


_FILE_TYPES = {
    "Images": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".tiff", ".heic"},
    "Documents": {".pdf", ".doc", ".docx", ".txt", ".md", ".rtf", ".csv", ".xlsx", ".xls", ".ppt", ".pptx"},
    "Videos": {".mp4", ".mkv", ".mov", ".avi", ".webm", ".wmv", ".m4v"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz"},
    "Code": {".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".css", ".java", ".c", ".cpp", ".h",
             ".cs", ".go", ".rs", ".json", ".yaml", ".yml", ".ps1", ".sh", ".sql"},
}


def _is_reparse_point(path: Path) -> bool:
    return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0)
                                     & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def organize_folder(folder: str, dry_run: bool = True,
                    cancel_event: threading.Event | None = None) -> tuple[bool, str]:
    """Group immediate files by extension. Preview by default and never overwrite."""
    try:
        root = _resolve_single_folder(folder)
        moves = []
        recorded_moves: list[dict[str, str]] = []
        created_dirs: list[str] = []
        skipped = []
        from mivi.core.safety import is_blocked_secret_path

        for src in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
            if cancel_event is not None and cancel_event.is_set():
                return False, "Organization canceled"
            if _is_reparse_point(src) or not src.is_file() or is_blocked_secret_path(src):
                continue
            group = next((name for name, extensions in _FILE_TYPES.items()
                          if src.suffix.lower() in extensions), "Others")
            dest_dir = root / group
            if dest_dir.exists() and (_is_reparse_point(dest_dir) or not dest_dir.is_dir()):
                skipped.append(src.name)
                continue
            dest = dest_dir / src.name
            if dest.exists() or dest.is_symlink():
                skipped.append(src.name)
                continue
            if not dry_run:
                existed = dest_dir.exists()
                dest_dir.mkdir(exist_ok=True)
                if not existed:
                    created_dirs.append(str(dest_dir.resolve()))
                if _is_reparse_point(dest_dir) or dest_dir.resolve().parent != root:
                    skipped.append(src.name)
                    continue
                src_resolved = str(src.resolve())
                src.rename(dest)
                recorded_moves.append({"src": src_resolved, "dst": str(dest.resolve())})
            moves.append(f"{src.name} → {group}/")
        if not dry_run and recorded_moves:
            _record_file_action("organize_folder", recorded_moves, created_dirs)
        label = "Preview" if dry_run else "Organized"
        detail = "; ".join(moves) or "no files to move"
        if skipped:
            detail += f"; skipped {len(skipped)} conflicting or unsafe items"
        return True, f"{label}: {detail}"
    except (OSError, ValueError) as exc:
        return False, f"Couldn't organize folder: {exc}"


def quit_assistant(request_quit=None) -> tuple[bool, str]:
    """Request a clean shutdown through the controller."""
    if request_quit is None:
        return False, "Shutdown handler is unavailable"
    request_quit()
    return True, "Quitting Mivi"

def _print_window_image(hwnd: int):
    """Render a Windows window into a bitmap, releasing every GDI handle afterward."""
    from ctypes import wintypes
    from PIL import Image
    import win32gui
    import win32ui

    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        raise RuntimeError("Window has no drawable area")
    window_dc = win32gui.GetWindowDC(hwnd)
    if not window_dc:
        raise RuntimeError("Couldn't acquire window device context")
    memory_dc = bitmap = previous = None
    try:
        source = win32ui.CreateDCFromHandle(window_dc)
        memory_dc = source.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(source, width, height)
        previous = memory_dc.SelectObject(bitmap)
        print_window = ctypes.WinDLL("user32", use_last_error=True).PrintWindow
        print_window.argtypes = (wintypes.HWND, wintypes.HDC, wintypes.UINT)
        print_window.restype = wintypes.BOOL
        if not print_window(hwnd, memory_dc.GetSafeHdc(), 2):  # PW_RENDERFULLCONTENT
            raise RuntimeError("PrintWindow could not render this window")
        return Image.frombuffer("RGB", (width, height), bitmap.GetBitmapBits(True), "raw", "BGRX", 0, 1).copy()
    finally:
        if memory_dc is not None:
            if previous is not None:
                memory_dc.SelectObject(previous)
            memory_dc.DeleteDC()
        if bitmap is not None and bitmap.GetHandle():
            win32gui.DeleteObject(bitmap.GetHandle())
        win32gui.ReleaseDC(hwnd, window_dc)


def _is_near_black(image) -> bool:
    from PIL import ImageStat
    return ImageStat.Stat(image.convert("L")).mean[0] < 5


def _capture_screen_image(mode: str):
    import mss
    from PIL import Image

    hwnd = rect = visible_rect = None
    if mode == "active":
        import win32gui
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd or win32gui.IsIconic(hwnd):
            raise RuntimeError("No visible active window to capture")
        rect = win32gui.GetWindowRect(hwnd)

    with mss.mss() as sct:
        monitor = sct.monitors[0]  # Virtual desktop, including negative monitor coordinates
        shot = sct.grab(monitor)
        image = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        if rect is not None:
            x, y = monitor["left"], monitor["top"]
            intersections = []
            for display in sct.monitors[1:]:
                left = max(rect[0], display["left"])
                top = max(rect[1], display["top"])
                right = min(rect[2], display["left"] + display["width"])
                bottom = min(rect[3], display["top"] + display["height"])
                if right > left and bottom > top:
                    intersections.append((left, top, right, bottom))
            if not intersections:
                raise RuntimeError("Active window is outside the visible desktop")
            left = min(r[0] for r in intersections)
            top = min(r[1] for r in intersections)
            right = max(r[2] for r in intersections)
            bottom = max(r[3] for r in intersections)
            visible_rect = (left, top, right, bottom)
            image = image.crop((left - x, top - y, right - x, bottom - y))

    if hwnd and _is_near_black(image):
        image = _print_window_image(hwnd)
        if rect is not None and visible_rect is not None:
            left, top, right, bottom = visible_rect
            image = image.crop((left - rect[0], top - rect[1], right - rect[0], bottom - rect[1]))
        if _is_near_black(image):
            raise RuntimeError("Windows returned a near-black window capture")
    return image


def take_screenshot(mode: str = "full", save: bool = True) -> tuple[bool, str]:
    """Capture the desktop or foreground window and copy the image to the clipboard."""
    mode = (mode or "full").strip().lower()
    if mode not in {"full", "active"}:
        return False, "Screenshot mode must be full or active"
    try:
        import pyperclipimg
        image = _capture_screen_image(mode)

        path = None
        if save:
            folder = NOTES_DIR / "screenshots"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"screenshot_{datetime.now():%Y%m%d_%H%M%S_%f}.png"
            image.save(path, format="PNG")
        try:
            pyperclipimg.copy(image)
        except Exception as exc:
            suffix = f"; saved to {path}" if path else ""
            return False, f"Couldn't copy screenshot to clipboard: {exc}{suffix}"
        return True, f"Screenshot copied and saved to {path.name}" if path else "Screenshot copied"
    except Exception as exc:
        return False, f"Couldn't capture screenshot: {exc}"


_WEB_CHAT_TARGETS: frozenset[str] = frozenset({
    "gemini", "chatgpt", "codex", "claude", "whatsapp",
})


def _clipboard_has_image() -> bool:
    try:
        import pyperclipimg
        from PIL import Image

        img = pyperclipimg.paste()
        ok = isinstance(img, Image.Image)
        if ok:
            img.close()
        return ok
    except Exception:
        return False


def _focus_web_composer(target_hint: str, is_chrome: bool) -> tuple[bool, str]:
    """Focus a web chat composer via bridge.focus_input -> UIA -> Vision look_and_click."""
    from mivi.core.logger_setup import get_logger

    log = get_logger("tools")
    # (a) Chrome Extension Bridge lightweight focus_input RPC.
    try:
        import mivi.tools.chrome_bridge as chrome_bridge

        if chrome_bridge.is_connected():
            ok, res = chrome_bridge.focus_input(target=target_hint or None)
            if ok:
                log.info("[TOOL] Composer focused via chrome_bridge.focus_input (target=%r)", target_hint)
                return True, "bridge"
            log.info("[TOOL] chrome_bridge.focus_input missed (%s); trying UIA.", res)
    except Exception as exc:
        log.debug("[TOOL] chrome_bridge.focus_input error: %s", exc)

    # (b) UIA composer fallback.
    try:
        import mivi.tools.uia_tools as uia_tools

        for cand in (
            f"{target_hint} prompt" if target_hint else "",
            f"Ask {target_hint.title()}" if target_hint else "",
            "prompt",
            "message",
        ):
            if not cand:
                continue
            found = uia_tools.uia_find_element(cand)
            if found:
                ok_c, _msg = uia_tools.uia_click(cand, confirmed=False)
                if ok_c:
                    log.info("[UIA] Composer focused via UIA (%r)", cand)
                    return True, "uia"
    except Exception as exc:
        log.debug("[UIA] Composer focus error: %s", exc)

    # (c) Vision look_and_click fallback.
    if is_chrome or target_hint:
        try:
            import mivi.tools.vision_tools as vision_tools

            desc = f"the {target_hint} prompt input box" if target_hint else "the chat composer input box"
            ok_v, msg_v = vision_tools.look_and_click(desc, confirmed=False)
            if ok_v:
                log.info("[VISION] Composer focused via look_and_click (%r)", desc)
                return True, "vision"
            return False, f"Couldn't focus composer: {msg_v}"
        except Exception as exc:
            return False, f"Couldn't focus composer: {exc}"
    return False, "No composer target matched."


def paste_screenshot(
    app: str | None = None,
    mode: str = "full",
    press_enter: bool = False,
    cancel_event: threading.Event | None = None,
    *,
    target: str | None = None,
    reuse_clipboard: bool = True,
) -> tuple[bool, str]:
    """Reuse clipboard image by default (or capture fresh), focus composer if web chat, and paste."""
    from mivi.core.logger_setup import get_logger

    log = get_logger("tools")
    if cancel_event is not None and cancel_event.is_set():
        return False, "Canceled"

    source_kind = "clipboard_reused"
    if reuse_clipboard and _clipboard_has_image():
        pass
    else:
        source_kind = "fresh_capture"
        ok, status = take_screenshot(mode=mode, save=False)
        if not ok:
            return False, status

    eff_target = str(target or app or "").strip().lower()
    active = get_active_window_context()
    fg_proc = str(active.get("process") or "").lower()
    is_chrome = fg_proc == "chrome.exe"

    # Focus the target app/window first if explicitly named.
    focus_app = "chrome" if eff_target in _WEB_CHAT_TARGETS else (app or target)
    if focus_app:
        ok_f, status_f = switch_app(focus_app)
        if not ok_f:
            log.info(
                "[TOOL] paste_screenshot | source=%s target=%r composer=False error=%s",
                source_kind, eff_target, status_f,
            )
            return False, status_f
        is_chrome = is_chrome or focus_app.lower() == "chrome"
        if cancel_event is not None:
            if cancel_event.wait(0.25):
                return False, "Canceled"
        else:
            time.sleep(0.25)

    composer_focused = False
    composer_via = "none"
    if eff_target in _WEB_CHAT_TARGETS or is_chrome:
        composer_focused, composer_via = _focus_web_composer(eff_target, is_chrome)
        if eff_target in _WEB_CHAT_TARGETS and not composer_focused:
            log.info(
                "[TOOL] paste_screenshot | source=%s target=%r composer=False via=%s",
                source_kind, eff_target, composer_via,
            )
            return False, composer_via or f"Couldn't focus {eff_target} composer."
        if composer_focused:
            time.sleep(0.12)

    fg_ok, fg_reason, fg_now = _verify_foreground_for_input(target_hint=eff_target or focus_app or "")
    if not fg_ok:
        log.warning(
            "[TOOL] paste_screenshot blocked | source=%s target=%r fg=%r reason=%s",
            source_kind, eff_target, fg_now.get("process", ""), fg_reason,
        )
        return False, fg_reason

    log.info(
        "[TOOL] paste_screenshot | source=%s target_win=%r composer_focused=%s via=%s",
        source_kind,
        str(fg_now.get("title") or fg_now.get("process") or "")[:60],
        composer_focused,
        composer_via,
    )
    try:
        pyautogui.hotkey("ctrl", "v")
        if press_enter:
            time.sleep(0.12)
            if cancel_event is not None and cancel_event.is_set():
                return False, "Canceled before Enter"
            pyautogui.press("enter")
        return True, "Pasted"
    except pyautogui.FailSafeException:
        return False, "Action aborted (PyAutoGUI failsafe triggered)"
    except Exception as exc:
        return False, f"Couldn't paste screenshot: {exc}"


def paste_last_screenshot(app: str | None = None, press_enter: bool = False,
                          cancel_event: threading.Event | None = None) -> tuple[bool, str]:
    """Paste the existing clipboard image without taking another screenshot."""
    if cancel_event is not None and cancel_event.is_set():
        return False, "Canceled"
    try:
        import pyperclipimg
        from PIL import Image

        image = pyperclipimg.paste()
        if not isinstance(image, Image.Image):
            return False, "The clipboard does not contain an image"
        image.close()
    except Exception as exc:
        return False, f"Couldn't read the clipboard image: {exc}"
    return _paste_clipboard_image(app, press_enter, cancel_event)


def _verify_foreground_for_input(
    expected_hwnd: int = 0,
    expected_proc: str = "",
    target_hint: str = "",
) -> tuple[bool, str, dict[str, Any]]:
    """Verify foreground hwnd/process is valid and never Mivi before sending Ctrl+V or Enter."""
    fg = get_active_window_context()
    fg_hwnd = int(fg.get("hwnd") or 0)
    fg_proc = str(fg.get("process") or "").strip().lower()
    fg_title = str(fg.get("title") or "").strip()
    fg_title_l = fg_title.lower()

    if os.name == "nt":
        try:
            import win32gui
            import win32process

            raw_hwnd = int(win32gui.GetForegroundWindow() or 0)
            if raw_hwnd:
                _tid, pid = win32process.GetWindowThreadProcessId(raw_hwnd)
                raw_title = (win32gui.GetWindowText(raw_hwnd) or "").strip()
                if pid == os.getpid() or raw_title.lower() == "mivi":
                    return False, "Refused to send input: Mivi's own window is focused.", fg
                fg_hwnd = raw_hwnd
                fg_title = raw_title
                fg_title_l = raw_title.lower()
                if pid:
                    try:
                        fg_proc = psutil.Process(int(pid)).name().lower()
                    except (psutil.Error, OSError):
                        pass
                fg = {"title": fg_title, "process": fg_proc, "hwnd": fg_hwnd}
            else:
                return False, "Refused to send input: no foreground window is active.", fg
        except ImportError:
            pass
        except Exception as exc:
            return False, f"Refused to send input: foreground check failed ({exc}).", fg

    if expected_hwnd and fg_hwnd and fg_hwnd != int(expected_hwnd):
        return (
            False,
            f"Refused to send input: expected target window, but '{fg_title or fg_proc or 'another window'}' is focused.",
            fg,
        )
    if expected_proc and fg_proc and expected_proc.lower() not in fg_proc:
        return (
            False,
            f"Refused to send input: expected process '{expected_proc}', but '{fg_proc}' is focused.",
            fg,
        )
    hint = str(target_hint or "").strip().lower()
    if hint in {"gemini", "chatgpt", "codex", "chrome"}:
        if (
            fg_proc
            and fg_proc not in {"chrome.exe", "chrome_proxy.exe", "msedge.exe", "brave.exe", "firefox.exe"}
            and hint not in fg_proc
            and hint not in fg_title_l
        ):
            return (
                False,
                f"Refused to send input to '{hint}': '{fg_proc}' ({fg_title or 'untitled'}) is focused instead.",
                fg,
            )
    return True, "", fg


def _paste_clipboard_image(app: str | None, press_enter: bool,
                           cancel_event: threading.Event | None) -> tuple[bool, str]:
    if app:
        ok, status = switch_app(app)
        if not ok:
            return False, status
        if cancel_event is not None:
            if cancel_event.wait(0.3):
                return False, "Canceled"
        else:
            time.sleep(0.3)
    if cancel_event is not None and cancel_event.is_set():
        return False, "Canceled"
    fg_ok, fg_reason, _fg = _verify_foreground_for_input(target_hint=app or "")
    if not fg_ok:
        return False, fg_reason
    try:
        pyautogui.hotkey("ctrl", "v")
        if press_enter:
            time.sleep(0.12)
            if cancel_event is not None and cancel_event.is_set():
                return False, "Canceled before Enter"
            pyautogui.press("enter")
        return True, "Screenshot pasted"
    except pyautogui.FailSafeException:
        return False, "Action aborted (PyAutoGUI failsafe triggered)"
    except Exception as exc:
        return False, f"Couldn't paste screenshot: {exc}"


def open_app(name: str) -> tuple[bool, str]:
    import mivi.tools.native_apps as native_apps

    raw = re.sub(r"\s+", " ", (name or "").strip())
    low = raw.lower()
    if not low:
        return False, "Please specify an app to open."

    # 1. Windows Settings URI map
    uri = native_apps.SETTINGS_URI_MAP.get(low)
    if not uri and "wi fi" in low:
        uri = native_apps.SETTINGS_URI_MAP.get(low.replace("wi fi", "wifi"))
    if uri:
        try:
            os.startfile(uri)
            return _confirm_app_foreground(low if low in TITLE_HINTS else "settings", "opened")
        except OSError as exc:
            return False, f"Couldn't open {raw}: {exc}"

    # 2. SYSTEM_TOOLS_MAP or APP_MAP (preserves custom overrides like Chrome CDP)
    sys_target = native_apps.SYSTEM_TOOLS_MAP.get(low)
    if sys_target:
        try:
            os.startfile(sys_target)
            return _confirm_app_foreground(low, "opened")
        except OSError as exc:
            return False, f"Couldn't open {raw}: {exc}"

    app_key = _canonical_app_name(raw)
    # Focus existing window first (e.g., gemini.exe already open) and verify up to 2.5s.
    if app_key != "chrome" or not CHROME_DEBUG_ENABLED:
        existing_res = _focus_existing_app_window(app_key, timeout_s=2.5)
        if existing_res is not None:
            return existing_res
    if app_key in APP_MAP:
        if app_key in APP_FALLBACK_URLS:
            if app_key != "youtube":
                native = native_apps.find_native_app(app_key, _candidate_exe_paths(app_key))
                if native:
                    try:
                        if native.startswith("shell:AppsFolder\\"):
                            subprocess.Popen(["explorer.exe", native], shell=False)
                        else:
                            os.startfile(native)
                        return _confirm_app_foreground(app_key, "opened")
                    except OSError:
                        pass
            return open_url(APP_FALLBACK_URLS[app_key])

        target = _resolve_launch_target(app_key)
        if not target:
            return False, f"Unknown app: {name}"

        try:
            if app_key == "chrome" and CHROME_DEBUG_ENABLED:
                import mivi.tools.chrome_control as chrome_control
                ok, msg = chrome_control.launch_debug_chrome()
                if not ok:
                    return False, msg
                return _confirm_app_foreground(app_key, "opened")
            elif target.endswith(":"):
                os.startfile(target)
            elif target.lower().endswith(".exe") or Path(target).is_file():
                # Shell launch keeps .cmd (like VS Code CLI) and GUI apps detached cleanly
                os.startfile(target)
            else:
                subprocess.Popen(
                    [target],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            return _confirm_app_foreground(app_key, "opened")
        except OSError as exc:
            return False, f"Couldn't open {name}: {exc}"

    # 3. Fuzzy match against cached Get-StartApps index
    match = native_apps.find_start_app(low)
    if match is not None:
        matched_name, app_id = match
        if app_id and not any(ch in app_id for ch in "\r\n"):
            try:
                subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"], shell=False)
                return _confirm_app_foreground(matched_name, "opened")
            except OSError as exc:
                return False, f"Couldn't open {matched_name}: {exc}"

    # 4. Fallback to shutil.which(name) / Start Menu .lnk scan
    which_hit = shutil.which(raw) or shutil.which(low)
    if which_hit:
        try:
            os.startfile(which_hit)
            return _confirm_app_foreground(low, "opened")
        except OSError as exc:
            return False, f"Couldn't open {raw}: {exc}"

    shortcut = native_apps.find_shortcut(low)
    if shortcut:
        try:
            os.startfile(shortcut)
            return _confirm_app_foreground(low, "opened")
        except OSError as exc:
            return False, f"Couldn't open {raw}: {exc}"

    # Never auto-fallback to Start Menu search (prevents Bing/Edge hijacking).
    reason = f"App '{raw}' not found."
    return ToolResult(False, reason, verified=False, reason=reason, data={})


def open_via_start_search(app_name: str) -> tuple[bool, str]:
    """Open an app directly via live Windows Start Menu search."""
    import mivi.tools.native_apps as native_apps

    return native_apps.open_via_start_search(app_name)


def _close_hwnd(win: Any) -> bool:
    hwnd = getattr(win, "_hWnd", None)
    if hwnd and os.name == "nt":
        try:
            import win32gui

            win32gui.PostMessage(hwnd, 0x0010, 0, 0)  # WM_CLOSE
            return True
        except Exception:
            pass
    try:
        win.close()
        return True
    except Exception:
        return False


def _match_windows_fuzzy(name: str) -> list[Any]:
    app_key = _canonical_app_name(name)
    exact = _find_matching_windows(app_key)
    if exact:
        return exact
    # Collect visible windows for fuzzy title matching when substring misses.
    candidates: list[tuple[str, Any]] = []
    for win in gw.getAllWindows():
        title = (win.title or "").strip()
        if not title or title.lower() == "mivi":
            continue
        if app_key != "chrome" and "google chrome" in title.lower():
            continue
        candidates.append((title.lower(), win))
    titles = [t for t, _ in candidates]
    hits = difflib.get_close_matches(app_key.lower(), titles, n=3, cutoff=0.72)
    matched: list[Any] = []
    for hit in hits:
        for t, win in candidates:
            if t == hit and win not in matched:
                matched.append(win)
    return matched


def _list_visible_chrome_windows() -> list[tuple[int, str]]:
    """Return visible top-level titled Chrome browser (hwnd, title) pairs, skipping helpers."""
    if os.name != "nt":
        return []
    out: list[tuple[int, str]] = []
    try:
        import win32con
        import win32gui

        def _enum(hwnd: int, _extra: Any) -> bool:
            try:
                if not win32gui.IsWindowVisible(hwnd):
                    return True
                title = (win32gui.GetWindowText(hwnd) or "").strip()
                if not title or title.lower() == "mivi":
                    return True
                ex_style = int(win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE))
                if ex_style & win32con.WS_EX_TOOLWINDOW:
                    return True
                left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                if right <= left or bottom <= top:
                    return True
                pid = _hwnd_to_pid(hwnd)
                if not pid or pid == os.getpid():
                    return True
                pname = psutil.Process(pid).name().lower()
                if pname in {"chrome.exe", "chrome_proxy.exe"}:
                    out.append((int(hwnd), title))
            except Exception:
                pass
            return True

        win32gui.EnumWindows(_enum, None)
    except Exception:
        return []
    return out


def close_app(name: str) -> tuple[bool, str]:
    from mivi.tools.native_apps import normalize_app_key

    raw = re.sub(r"\s+", " ", (name or "").strip())
    if not raw:
        return False, "Please specify an app to close."
    app_key = _canonical_app_name(raw)
    norm_key = normalize_app_key(app_key)

    # Dedicated clean multi-window close for Chrome (WM_CLOSE only, skip hidden helpers, verify 2s).
    if app_key == "chrome" and os.name == "nt":
        chrome_hwnds = _list_visible_chrome_windows()
        if chrome_hwnds:
            import win32gui

            sent = 0
            for hwnd, _title in chrome_hwnds:
                try:
                    win32gui.PostMessage(hwnd, 0x0010, 0, 0)  # WM_CLOSE
                    sent += 1
                except Exception:
                    pass
            if sent:
                deadline = time.monotonic() + 2.0
                remaining = chrome_hwnds
                while time.monotonic() < deadline:
                    time.sleep(0.15)
                    remaining = _list_visible_chrome_windows()
                    if not remaining:
                        return True, f"Closed {sent} chrome window(s)."
                return False, f"Sent close to chrome, but {len(remaining)} window(s) remained open."

    # 1. Close matching visible windows cleanly via WM_CLOSE and verify closure.
    windows = _match_windows_fuzzy(app_key)
    if app_key != "chrome":
        windows = [w for w in windows if "google chrome" not in (w.title or "").lower()]
    closed = 0
    for win in windows:
        if _close_hwnd(win):
            closed += 1
    if closed:
        time.sleep(0.35)
        remaining = _match_windows_fuzzy(app_key)
        if app_key != "chrome":
            remaining = [w for w in remaining if "google chrome" not in (w.title or "").lower()]
        if not remaining:
            return True, f"Closed {closed} {app_key} window(s)."
        return False, f"Sent close to {app_key}, but {len(remaining)} window(s) remained open."

    # 2. Fall back to terminating matching psutil processes cleanly using normalized names.
    alias_proc = PROCESS_ALIASES.get(app_key)
    hint_names = {normalize_app_key(h) for h in PROCESS_HINTS.get(app_key, ()) if h}
    if alias_proc:
        hint_names.add(normalize_app_key(alias_proc))
    if norm_key:
        hint_names.add(normalize_app_key(f"{norm_key}.exe"))

    terminated_pids: list[int] = []
    access_denied = False
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            pname = (proc.info.get("name") or "").lower()
            pnorm = normalize_app_key(pname)
            if not pnorm or proc.pid == os.getpid():
                continue
            matched = pnorm in hint_names or (len(norm_key) >= 4 and norm_key in pnorm)
            if not matched:
                continue
            proc.terminate()
            terminated_pids.append(int(proc.pid))
        except psutil.AccessDenied:
            access_denied = True
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            continue
        except psutil.Error:
            continue

    if terminated_pids:
        time.sleep(0.3)
        still_alive = [pid for pid in terminated_pids if psutil.pid_exists(pid)]
        if not still_alive:
            return True, f"Closed {raw}."
        return False, f"Sent terminate to {raw}, but {len(still_alive)} process(es) are still running."
    if access_denied:
        return False, f"Windows requires admin privileges to close {raw}."
    return False, f"No {raw} window or running process found."

_GENERIC_FOCUS_TARGETS: frozenset[str] = frozenset({
    "window", "app", "this", "that", "it", "the window", "this window", "active window",
})


def focus_window(name: str) -> tuple[bool, str]:
    """Reliably focus a matching visible top-level app window on Windows 11 and verify focus."""
    raw_l = re.sub(r"\s+", " ", (name or "").strip().lower())
    if not raw_l or raw_l in _GENERIC_FOCUS_TARGETS:
        return False, "Which app should I focus?"
    app_key = _canonical_app_name(name)
    if not app_key or app_key in _GENERIC_FOCUS_TARGETS:
        return False, "Which app should I focus?"

    if os.name == "nt":
        try:
            import win32gui

            best = _find_best_hwnd(name)
            if best is not None:
                hwnd, title = best
                _unlock_and_focus_hwnd(hwnd)
                time.sleep(0.25)
                fg_hwnd = win32gui.GetForegroundWindow()
                if fg_hwnd != hwnd:
                    # Retry AttachThreadInput focus unlock once if Windows blocked foreground switch.
                    _unlock_and_focus_hwnd(hwnd)
                    time.sleep(0.25)
                    fg_hwnd = win32gui.GetForegroundWindow()
                fg_title = (win32gui.GetWindowText(fg_hwnd) or "").strip() if fg_hwnd else ""
                if fg_hwnd == hwnd or _title_matches_target(fg_title, app_key):
                    label = app_key.title() if len(app_key) <= 14 else title[:24]
                    return True, f"Switched to {label}"
                return False, f"Tried to switch to {title}, but {fg_title or 'another window'} is still focused."
        except ImportError:
            pass
        except Exception as exc:
            print(f"[FOCUS] Win32 focus fallback ({exc})")

    windows = _find_matching_windows(name)
    if not windows:
        return False, f"No open window found for {name}."

    win = windows[0]
    try:
        _force_foreground(win)
        return _confirm_app_foreground(app_key, "switched to")
    except Exception as exc:
        return False, f"Couldn't switch to {name}: {exc}"


def switch_app(name: str) -> tuple[bool, str]:
    return focus_window(name)


def open_url(url: str) -> tuple[bool, str]:
    try:
        clean_url = _sanitize_url(url)
        host = urlparse(clean_url).netloc
        # Prefer Chrome Extension Bridge on the user's real Chrome profile (never Start Menu).
        try:
            import mivi.tools.chrome_bridge as chrome_bridge

            if chrome_bridge.is_connected():
                ok_b, res_b = chrome_bridge.new_tab(clean_url)
                if ok_b:
                    chrome_wins = _find_matching_windows("chrome")
                    if chrome_wins:
                        try:
                            _force_foreground(chrome_wins[0])
                        except Exception:
                            pass
                    return ToolResult(
                        True,
                        f"Opened {host} in Chrome.",
                        verified=True,
                        data={"url": clean_url, "via": "chrome_bridge", "tab": res_b},
                    )
        except Exception:
            pass
        webbrowser.open(clean_url, new=2)
        return ToolResult(True, f"Opening {host}...", verified=True, data={"url": clean_url, "via": "webbrowser"})
    except Exception as exc:
        return ToolResult(False, f"Invalid URL: {exc}", verified=False, reason=f"Invalid URL: {exc}")


def _close_named_chrome_tab(windows, target: str, cancel_event=None, close=True) -> tuple[bool, str]:
    """Close only a tab whose visible Chrome title matches the requested website."""
    needle = target.strip().lower()
    if needle.startswith("google "):
        needle = needle[7:].strip()
    if not needle:
        return False, "No website specified"
    for win in windows:
        _force_foreground(win)
        time.sleep(0.15)
        moved = 0
        original_title = (win.title or "").lower()
        for _ in range(50):
            if cancel_event is not None and cancel_event.is_set():
                return False, "Canceled"
            title = (win.title or "").lower()
            if needle in title:
                if close:
                    pyautogui.hotkey("ctrl", "w")
                return True, f"{'Closed' if close else 'Switched to'} {target} tab"
            pyautogui.hotkey("ctrl", "tab")
            moved += 1
            time.sleep(0.15)
            if (win.title or "").lower() == original_title:
                break
        # Restore the tab that was selected before searching this window.
        for _ in range(moved):
            if cancel_event is not None and cancel_event.is_set():
                return False, "Canceled"
            pyautogui.hotkey("ctrl", "shift", "tab")
    return False, f"No Chrome tab found for {target}"


def chrome_tab_action(action: str, target: str | None = None,
                      cancel_event: threading.Event | None = None) -> tuple[bool, str]:
    act = (action or "").strip().lower()
    if act in {"close_all", "close_all_tabs"}:
        try:
            import mivi.tools.chrome_bridge as chrome_bridge

            if chrome_bridge.is_connected():
                ok_all, res_all = chrome_bridge.close_all_tabs()
                if ok_all:
                    closed_n = res_all.get("closed") if isinstance(res_all, dict) else None
                    msg = f"Closed {closed_n} tab(s)." if closed_n else "Closed all tabs."
                    return True, msg
                return False, str(res_all)
        except Exception as exc:
            return False, f"Couldn't close all tabs: {exc}"
        return close_app("chrome")

    if act in {"close_current"} or (act in {"close", "close_tab"} and not target):
        try:
            import mivi.tools.chrome_bridge as chrome_bridge

            if chrome_bridge.is_connected():
                ok_cur, res_cur = chrome_bridge.close_tab(current=True)
                if ok_cur:
                    return True, "Closed Chrome tab."
                return False, str(res_cur)
        except Exception:
            pass
        # Fallback Ctrl+W ONLY when Chrome is already focused.
        fg_now = get_active_window_context()
        if str(fg_now.get("process") or "").strip().lower() in {"chrome.exe", "chrome_proxy.exe"}:
            pyautogui.hotkey("ctrl", "w")
            return True, "Closed Chrome tab."
        return False, "Chrome is not focused and the extension bridge is disconnected."

    if act in {"close", "switch"} and target:
        import mivi.tools.chrome_control as chrome_control
        import mivi.tools.chrome_bridge as chrome_bridge
        if chrome_bridge.is_connected() or (CHROME_DEBUG_ENABLED and chrome_control.is_debug_port_open()):
            chrome_control.tab_action(act, target)
            return True, f"{'Closed' if act == 'close' else 'Switched to'} {target} tab."
    chrome_windows = _find_matching_windows("chrome")

    if act in {"close", "close_tab", "switch"} and target:
        if not chrome_windows:
            return False, "No Chrome window is open"
        return _close_named_chrome_tab(chrome_windows, target, cancel_event, close=act != "switch")

    # Launch Chrome directly with URL (and debugging) if not open yet
    if not chrome_windows:
        if target:
            try:
                clean_url = _sanitize_url(target)
                if CHROME_DEBUG_ENABLED:
                    import mivi.tools.chrome_control as chrome_control
                    ok, msg = chrome_control.launch_debug_chrome(clean_url)
                    if ok:
                        return True, msg
                chrome_path = _resolve_launch_target("chrome")
                if chrome_path:
                    subprocess.Popen([chrome_path, clean_url], shell=False)
                else:
                    webbrowser.open(clean_url, new=2)
                return True, f"Opening {urlparse(clean_url).netloc} in Chrome..."
            except Exception as exc:
                return False, f"Couldn't open URL in Chrome: {exc}"
        return open_app("chrome") if act in {"new", "new_tab", "open", "url", "navigate"} else (
            False, "No Chrome window is open.")

    # Focus Chrome before sending tab shortcuts
    try:
        _force_foreground(chrome_windows[0])
        time.sleep(0.12)
    except Exception as exc:
        return False, f"Couldn't focus Chrome: {exc}"

    if act in {"new", "new_tab", "open", "url", "navigate"}:
        pyautogui.hotkey("ctrl", "t")
        if target:
            time.sleep(0.12)
            # If target looks like a URL sanitize it; otherwise type as search
            text_to_enter = target.strip()
            if "." in text_to_enter and " " not in text_to_enter:
                try:
                    text_to_enter = _sanitize_url(text_to_enter)
                except ValueError:
                    pass
            pyperclip.copy(text_to_enter)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.06)
            pyautogui.press("enter")
            return True, f"Opened {target} in new tab"
        return True, "Opened new Chrome tab"

    if act in {"close", "close_tab"}:
        pyautogui.hotkey("ctrl", "w")
        return True, "Closed Chrome tab"

    if act in {"next", "next_tab"}:
        pyautogui.hotkey("ctrl", "tab")
        return True, "Switched to next tab"

    if act in {"prev", "previous", "prev_tab"}:
        pyautogui.hotkey("ctrl", "shift", "tab")
        return True, "Switched to previous tab"

    if act in {"reopen", "restore", "undo"}:
        pyautogui.hotkey("ctrl", "shift", "t")
        return True, "Reopened last closed tab"

    return False, f"Unknown Chrome tab action: {action}"


def _sanitize_target_hint(raw_target: str | None) -> str:
    """Strip placeholder tokens like '[active_window]' so UIA/Vision never search for literal brackets."""
    cleaned = re.sub(r"\s+", " ", str(raw_target or "").strip()).lower()
    if cleaned in {"[active_window]", "active_window", "active window", "[current_window]", "current_window", "current window", "none", "null"}:
        return ""
    if cleaned.startswith("[") and cleaned.endswith("]"):
        return ""
    return cleaned


def _looks_like_domain_url(text: str) -> bool:
    s = (text or "").strip()
    if not s or " " in s:
        return False
    m = re.fullmatch(r"(?:https?://)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[^\s]*)?", s, re.IGNORECASE)
    if not m:
        return False
    return not any(s.lower().endswith(ext) for ext in (".exe", ".lnk", ".msi", ".bat", ".cmd", ".ps1", ".py", ".txt", ".pdf", ".docx", ".xlsx", ".csv", ".png", ".jpg"))


def _try_browser_prompt_input(
    content: str,
    press_enter: bool,
    target_hint: str,
    is_chrome: bool,
    *,
    allow_bridge: bool = True,
    bridge_target: str | None = None,
    foreground_title: str = "",
) -> tuple[bool, str] | None:
    """Try (a) Chrome extension type_in_page, (b) UIA fill, (c) Vision prompt click."""
    from mivi.core.logger_setup import get_logger

    log = get_logger("tools")
    target_hint = _sanitize_target_hint(target_hint)
    # (a) Chrome Extension Bridge direct DOM insertion (Angular/React/Quill safe).
    if allow_bridge:
        try:
            import mivi.tools.chrome_bridge as chrome_bridge

            if chrome_bridge.is_connected():
                kwargs: dict[str, Any] = {"press_enter": press_enter}
                if bridge_target:
                    kwargs["target"] = bridge_target
                if foreground_title:
                    kwargs["foreground_title"] = foreground_title
                ok, res = chrome_bridge.type_in_page(content, **kwargs)
                if ok:
                    preview = content if len(content) <= 28 else content[:25] + "..."
                    log.info("[TOOL] type_text handled via (a) chrome_bridge.type_in_page (target=%r)", bridge_target or target_hint)
                    return True, f"Typed: {preview}"
                log.info("[TOOL] (a) chrome_bridge.type_in_page missed (%s); trying UIA.", res)
        except Exception as exc:
            log.debug("[TOOL] chrome_bridge.type_in_page error: %s", exc)

    # (b) Local Windows UI Automation EditControl fill.
    try:
        import mivi.tools.uia_tools as uia_tools

        candidates = []
        if target_hint:
            candidates.append(f"{target_hint} prompt")
            candidates.append(f"Ask {target_hint.title()}")
        candidates.extend(("prompt", "message", "Ask Gemini", "Ask anything"))
        for field_name in candidates:
            ok, msg = uia_tools.uia_fill_field(field_name, content)
            if ok:
                if press_enter:
                    time.sleep(0.08)
                    pyautogui.press("enter")
                preview = content if len(content) <= 28 else content[:25] + "..."
                log.info("[UIA] type_text handled via (b) uia_fill_field (%r)", field_name)
                return True, f"Typed: {preview}"
            if msg.startswith("Paused:"):
                return False, msg
    except Exception as exc:
        log.debug("[UIA] type_text uia_fill_field error: %s", exc)

    # (c) On-demand Vision click to focus the prompt box before raw Ctrl+V fallback.
    if is_chrome or target_hint:
        try:
            import mivi.tools.vision_tools as vision_tools

            click_target = f"the {target_hint} prompt input box" if target_hint else "the main prompt input box"
            ok, msg = vision_tools.look_and_click(click_target, confirmed=False)
            if ok:
                log.info("[VISION] type_text focused composer via (c) look_and_click (%r)", click_target)
                time.sleep(0.15)
                return None
            log.info("[VISION] (c) look_and_click missed (%s); falling back to Ctrl+V.", msg)
        except Exception as exc:
            log.debug("[VISION] type_text look_and_click error: %s", exc)
    return None


def type_text(
    text: str,
    press_enter: bool = False,
    target: str | None = None,
) -> tuple[bool, str]:
    from mivi.core.logger_setup import get_logger

    log = get_logger("tools")
    content = str(text or "")
    if not content:
        return False, "Nothing to type"

    target_hint = _sanitize_target_hint(target)
    active_win = get_active_window_context()
    proc = str(active_win.get("process") or "").lower()
    title = str(active_win.get("title") or "")
    title_l = title.lower()
    is_chrome = proc in {"chrome.exe", "chrome_proxy.exe", "msedge.exe"}
    if not target_hint:
        for site in ("gemini", "chatgpt", "codex"):
            if site in title_l:
                target_hint = site
                break
    fg_matches_target = bool(target_hint and target_hint in title_l)

    # In Chrome, typing a bare URL/domain with Enter navigates via new_tab/open_url or Ctrl+L address bar.
    if is_chrome and press_enter and _looks_like_domain_url(content):
        if target_hint not in {"gemini", "chatgpt", "codex"}:
            nav_url = content.strip() if content.strip().startswith(("http://", "https://")) else f"https://{content.strip()}"
            try:
                import mivi.tools.chrome_bridge as chrome_bridge
                if chrome_bridge.is_connected():
                    return open_url(nav_url)
            except Exception:
                pass
            try:
                pyperclip.copy(nav_url)
                pyautogui.hotkey("ctrl", "l")
                time.sleep(0.10)
                pyautogui.hotkey("ctrl", "v")
                time.sleep(0.08)
                pyautogui.press("enter")
                return ToolResult(True, f"Navigated to {nav_url}", verified=True, data={"url": nav_url, "via": "ctrl+l"})
            except Exception as exc:
                return ToolResult(False, f"Address-bar navigation failed: {exc}", verified=False, reason=str(exc))

    # When targeting Chrome or a chat site (Gemini/ChatGPT/Codex), prefer DOM/UIA/Vision focus first.
    # If a standalone PWA window (e.g. gemini.exe) is already foreground, keep focus there instead of jumping to Chrome!
    if is_chrome or target_hint in {"gemini", "chatgpt", "codex", "chrome"}:
        standalone_pwa_fg = bool(fg_matches_target and not is_chrome and target_hint in {"gemini", "chatgpt", "codex"})
        bridge_target = None if (fg_matches_target and is_chrome) else (target_hint or None)
        handled = _try_browser_prompt_input(
            content,
            press_enter,
            target_hint,
            is_chrome,
            allow_bridge=not standalone_pwa_fg,
            bridge_target=bridge_target,
            foreground_title=title if (fg_matches_target and is_chrome) else "",
        )
        if handled is not None:
            return handled

    # Preserve non-text clipboard items (images/files) by typing directly via Win32 SendInput Unicode.
    if clipboard_has_non_text():
        fg_ok, fg_reason, _fg_now = _verify_foreground_for_input(target_hint=target_hint)
        if not fg_ok and target_hint:
            focus_ok, _focus_msg = focus_window("chrome" if target_hint in {"gemini", "chatgpt", "codex"} else target_hint)
            if focus_ok:
                time.sleep(0.15)
                fg_ok, fg_reason, _fg_now = _verify_foreground_for_input(target_hint=target_hint)
        if not fg_ok:
            log.warning("[TOOL] type_text blocked before Unicode SendInput: %s", fg_reason)
            return False, fg_reason
        if is_chrome or target_hint:
            time.sleep(0.15)
        ok_uni, uni_msg = send_unicode_text(content)
        if ok_uni:
            if press_enter:
                pyautogui.press("enter")
            preview = content if len(content) <= 28 else content[:25] + "..."
            return True, f"Typed: {preview}"
        return False, uni_msg

    try:
        prev_clip = pyperclip.paste()
    except Exception:
        prev_clip = None

    try:
        if is_chrome or target_hint:
            # Ensure Chrome/target window accepts keyboard input before Ctrl+V.
            time.sleep(0.15)
        pyperclip.copy(content)
        time.sleep(0.05)
        try:
            clip_len = len(pyperclip.paste() or "")
            clip_ok = clip_len >= len(content)
        except Exception:
            clip_len = -1
            clip_ok = False
        fg_ok, fg_reason, fg_now = _verify_foreground_for_input(target_hint=target_hint)
        if not fg_ok and target_hint:
            # Retry focusing the intended target window once briefly before giving up.
            focus_ok, _focus_msg = focus_window("chrome" if target_hint in {"gemini", "chatgpt", "codex"} else target_hint)
            if focus_ok:
                time.sleep(0.15)
                fg_ok, fg_reason, fg_now = _verify_foreground_for_input(target_hint=target_hint)
        if not fg_ok:
            log.warning("[TOOL] type_text blocked before Ctrl+V: %s", fg_reason)
            return False, fg_reason
        log.info(
            "[TOOL] type_text Ctrl+V | target=%r fg_hwnd=%s fg_proc=%r fg_title=%r clip_len=%d clip_ok=%s press_enter=%s",
            target_hint,
            fg_now.get("hwnd", 0),
            fg_now.get("process", ""),
            str(fg_now.get("title", ""))[:60],
            clip_len,
            clip_ok,
            bool(press_enter),
        )
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.12)
        if press_enter:
            pyautogui.press("enter")
        preview = content if len(content) <= 28 else content[:25] + "..."
        return True, f"Typed: {preview}"
    except Exception as exc:
        return False, f"Typing failed: {exc}"
    finally:
        # Always restore the user's previous clipboard text around synthetic pastes.
        if prev_clip is not None:
            time.sleep(0.15)
            try:
                pyperclip.copy(prev_clip)
            except Exception:
                pass


def press_key(key: str) -> tuple[bool, str]:
    raw = (key or "").strip().lower()
    if not raw:
        return False, "No key specified"

    parts = [KEY_ALIASES.get(p.strip(), p.strip()) for p in raw.split("+") if p.strip()]
    if not parts:
        return False, f"Invalid key: {key}"

    valid_keys = set(pyautogui.KEYBOARD_KEYS)
    invalid = [p for p in parts if p not in valid_keys]
    if invalid:
        return False, f"Unsupported key: {', '.join(invalid)}"

    try:
        if len(parts) == 1:
            pyautogui.press(parts[0])
        else:
            pyautogui.hotkey(*parts)
        return True, f"Pressed {'+'.join(parts)}"
    except Exception as exc:
        return False, f"Key press failed: {exc}"


def save_note(text: str, title: str | None = None) -> tuple[bool, str]:
    body = (text or "").strip()
    if not body:
        return False, "Note text is empty"

    try:
        NOTES_DIR.mkdir(parents=True, exist_ok=True)
        now = datetime.now()
        note_file = NOTES_DIR / f"{now.strftime('%Y-%m-%d')}.md"
        timestamp = now.strftime("%H:%M")
        heading = f"## {timestamp} — {title.strip()}" if title and title.strip() else f"## {timestamp}"
        entry = f"\n{heading}\n\n{body}\n"

        if not note_file.exists():
            note_file.write_text(f"# Mivi Notes — {now.strftime('%Y-%m-%d')}\n{entry}", encoding="utf-8")
        else:
            with note_file.open("a", encoding="utf-8") as fh:
                fh.write(entry)

        return True, f"Saved note to {note_file.name}"
    except OSError as exc:
        return False, f"Couldn't save note: {exc}"


def search_files(
    query: str,
    folder: str | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[bool, str]:
    term = (query or "").strip().lower()
    if not term:
        return False, "Search query is empty"

    try:
        roots = _resolve_folder_alias(folder)
    except (PermissionError, FileNotFoundError) as exc:
        return False, str(exc)

    matches: list[Path] = []
    max_results = 15

    for root in roots:
        if cancel_event is not None and cancel_event.is_set():
            return False, "Search canceled"
        for dirpath, dirnames, filenames in os.walk(root):
            if cancel_event is not None and cancel_event.is_set():
                return False, "Search canceled"
            dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_SEARCH_DIRS]
            base = Path(dirpath)
            for fname in filenames:
                if term in fname.lower():
                    candidate = base / fname
                    from mivi.core.safety import is_blocked_secret_path

                    if is_blocked_secret_path(candidate):
                        continue
                    matches.append(candidate)
                    if len(matches) >= max_results:
                        break
            if len(matches) >= max_results:
                break
        if len(matches) >= max_results:
            break

    if not matches:
        where = folder or "allowed folders"
        return False, f"No files matching '{query}' in {where}"

    print(f"[FILES] Matches for '{query}':")
    for p in matches:
        print(f"  - {p}")

    if len(matches) == 1:
        return True, f"Found {matches[0].name} in {matches[0].parent.name}"
    return True, f"Found {len(matches)} files; top match: {matches[0].name}"


def open_file(path: str, app: str | None = None) -> tuple[bool, str]:
    raw = (path or "").strip()
    if not raw:
        return False, "No file path specified"

    target = Path(os.path.expandvars(os.path.expanduser(raw)))
    if not _is_path_allowed(target):
        return False, "Access denied: path is outside allowed folders"
    if not target.exists():
        return False, f"File not found: {target.name}"

    try:
        if app:
            app_key = _canonical_app_name(app)
            if app_key not in APP_MAP:
                return False, f"Unknown app: {app}"
            exe = _resolve_launch_target(app_key)
            if not exe or exe.endswith(":"):
                return False, f"Cannot open file with '{app}'"
            subprocess.Popen([exe, str(target.resolve())])
            return True, f"Opened {target.name} in {app_key.title()}"
        os.startfile(str(target.resolve()))
        return True, f"Opened {target.name}"
    except Exception as exc:
        return False, f"Couldn't open file: {exc}"


def trash_file(path: str, confirmed: bool = False) -> tuple[bool, str]:
    """Move a file or folder inside ALLOWED_DIRS to the Recycle Bin via send2trash."""
    if confirmed is not True:
        return False, "Refused to delete: explicit confirmation is required."
    raw = (path or "").strip()
    if not raw:
        return False, "No file path specified."
    target = Path(os.path.expandvars(os.path.expanduser(raw)))
    if not _is_path_allowed(target):
        return False, "Access denied: path is outside allowed folders."
    try:
        resolved = target.resolve()
    except OSError as exc:
        return False, f"Invalid path: {exc}"
    if any(resolved == root.resolve() for root in ALLOWED_DIRS if root.exists()):
        return False, "Refused to delete a top-level allowed folder."
    if not target.exists() and not target.is_symlink():
        return False, f"Path not found: {target.name}"
    try:
        from send2trash import send2trash

        send2trash(str(target))
        return True, f"Moved {target.name} to the Recycle Bin."
    except ImportError:
        return False, "send2trash is not installed. Run `pip install send2trash`."
    except Exception as exc:
        return False, f"Couldn't move {target.name} to Recycle Bin: {exc}"


def empty_recycle_bin(confirmed: bool = False) -> tuple[bool, str]:
    """Empty the Windows Recycle Bin ONLY when ``confirmed`` is strictly ``True``."""
    if confirmed is not True:
        return False, "Refused to empty Recycle Bin: explicit confirmation is required."
    if os.name != "nt":
        return False, "Empty Recycle Bin is only supported on Windows."
    try:
        # SHERB_NOCONFIRMATION | SHERB_NOPROGRESSUI | SHERB_NOSOUND
        hr = ctypes.windll.shell32.SHEmptyRecycleBinW(None, None, 0x0001 | 0x0002 | 0x0004)
        if hr == 0:
            return True, "Recycle Bin emptied."
        # E_UNEXPECTED (-2147418113) is returned when the Recycle Bin is already empty.
        if hr in (-2147418113, 0x8000FFFF):
            return True, "Recycle Bin is already empty."
        return False, f"Couldn't empty Recycle Bin (HRESULT {hr})."
    except Exception as exc:
        return False, f"Couldn't empty Recycle Bin: {exc}"


def move_file(src: str, dst_folder: str) -> tuple[bool, str]:
    raw_src = (src or "").strip()
    raw_dst = (dst_folder or "").strip()
    if not raw_src or not raw_dst:
        return False, "Source and destination folder are required"

    src_path = Path(os.path.expandvars(os.path.expanduser(raw_src)))
    if not _is_path_allowed(src_path):
        return False, "Access denied: source is outside allowed folders"
    if not src_path.exists():
        return False, f"Source not found: {src_path.name}"

    try:
        dst_dirs = _resolve_folder_alias(raw_dst)
    except (PermissionError, FileNotFoundError) as exc:
        return False, str(exc)

    target_dir = dst_dirs[0]
    if not _is_path_allowed(target_dir):
        return False, "Access denied: destination is outside allowed folders"

    dst_path = target_dir / src_path.name
    if dst_path.exists():
        return False, f"Skipped: {src_path.name} already exists in {target_dir.name}"

    try:
        src_resolved = str(src_path.resolve())
        shutil.move(src_resolved, str(dst_path))
        _record_file_action("move_file", [{"src": src_resolved, "dst": str(dst_path.resolve())}], [])
        return True, f"Moved {src_path.name} to {target_dir.name}"
    except Exception as exc:
        return False, f"Couldn't move file: {exc}"


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------

# Text stays in memory only. Image clipboard contents are left untouched.
clipboard_history = deque(maxlen=10)
_clipboard_lock = threading.Lock()
_timers = set()
_timers_lock = threading.Lock()


class ClipboardMonitor:
    """Poll clipboard changes in a daemon thread without blocking the UI."""

    def __init__(self):
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="MiviClipboard")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _run(self):
        previous_sequence = None
        while not self._stop.is_set():
            try:
                sequence = ctypes.windll.user32.GetClipboardSequenceNumber()
                if sequence != previous_sequence:
                    value = pyperclip.paste()
                    if isinstance(value, str) and value.strip():
                        with _clipboard_lock:
                            if value in clipboard_history:
                                clipboard_history.remove(value)
                            clipboard_history.appendleft(value)
                    previous_sequence = sequence
            except Exception:
                # The clipboard can be temporarily locked by another application.
                pass
            self._stop.wait(0.4)


def _project_path(name: str) -> Path:
    project = PROJECTS_MAP.get((name or "").strip().lower())
    if not project:
        raise ValueError("Unknown project. Choose a name from PROJECTS_MAP.")
    path = Path(project["path"]).resolve()
    if not path.is_dir():
        raise ValueError(f"Project folder does not exist: {path}")
    return path


def open_project(name: str) -> tuple[bool, str]:
    path = _project_path(name)
    for app in ("antigravity", "vscode"):
        target = _resolve_launch_target(app)
        # Launch executables directly. Batch files would invoke a shell.
        if target and Path(target).is_file() and Path(target).suffix.lower() == ".exe":
            subprocess.Popen([target, str(path)], shell=False)
            return True, f"Opened {name} in {app}."
        executable = shutil.which("antigravity.exe" if app == "antigravity" else "Code.exe")
        if executable and Path(executable).suffix.lower() == ".exe":
            subprocess.Popen([executable, str(path)], shell=False)
            return True, f"Opened {name} in {app}."
    return False, "Antigravity or VS Code executable was not found."


def _port_listeners(port: int) -> set[int]:
    listeners = set()
    for connection in psutil.net_connections(kind="tcp"):
        if (connection.status == psutil.CONN_LISTEN and connection.laddr
                and connection.laddr.port == port
                and connection.laddr.ip in {"127.0.0.1", "::1", "0.0.0.0", "::"}):
            if connection.pid is None:
                raise ValueError("The listening process cannot be identified.")
            listeners.add(connection.pid)
    return listeners


def kill_port(port: int, confirm=None, cancel_event=None) -> tuple[bool, str]:
    port = int(port)
    if not 1 <= port <= 65535:
        return False, "Port must be between 1 and 65535."
    pids = _port_listeners(port)
    if len(pids) != 1:
        return False, "No listener found." if not pids else "Multiple listeners found; no process stopped."
    pid = next(iter(pids))
    if pid <= 4 or pid == os.getpid():
        return False, "Refusing to stop a system or assistant process."
    process = psutil.Process(pid)
    identity = process.create_time()
    name = process.name()
    if not confirm or not confirm(f"Terminate {name} (PID {pid}) listening on port {port}?", cancel_event):
        return False, "Process termination canceled."
    if cancel_event and cancel_event.is_set():
        return False, "Canceled."
    if _port_listeners(port) != {pid} or psutil.Process(pid).create_time() != identity:
        return False, "The listener changed; no process stopped."
    process.terminate()
    return True, f"Sent termination to {name} on port {port}."


def _git(path: Path, *args: str, timeout=20):
    return subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=path,
                          capture_output=True, text=True, timeout=timeout, shell=False)


def _git_project(project: str) -> Path:
    path = _project_path(project)
    root = _git(path, "rev-parse", "--show-toplevel")
    if root.returncode or Path(root.stdout.strip()).resolve() != path:
        raise ValueError("The mapped project must be the root of a Git repository.")
    return path


def git_status(project: str) -> tuple[bool, str]:
    result = _git(_git_project(project), "status", "-s")
    return (True, result.stdout.strip() or "Working tree clean.") if result.returncode == 0 else (
        False, result.stderr.strip() or "Git status failed.")


def git_quick_commit(project: str, message: str, confirm=None, cancel_event=None) -> tuple[bool, str]:
    path = _git_project(project)
    message = (message or "").strip()
    if not message or len(message) > 200 or "\n" in message or "\r" in message:
        return False, "Provide a single-line commit message of at most 200 characters."
    status = _git(path, "status", "-s")
    if status.returncode:
        return False, status.stderr.strip() or "Git status failed."
    if not status.stdout.strip():
        return False, "Working tree clean."
    question = (f"Stage all changes and commit in {project} with message {message!r}? "
                f"Git hooks may run.\n\n{status.stdout[:1500]}")
    if not confirm or not confirm(question, cancel_event):
        return False, "Commit canceled."
    if cancel_event and cancel_event.is_set():
        return False, "Canceled."
    current = _git(path, "status", "-s")
    if current.returncode or current.stdout != status.stdout:
        return False, "The working tree changed during confirmation; review and retry."
    staged = _git(path, "add", "-A", "--", ".", timeout=60)
    if staged.returncode:
        return False, staged.stderr.strip() or "Staging failed."
    if cancel_event and cancel_event.is_set():
        return False, "Canceled after staging; changes remain staged."
    result = _git(path, "commit", "-m", message, timeout=60)
    return (True, f"Committed changes in {project}.") if result.returncode == 0 else (
        False, result.stderr.strip() or result.stdout.strip() or "Commit failed; changes remain staged.")


def _paste_text(value: str, cancel_event=None) -> tuple[bool, str]:
    if cancel_event and cancel_event.is_set():
        return False, "Canceled."
    fg_ok, fg_reason, _fg = _verify_foreground_for_input()
    if not fg_ok:
        return False, fg_reason
    pyperclip.copy(value)
    pyautogui.hotkey("ctrl", "v")
    return True, "Pasted text."


def paste_from_history(index: int, cancel_event=None) -> tuple[bool, str]:
    index = int(index)
    with _clipboard_lock:
        if not 1 <= index <= len(clipboard_history):
            return False, "That clipboard history entry is unavailable."
        value = clipboard_history[index - 1]
    return _paste_text(value, cancel_event)


def insert_snippet(name: str, cancel_event=None) -> tuple[bool, str]:
    examples = {
        "email": "Hi,\n\nI hope you're doing well.\n\nBest regards,",
        "whatsapp_followup": "Hi! Just following up on our conversation. Please let me know when you have a moment.",
        "signature": "Best regards",
    }
    try:
        with SNIPPETS_FILE.open("x", encoding="utf-8") as file:
            json.dump(examples, file, indent=2, ensure_ascii=False)
    except FileExistsError:
        pass
    snippets = json.loads(SNIPPETS_FILE.read_text(encoding="utf-8"))
    value = snippets.get((name or "").strip().lower()) if isinstance(snippets, dict) else None
    if not isinstance(value, str) or not value:
        return False, "Snippet not found."
    return _paste_text(value, cancel_event)


def transform_selected_text(instruction: str, transform=None, cancel_event=None) -> tuple[bool, str]:
    if not transform or not (instruction or "").strip():
        return False, "A rewrite instruction and provider are required."
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    foreground = user32.GetForegroundWindow()
    if not foreground:
        return False, "No foreground window is available."
    sequence = user32.GetClipboardSequenceNumber()
    pyautogui.hotkey("ctrl", "c")
    time.sleep(0.2)
    if user32.GetClipboardSequenceNumber() == sequence:
        return False, "No selected text was copied."
    selected = pyperclip.paste()
    if not isinstance(selected, str) or not selected.strip() or len(selected) > 12000:
        return False, "Select text of at most 12,000 characters."
    result = transform(selected, instruction, cancel_event)
    if not isinstance(result, str) or not result.strip():
        return False, "The rewrite failed; selection was left unchanged."
    if user32.GetForegroundWindow() != foreground:
        return False, "The active window changed; the rewrite was not pasted."
    return _paste_text(result, cancel_event)


def system_status() -> tuple[bool, str]:
    memory = psutil.virtual_memory().percent
    cpu = psutil.cpu_percent(interval=0.1)
    processes = []
    for process in psutil.process_iter(["name", "memory_info"]):
        try:
            info = process.info
            if info["memory_info"]:
                processes.append((info["memory_info"].rss, info["name"] or str(process.pid)))
        except (psutil.Error, KeyError):
            continue
    top = ", ".join(f"{name} ({rss / 1024**2:.0f} MB)" for rss, name in sorted(processes, reverse=True)[:3])
    return True, f"RAM {memory:.0f}%, CPU {cpu:.0f}%. Top memory: {top or 'unavailable'}."


@contextmanager
def _audio_endpoint():
    import comtypes
    from pycaw.pycaw import AudioUtilities
    comtypes.CoInitialize()
    try:
        yield AudioUtilities.GetSpeakers().EndpointVolume
    finally:
        comtypes.CoUninitialize()


def _percentage(level) -> float:
    value = float(level)
    if not math.isfinite(value) or not 0 <= value <= 100:
        raise ValueError("Level must be between 0 and 100.")
    return value


def set_volume(level) -> tuple[bool, str]:
    value = _percentage(level)
    with _audio_endpoint() as endpoint:
        endpoint.SetMasterVolumeLevelScalar(value / 100, None)
    return True, f"Volume set to {value:g}%."


def toggle_mute() -> tuple[bool, str]:
    with _audio_endpoint() as endpoint:
        muted = not bool(endpoint.GetMute())
        endpoint.SetMute(int(muted), None)
    return True, "Muted." if muted else "Unmuted."


def media_key(action: str) -> tuple[bool, str]:
    key = {"play_pause": "playpause", "next": "nexttrack", "prev": "prevtrack"}.get(action)
    if not key:
        return False, "Choose play_pause, next, or prev."
    pyautogui.press(key)
    return True, f"Media action: {action}."


def set_brightness(level) -> tuple[bool, str]:
    value = _percentage(level)
    try:
        import screen_brightness_control as brightness
        brightness.set_brightness(round(value))
    except Exception as exc:
        return False, f"Brightness control unavailable: {exc}"
    return True, f"Brightness set to {value:g}%."


def set_timer(minutes, label="Timer", on_fire=None) -> tuple[bool, str]:
    duration = float(minutes)
    if not math.isfinite(duration) or not 0 < duration <= 10080 or not on_fire:
        return False, "Provide a timer duration up to seven days."
    label = str(label or "Timer").strip()[:100]

    def fire():
        try:
            on_fire(label)
        finally:
            with _timers_lock:
                _timers.discard(timer)

    timer = threading.Timer(duration * 60, fire)
    timer.daemon = True
    with _timers_lock:
        _timers.add(timer)
        timer.start()
    return True, f"Timer set for {duration:g} minutes."


def cancel_all_timers():
    global _bansuri_active
    from mivi.audio.practice_audio import stop_drone
    stop_drone()
    with _bansuri_lock:
        _bansuri_active = False
    with _timers_lock:
        for timer in _timers:
            timer.cancel()
        _timers.clear()


def _recent_paths(folder: str) -> list[Path]:
    path = _resolve_single_folder(folder)
    files = []
    for item in path.iterdir():
        try:
            if item.is_file() and not _is_reparse_point(item):
                files.append((item.stat().st_mtime_ns, item))
        except OSError:
            continue
    return [item for _, item in sorted(files, key=lambda pair: (pair[0], str(pair[1])), reverse=True)]


def recent_files(folder="downloads", count=5) -> tuple[bool, str]:
    count = int(count)
    if not 1 <= count <= 100:
        return False, "Count must be between 1 and 100."
    files = _recent_paths(folder)[:count]
    return True, "\n".join(str(path) for path in files) or "No files found."


def open_latest_file(folder="downloads", ext=None, confirm=None, cancel_event=None) -> tuple[bool, str]:
    files = _recent_paths(folder)
    if ext:
        extension = str(ext).strip().lower().lstrip(".")
        image_exts = {"png", "jpg", "jpeg", "webp", "gif", "bmp", "tiff"}
        allowed = image_exts if extension in {"image", "images"} else {extension}
        files = [path for path in files if path.suffix.lower().lstrip(".") in allowed]
    if not files:
        return False, "No matching files found."
    safe_types = {".pdf", ".txt", ".md", ".png", ".jpg", ".jpeg", ".webp", ".gif",
                  ".bmp", ".tiff", ".docx", ".xlsx", ".pptx", ".csv"}
    if files[0].suffix.lower() not in safe_types:
        if not confirm or not confirm(f"Open potentially executable or unfamiliar file {files[0]}?", cancel_event):
            return False, "Opening that file was canceled."
    if cancel_event and cancel_event.is_set():
        return False, "Canceled."
    return open_file(str(files[0]))


def snap_window(name, side):
    if side not in {"left", "right"}:
        return False, "Choose left or right."
    windows = _find_matching_windows(name)
    if not windows:
        return False, f"No window found for {name}."
    _force_foreground(windows[0])
    pyautogui.hotkey("win", side)
    return True, f"Snapped {name} {side}."


def launch_workspace(name, cancel_event=None, confirm_action=None):
    key = (name or "").strip().lower()
    preset = WORKSPACES.get(key)
    if not preset:
        import mivi.core.macros as macros
        if key in macros.load_macros():
            return macros.run_macro(key, cancel_event=cancel_event, confirm_action=confirm_action)
        return False, f"Unknown workspace: {name}. Define it in macros.yaml."
    failures = []
    for app, side in preset:
        if cancel_event and cancel_event.is_set():
            return False, "Workspace launch canceled."
        ok, status = open_app(app)
        if not ok:
            failures.append(status)
            continue
        if side:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if cancel_event and cancel_event.is_set():
                    return False, "Workspace launch canceled."
                if _find_matching_windows(app):
                    ok, status = snap_window(app, side)
                    if not ok:
                        failures.append(status)
                    break
                time.sleep(0.15)
            else:
                failures.append(f"No {app} window appeared to snap.")
    return (False, "; ".join(failures)) if failures else (True, f"Opened {name} workspace.")


def play_spotify(query):
    query = (query or "").strip()
    if not query or len(query) > 200:
        return False, "Provide a Spotify search query."
    try:
        os.startfile("spotify:search:" + quote(query, safe=""))
        return True, f"Opened Spotify search for {query}."
    except OSError:
        return open_url("https://open.spotify.com/search/" + quote(query, safe=""))


def play_youtube(query):
    query = (query or "").strip()
    if not query or len(query) > 200:
        return False, "Provide a YouTube search query."
    return chrome_tab_action("new", "https://www.youtube.com/results?search_query=" + quote_plus(query))


def open_youtube_item(index):
    import mivi.tools.chrome_control as chrome_control
    res = chrome_control.play_youtube_index(index)
    if isinstance(res, dict):
        return res
    return (True, f"Opened YouTube item {index}.") if res else (
        False, "That YouTube card was not found.")


def play_youtube_index(index):
    import mivi.tools.chrome_control as chrome_control
    return chrome_control.play_youtube_index(index)


def youtube_control(action: str, value=None):
    import mivi.tools.chrome_control as chrome_control
    return chrome_control.youtube_control(action, value=value)


def list_chrome_profiles():
    import mivi.tools.chrome_control as chrome_control
    return chrome_control.list_profiles()


def switch_chrome_profile(profile: str | None = None):
    import mivi.tools.chrome_control as chrome_control
    return chrome_control.switch_chrome_profile(profile)


def list_chrome_tabs():
    import mivi.tools.chrome_control as chrome_control
    tabs = chrome_control.tabs()
    return True, "\n".join(tab.get("title", "Untitled") for tab in tabs) or "No Chrome tabs found."


def click_dom_target(target=None, index=None):
    import mivi.tools.chrome_control as chrome_control
    return chrome_control.click_dom_target(target=target, index=index)


def get_page_summary_text(max_chars=4000):
    import mivi.tools.chrome_control as chrome_control
    return chrome_control.get_page_summary_text(max_chars=int(max_chars))


_INPUT_MOUSE = 0
_MOUSEEVENTF_WHEEL = 0x0800
_MOUSEEVENTF_HWHEEL = 0x01000
_WHEEL_DELTA = 120
_SCROLL_TITLEBAR_PX = 45
_SCROLL_TICK_DELAY_S = 0.01
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_ELEVATION = 20
_ERROR_ACCESS_DENIED = 5
_GA_ROOT = 2


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_uint16),
        ("wScan", ctypes.c_uint16),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_uint32),
        ("wParamL", ctypes.c_uint16),
        ("wParamH", ctypes.c_uint16),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_uint32),
        ("union", _INPUT_UNION),
    ]


INPUT = _INPUT
_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
_VK_RETURN = 0x0D
_CF_DIBV5 = 17


def clipboard_has_non_text() -> bool:
    """Return True if the Windows clipboard holds an image (CF_DIB/CF_DIBV5) or files (CF_HDROP)."""
    if os.name != "nt":
        return False
    opened = False
    try:
        import win32clipboard
        import win32con

        win32clipboard.OpenClipboard()
        opened = True
        return bool(
            win32clipboard.IsClipboardFormatAvailable(win32con.CF_DIB)
            or win32clipboard.IsClipboardFormatAvailable(_CF_DIBV5)
            or win32clipboard.IsClipboardFormatAvailable(win32con.CF_HDROP)
        )
    except Exception:
        return False
    finally:
        if opened:
            try:
                import win32clipboard

                win32clipboard.CloseClipboard()
            except Exception:
                pass


def send_unicode_text(text: str) -> tuple[bool, str]:
    """Type text directly via Win32 SendInput KEYEVENTF_UNICODE without touching the clipboard."""
    if os.name != "nt":
        return False, "Unicode SendInput is only supported on Windows."
    raw = str(text or "")
    if not raw:
        return True, "Nothing to type"
    send_input = ctypes.windll.user32.SendInput
    idx = 0
    while idx < len(raw):
        ch = raw[idx]
        idx += 1
        if ch == "\r":
            continue
        if ch == "\n":
            for flags in (0, _KEYEVENTF_KEYUP):
                inp = _INPUT()
                inp.type = _INPUT_KEYBOARD
                inp.union.ki = _KEYBDINPUT(wVk=_VK_RETURN, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)
                if int(send_input(1, ctypes.byref(inp), ctypes.sizeof(inp))) == 0:
                    return False, "SendInput blocked (possible UIPI elevation mismatch)."
            continue
        encoded = ch.encode("utf-16-le")
        for off in range(0, len(encoded), 2):
            code_unit = int.from_bytes(encoded[off : off + 2], "little")
            for flags in (_KEYEVENTF_UNICODE, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP):
                inp = _INPUT()
                inp.type = _INPUT_KEYBOARD
                inp.union.ki = _KEYBDINPUT(wVk=0, wScan=code_unit, dwFlags=flags, time=0, dwExtraInfo=0)
                if int(send_input(1, ctypes.byref(inp), ctypes.sizeof(inp))) == 0:
                    from mivi.core.logger_setup import get_logger

                    get_logger("tools").warning("[TOOL] send_unicode_text | SendInput returned 0 (UIPI blocked?)")
                    return False, "SendInput blocked (possible UIPI elevation mismatch)."
    return True, "Typed via Unicode"


def _is_process_elevated(pid: int) -> bool | None:
    """Return True if pid is elevated, False if standard, None if undetermined."""
    if os.name != "nt" or not pid:
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    advapi32.OpenProcessToken.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.OpenProcessToken.restype = ctypes.c_int
    advapi32.GetTokenInformation.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    advapi32.GetTokenInformation.restype = ctypes.c_int

    h_proc = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h_proc:
        return True if ctypes.get_last_error() == _ERROR_ACCESS_DENIED else None
    h_token = ctypes.c_void_p()
    try:
        if not advapi32.OpenProcessToken(h_proc, _TOKEN_QUERY, ctypes.byref(h_token)):
            return True if ctypes.get_last_error() == _ERROR_ACCESS_DENIED else None
        elevation = ctypes.c_uint32(0)
        ret_len = ctypes.c_uint32(0)
        ok = advapi32.GetTokenInformation(
            h_token,
            _TOKEN_ELEVATION,
            ctypes.byref(elevation),
            ctypes.sizeof(elevation),
            ctypes.byref(ret_len),
        )
        if not ok:
            return None
        return bool(elevation.value)
    finally:
        if h_token.value:
            kernel32.CloseHandle(h_token)
        kernel32.CloseHandle(h_proc)


def _is_uipi_blocked(hwnd: int) -> bool:
    """Return True if target hwnd is elevated while Mivi is running non-elevated."""
    if os.name != "nt" or not hwnd:
        return False
    try:
        if bool(ctypes.windll.shell32.IsUserAnAdmin()):
            return False
        import win32process

        _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
        if not pid or int(pid) == os.getpid():
            return False
        return _is_process_elevated(int(pid)) is True
    except Exception:
        return False


def _is_cursor_over_mivi_window(cx: int, cy: int) -> bool:
    """Return True if (cx, cy) currently sits over Mivi's own pill/drawer window."""
    if os.name != "nt":
        return False
    try:
        import win32gui
        import win32process

        pt_hwnd = int(win32gui.WindowFromPoint((int(cx), int(cy))) or 0)
        if not pt_hwnd:
            return False
        candidates = [pt_hwnd]
        get_ancestor = getattr(win32gui, "GetAncestor", None)
        if callable(get_ancestor):
            root_hwnd = int(get_ancestor(pt_hwnd, _GA_ROOT) or 0)
            if root_hwnd and root_hwnd not in candidates:
                candidates.append(root_hwnd)
        my_pid = os.getpid()
        for h in candidates:
            title = (win32gui.GetWindowText(h) or "").strip().lower()
            if title == "mivi":
                return True
            _tid, pid = win32process.GetWindowThreadProcessId(h)
            if pid and int(pid) == my_pid:
                return True
    except Exception:
        return False
    return False


def reposition_cursor_for_scroll(target_hwnd: int) -> bool:
    """Move cursor into target window's content area if outside, on titlebar, or over Mivi."""
    if not target_hwnd:
        return False
    try:
        import win32api
        import win32gui

        left, top, right, bottom = win32gui.GetWindowRect(target_hwnd)
        width = int(right - left)
        height = int(bottom - top)
        cx, cy = win32api.GetCursorPos()
        outside = cx < left or cx >= right or cy < top or cy >= bottom
        in_titlebar = cy < (top + _SCROLL_TITLEBAR_PX)
        over_mivi = _is_cursor_over_mivi_window(cx, cy)
        if width > 0 and height > 0 and (outside or in_titlebar or over_mivi):
            tx = int(left + int(width * 0.60))
            ty = int(top + int(height * 0.50))
            win32api.SetCursorPos((tx, ty))
            return True
    except Exception as exc:
        from mivi.core.logger_setup import get_logger

        get_logger().debug("[TOOL] scroll | cursor repositioning skipped: %s", exc)
    return False


def auto_scroll(
    action: str = "start",
    direction: str = "down",
    speed: int | None = None,
) -> ToolResult:
    from mivi.tools.auto_scroll import auto_scroll as _run_auto_scroll

    return _run_auto_scroll(action=action, direction=direction, speed=speed)


def _send_wheel_event(flags: int, delta: int) -> int:
    """Send a single Win32 SendInput mouse wheel event scaled by WHEEL_DELTA."""
    inp = _INPUT()
    inp.type = _INPUT_MOUSE
    inp.union.mi = _MOUSEINPUT(
        dx=0,
        dy=0,
        mouseData=ctypes.c_uint32(int(delta)).value,
        dwFlags=int(flags),
        time=0,
        dwExtraInfo=0,
    )
    return int(ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp)))


def scroll(direction: str = "down", amount: int = 5) -> ToolResult:
    from mivi.core.logger_setup import get_logger

    log = get_logger()
    raw = re.sub(r"\s+", " ", str(direction or "down").strip().lower())
    aliases = {
        "to the bottom": "bottom",
        "to bottom": "bottom",
        "all the way down": "bottom",
        "end": "bottom",
        "to the top": "top",
        "to top": "top",
        "all the way up": "top",
        "start": "top",
        "beginning": "top",
        "page down": "page_down",
        "page up": "page_up",
        "pagedown": "page_down",
        "pageup": "page_up",
    }
    norm = aliases.get(raw, raw)
    try:
        steps = max(1, min(25, abs(int(amount))))
    except (TypeError, ValueError):
        steps = 5

    if norm == "bottom":
        pyautogui.hotkey("ctrl", "end")
        log.info("[TOOL] scroll | dir=bottom key=ctrl+end")
        return ToolResult(True, "Scrolled to bottom", verified=True)
    if norm == "top":
        pyautogui.hotkey("ctrl", "home")
        log.info("[TOOL] scroll | dir=top key=ctrl+home")
        return ToolResult(True, "Scrolled to top", verified=True)
    if norm == "page_down":
        pyautogui.press("pagedown")
        log.info("[TOOL] scroll | dir=page_down key=pagedown")
        return ToolResult(True, "Paged down", verified=True)
    if norm == "page_up":
        pyautogui.press("pageup")
        log.info("[TOOL] scroll | dir=page_up key=pageup")
        return ToolResult(True, "Paged up", verified=True)

    wheel_map = {
        "down": (_MOUSEEVENTF_WHEEL, -_WHEEL_DELTA),
        "up": (_MOUSEEVENTF_WHEEL, _WHEEL_DELTA),
        "right": (_MOUSEEVENTF_HWHEEL, _WHEEL_DELTA),
        "left": (_MOUSEEVENTF_HWHEEL, -_WHEEL_DELTA),
    }
    if norm not in wheel_map:
        return ToolResult(
            False,
            "Choose up, down, left, right, bottom, top, page_down, or page_up.",
            verified=False,
        )
    if os.name != "nt":
        return ToolResult(
            False,
            "Win32 wheel scrolling is only supported on Windows.",
            verified=False,
        )

    target_ctx = get_active_window_context()
    target_hwnd = int(target_ctx.get("hwnd") or 0)
    target_title = str(target_ctx.get("title") or target_ctx.get("process") or "")

    if target_hwnd and _is_uipi_blocked(target_hwnd):
        reason = "Cannot scroll an Administrator window without running Mivi elevated."
        log.warning("[TOOL] scroll | blocked by UIPI target='%s' hwnd=%d", target_title, target_hwnd)
        return ToolResult(False, reason, verified=False, reason=reason)

    cursor_moved = reposition_cursor_for_scroll(target_hwnd) if target_hwnd else False

    flags, tick_delta = wheel_map[norm]
    total_delta = tick_delta * steps
    for idx in range(steps):
        sent = _send_wheel_event(flags, tick_delta)
        if sent == 0:
            reason = "Cannot scroll an Administrator window without running Mivi elevated." if (
                target_hwnd and _is_uipi_blocked(target_hwnd)
            ) else "SendInput failed to dispatch wheel event."
            log.warning(
                "[TOOL] scroll | SendInput returned 0 dir=%s tick=%d/%d target='%s'",
                norm,
                idx + 1,
                steps,
                target_title,
            )
            return ToolResult(False, reason, verified=False, reason=reason)
        if idx < steps - 1:
            time.sleep(_SCROLL_TICK_DELAY_S)

    log.info(
        "[TOOL] scroll | dir=%s notches=%d delta=%+d target='%s' cursor_moved=%s",
        norm,
        steps,
        total_delta,
        target_title,
        cursor_moved,
    )
    return ToolResult(
        True,
        f"Scrolled {norm}",
        verified=True,
        data={
            "direction": norm,
            "notches": steps,
            "delta": total_delta,
            "target": target_title,
            "cursor_moved": cursor_moved,
        },
    )


def media_control(action):
    if action in {"next", "prev"}:
        return media_key(action)
    if action not in {"play", "pause"}:
        return False, "Unknown media action."
    import asyncio
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager

    async def request():
        manager = await GlobalSystemMediaTransportControlsSessionManager.request_async()
        session = manager.get_current_session()
        if not session:
            return False
        return await (session.try_play_async() if action == "play" else session.try_pause_async())

    try:
        ok = asyncio.run(asyncio.wait_for(request(), timeout=3))
        return (True, f"Requested {action}.") if ok else (False, "No compatible media session responded.")
    except Exception as exc:
        return False, f"Media control unavailable: {exc}"


def add_reminder(text, minutes_from_now):
    from mivi.tools.reminders import store
    store.add(text, minutes_from_now)
    return True, f"Reminder set for {float(minutes_from_now):g} minutes from now."


def list_reminders():
    from mivi.tools.reminders import store
    items = store.pending()
    return True, "\n".join(f"{datetime.fromtimestamp(r['due']):%a %H:%M}: {r['text']}" for r in items) or "No pending reminders."


def morning_brief():
    from mivi.tools.reminders import store
    daily_note = NOTES_DIR / f"{datetime.now():%Y-%m-%d}.md"
    notes = len(re.findall(r"^## \d{2}:\d{2}(?:\s|$)", daily_note.read_text(encoding="utf-8"),
                           flags=re.MULTILINE)) if daily_note.exists() else 0
    try:
        battery = psutil.sensors_battery()
    except (OSError, NotImplementedError):
        battery = None
    power = f"{battery.percent:.0f}%" if battery else "unavailable"
    return True, (f"It is {datetime.now():%A, %I:%M %p}. You have {notes} notes today and "
                  f"{len(store.pending())} pending reminders. RAM is {psutil.virtual_memory().percent:.0f}%. "
                  f"Battery is {power}.")


def open_notepad_and_write(text, cancel_event=None):
    if not (text or "").strip():
        return False, "Provide text to write."
    ok, status = open_app("notepad")
    if not ok:
        return False, status
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if cancel_event and cancel_event.is_set():
            return False, "Canceled."
        if _find_matching_windows("notepad"):
            ok, status = switch_app("notepad")
            return type_text(text) if ok else (False, status)
        time.sleep(0.15)
    return False, "Notepad did not appear; text was not pasted."


_personal_lock = threading.RLock()


def _entry_text(value):
    text = str(value or "").strip()
    if not text or len(text) > 10000:
        raise ValueError("Provide text of at most 10,000 characters.")
    return text


def _append_personal(path, text):
    with _personal_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8", newline="") as file:
            file.write(text)


def log_journal(text):
    text = _entry_text(text)
    now = datetime.now()
    _append_personal(JOURNAL_DIR / f"{now:%Y-%m-%d}.md", f"\n## {now:%H:%M:%S}\n\n{text}\n")
    return True, "Journal entry saved."


def log_workout(entry):
    entry = _entry_text(entry)
    _append_personal(NOTES_DIR / "fitness.md", f"\n- {datetime.now():%Y-%m-%d %H:%M} — {entry}\n")
    return True, "Workout logged."


def _expense_amount(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or not 0 < amount <= Decimal("1000000000000") or amount != amount.quantize(Decimal("0.01")):
            raise ValueError("Amount must be positive with at most two decimal places.")
        return amount.quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise ValueError("Invalid expense amount.") from exc


def log_expense(amount, item, category="general"):
    amount = _expense_amount(amount)
    item = " ".join(_entry_text(item).split())
    category = " ".join(_entry_text(category or "general").split())
    path = NOTES_DIR / "expenses.csv"
    with _personal_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists() or path.stat().st_size == 0
        with path.open("a", encoding="utf-8", newline="") as file:
            writer = csv.writer(file)
            if new:
                writer.writerow(["timestamp", "amount", "item", "category"])
            writer.writerow([datetime.now().isoformat(timespec="seconds"), str(amount), item, category])
    return True, f"Expense logged: {amount} for {item}."


def expense_summary(period="today"):
    period = (period or "today").strip().lower().removeprefix("this ")
    if period not in {"today", "week", "month", "year", "all"}:
        return False, "Choose today, week, month, year, or all."
    today = datetime.now().date()
    start = {"today": today, "week": today - timedelta(days=today.weekday()),
             "month": today.replace(day=1), "year": today.replace(month=1, day=1),
             "all": None}[period]
    total = Decimal("0.00")
    count = 0
    path = NOTES_DIR / "expenses.csv"
    with _personal_lock:
        if path.exists():
            with path.open(encoding="utf-8", newline="") as file:
                for row in csv.DictReader(file):
                    day = datetime.fromisoformat(row["timestamp"]).date()
                    if day <= today and (start is None or day >= start):
                        total += _expense_amount(row["amount"])
                        count += 1
    currency = f" {EXPENSE_CURRENCY}" if EXPENSE_CURRENCY else ""
    return True, f"Spending for {period}: {total}{currency} across {count} expenses."


def _personal_list_path(list_name):
    name = (list_name or "").strip().lower()
    if name not in PERSONAL_LISTS:
        raise ValueError("Choose reading, watchlist, packing, or todo.")
    return LISTS_DIR / f"{name}.md"


def add_to_list(list_name, item):
    path = _personal_list_path(list_name)
    item = " ".join(_entry_text(item).split())
    _append_personal(path, f"- [ ] {item}\n")
    return True, f"Added to {path.stem}."


def read_list(list_name):
    path = _personal_list_path(list_name)
    with _personal_lock:
        text = path.read_text(encoding="utf-8").strip() if path.exists() else ""
    return True, text or f"The {path.stem} list is empty."


_bansuri_lock = threading.Lock()
_bansuri_active = False


def start_bansuri_practice(minutes=30, on_fire=None):
    global _bansuri_active
    from mivi.audio.practice_audio import start_drone, stop_drone

    duration = float(minutes)
    if not math.isfinite(duration) or not 1 <= duration <= 240:
        return False, "Choose a practice duration between 1 and 240 minutes."
    with _bansuri_lock:
        if _bansuri_active:
            return False, "A bansuri practice session is already running."
        _bansuri_active = True

    def finish(label):
        global _bansuri_active
        stop_drone()
        with _bansuri_lock:
            _bansuri_active = False
        if on_fire:
            on_fire(label)
        else:
            print(f"[BANSURI] {label} finished.")

    try:
        _append_personal(NOTES_DIR / "bansuri.md",
                         f"\n- {datetime.now():%Y-%m-%d %H:%M} — {duration:g} minutes\n")
        drone = start_drone(BANSURI_DRONE_PATH)
        if not drone and BANSURI_OPEN_YOUTUBE and BANSURI_YOUTUBE_URL:
            url = urlparse(BANSURI_YOUTUBE_URL)
            if url.scheme == "https" and url.hostname in {"www.youtube.com", "youtube.com", "youtu.be"}:
                open_url(BANSURI_YOUTUBE_URL)
        ok, status = set_timer(duration, "Bansuri practice", finish)
        if not ok:
            finish("Bansuri practice")
            return False, status
        return True, f"Bansuri practice started for {duration:g} minutes."
    except Exception:
        stop_drone()
        with _bansuri_lock:
            _bansuri_active = False
        raise


def _set_windows_radio(kind: str, state: str) -> tuple[bool, str]:
    """Toggle Wi-Fi or Bluetooth via WinRT Radio API without requiring elevation."""
    if kind not in {"WiFi", "Bluetooth"} or state not in {"On", "Off"}:
        return False, "Unsupported radio setting."
    script = (
        "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
        "$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { "
        "$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and "
        "$_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]; "
        "function Await($op, $t) { "
        "$net = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); "
        "$net.Wait(-1) | Out-Null; $net.Result }; "
        "[Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null; "
        "[Windows.Devices.Radios.RadioAccessStatus,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null; "
        "[Windows.Devices.Radios.RadioState,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null; "
        "[Windows.Devices.Radios.RadioKind,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null; "
        "$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) "
        "([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]]); "
        f"$target = $radios | Where-Object {{ $_.Kind -eq [Windows.Devices.Radios.RadioKind]::{kind} }}; "
        "if (-not $target) { Write-Output 'NOT_FOUND'; exit 2 }; "
        "foreach ($r in $target) { "
        f"$res = Await ($r.SetStateAsync([Windows.Devices.Radios.RadioState]::{state})) "
        "([Windows.Devices.Radios.RadioAccessStatus]); "
        "if ($res -ne [Windows.Devices.Radios.RadioAccessStatus]::Allowed) { "
        "Write-Output \"ACCESS_$res\"; exit 3 } }; "
        "Write-Output 'OK'"
    )
    label = "Wi-Fi" if kind == "WiFi" else "Bluetooth"
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=15,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"Couldn't toggle {label}: {exc}"
    output = (result.stdout or "").strip()
    if result.returncode == 0 and "OK" in output:
        return True, f"{label} turned {state.lower()}."
    if result.returncode == 2 or "NOT_FOUND" in output:
        return False, f"No {label} radio was found on this PC."
    if result.returncode == 3 or "ACCESS_" in output:
        return False, f"Windows denied access to change {label}."
    detail = (result.stderr or output or "unknown error").strip().splitlines()[0][:120]
    return False, f"Couldn't turn {label} {state.lower()}: {detail}"


_keep_awake_active = False


def _mic_endpoint():
    """Return the default microphone IAudioEndpointVolume context manager."""
    @contextmanager
    def _ctx():
        import comtypes
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        comtypes.CoInitialize()
        try:
            dev = AudioUtilities.GetMicrophone()
            interface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            endpoint = interface.QueryInterface(IAudioEndpointVolume)
            yield endpoint
        finally:
            comtypes.CoUninitialize()

    return _ctx()


def _set_windows_dnd(enabled: bool) -> ToolResult:
    """Toggle Windows toast notifications (Do Not Disturb) via HKCU registry with read-back verification."""
    if os.name != "nt":
        return ToolResult(False, "Do Not Disturb toggle is only supported on Windows.", verified=False)
    try:
        import winreg

        key_path = r"Software\Microsoft\Windows\CurrentVersion\Notifications\Settings"
        desired = 0 if enabled else 1  # 0 = suppress toasts (DND on), 1 = allow toasts (DND off)
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as key:
            winreg.SetValueEx(key, "NOC_GLOBAL_SETTING_TOASTS_ENABLED", 0, winreg.REG_DWORD, desired)
            actual, _ = winreg.QueryValueEx(key, "NOC_GLOBAL_SETTING_TOASTS_ENABLED")
        if int(actual) == desired:
            try:
                ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Notifications", 0x0002, 500, None)
            except Exception:
                pass
            return ToolResult(
                True,
                "Do Not Disturb enabled." if enabled else "Do Not Disturb disabled.",
                verified=True,
                data={"dnd": bool(enabled)},
            )
    except Exception:
        pass
    try:
        pyautogui.hotkey("win", "n")
    except Exception:
        pass
    return ToolResult(
        False,
        "Opened Notifications panel — toggle Do Not Disturb manually.",
        verified=False,
        reason="Couldn't verify Do Not Disturb registry toggle; opened Notifications panel.",
    )


def windows_setting(
    action: str,
    confirm=None,
    cancel_event=None,
    confirmed: bool = False,
) -> tuple[bool, str]:
    """Run an allowlisted Windows quick setting or confirmed PC power action."""
    global _keep_awake_active
    act = (action or "").strip().lower()
    if act == "wifi_on":
        return _set_windows_radio("WiFi", "On")
    if act == "wifi_off":
        return _set_windows_radio("WiFi", "Off")
    if act == "bluetooth_on":
        return _set_windows_radio("Bluetooth", "On")
    if act == "bluetooth_off":
        return _set_windows_radio("Bluetooth", "Off")
    if act == "keep_awake_on":
        try:
            res = ctypes.windll.kernel32.SetThreadExecutionState(0x80000003)
            if not res:
                return ToolResult(False, "Windows refused keep-awake request.", verified=False)
            _keep_awake_active = True
            return ToolResult(True, "Keeping screen awake.", verified=True, data={"keep_awake": True})
        except Exception as exc:
            return ToolResult(False, f"Couldn't enable keep-awake: {exc}", verified=False)
    if act == "keep_awake_off":
        try:
            res = ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
            if not res:
                return ToolResult(False, "Windows refused sleep-restore request.", verified=False)
            _keep_awake_active = False
            return ToolResult(True, "Normal screen sleep restored.", verified=True, data={"keep_awake": False})
        except Exception as exc:
            return ToolResult(False, f"Couldn't disable keep-awake: {exc}", verified=False)
    if act == "display_off":
        try:
            ctypes.windll.user32.SendMessageW(0xFFFF, 0x0112, 0xF170, 2)
            return ToolResult(True, "Turned off display.", verified=True, data={"display_off": True})
        except Exception as exc:
            return ToolResult(False, f"Couldn't turn off display: {exc}", verified=False)
    if act == "dnd_on":
        return _set_windows_dnd(True)
    if act == "dnd_off":
        return _set_windows_dnd(False)
    if act == "mic_mute":
        try:
            with _mic_endpoint() as ep:
                ep.SetMute(1, None)
            return ToolResult(True, "Microphone muted.", verified=True, data={"mic_muted": True})
        except Exception as exc:
            return ToolResult(False, f"Couldn't mute microphone: {exc}", verified=False)
    if act == "mic_unmute":
        try:
            with _mic_endpoint() as ep:
                ep.SetMute(0, None)
            return ToolResult(True, "Microphone unmuted.", verified=True, data={"mic_muted": False})
        except Exception as exc:
            return ToolResult(False, f"Couldn't unmute microphone: {exc}", verified=False)
    if act == "lock_screen":
        try:
            subprocess.Popen(["rundll32.exe", "user32.dll,LockWorkStation"], shell=False)
            return True, "Screen locked."
        except OSError as exc:
            return False, f"Couldn't lock screen: {exc}"
    if act == "sleep":
        allowed = confirmed is True or bool(
            confirm and confirm("Put this PC to sleep now?", cancel_event)
        )
        if not allowed:
            return False, "Refused to sleep PC: explicit confirmation is required."
        if cancel_event is not None and cancel_event.is_set():
            return False, "Canceled."
        _sleep_windows()
        return True, "Putting the PC to sleep."
    if act == "restart":
        allowed = confirmed is True or bool(
            confirm and confirm("Restart this computer now?", cancel_event)
        )
        if not allowed:
            return False, "Refused to restart PC: explicit confirmation is required."
        if cancel_event is not None and cancel_event.is_set():
            return False, "Canceled."
        try:
            subprocess.Popen(["shutdown", "/r", "/t", "5"], shell=False)
            return True, "Restarting in 5 seconds."
        except OSError as exc:
            return False, f"Couldn't restart: {exc}"
    if act == "shutdown":
        allowed = confirmed is True or bool(
            confirm and confirm("Shut down this computer now?", cancel_event)
        )
        if not allowed:
            return False, "Refused to shut down PC: explicit confirmation is required."
        if cancel_event is not None and cancel_event.is_set():
            return False, "Canceled."
        try:
            subprocess.Popen(["shutdown", "/s", "/t", "5"], shell=False)
            return True, "Shutting down in 5 seconds."
        except OSError as exc:
            return False, f"Couldn't shut down: {exc}"
    return False, f"Unsupported Windows setting: {action}"


def _list_tileable_windows() -> list[tuple[int, str]]:
    """Enumerate visible, non-minimized top-level app windows suitable for tiling."""
    import win32con
    import win32gui

    skip_titles = {
        "mivi", "program manager", "windows input experience",
        "microsoft text input application", "cortana",
    }
    skip_classes = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW"}
    items: list[tuple[int, str]] = []

    def callback(hwnd, _extra):
        if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
            return True
        ex_style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
        if ex_style & win32con.WS_EX_TOOLWINDOW:
            return True
        cls = (win32gui.GetClassName(hwnd) or "").strip()
        if cls in skip_classes:
            return True
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not title or title.lower() in skip_titles:
            return True
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        if right - left < 120 or bottom - top < 80:
            return True
        items.append((int(hwnd), title))
        return True

    win32gui.EnumWindows(callback, None)
    return items


def arrange_windows(mode: str = "auto") -> tuple[bool, str]:
    """Tile visible non-minimized top-level app windows inside the primary work area."""
    m = (mode or "auto").strip().lower()
    if m not in {"auto", "split", "grid"}:
        return False, "Mode must be auto, split, or grid."
    if os.name != "nt":
        return False, "Window tiling is only supported on Windows."
    try:
        import win32api
        import win32con
        import win32gui

        windows = _list_tileable_windows()
        if not windows:
            return False, "No visible windows to arrange."
        monitor = win32api.MonitorFromPoint((0, 0), win32con.MONITOR_DEFAULTTOPRIMARY)
        wx, wy, wr, wb = win32api.GetMonitorInfo(monitor)["Work"]
        W, H = wr - wx, wb - wy
        half_w, half_h = W // 2, H // 2

        count = len(windows)
        if count == 1:
            slots = [(wx, wy, W, H)]
        elif m == "split" or (m == "auto" and count == 2):
            slots = [(wx, wy, half_w, H), (wx + half_w, wy, W - half_w, H)]
        elif m == "auto" and count == 3:
            slots = [
                (wx, wy, half_w, H),
                (wx + half_w, wy, W - half_w, half_h),
                (wx + half_w, wy + half_h, W - half_w, H - half_h),
            ]
        else:
            slots = [
                (wx, wy, half_w, half_h),
                (wx + half_w, wy, W - half_w, half_h),
                (wx, wy + half_h, half_w, H - half_h),
                (wx + half_w, wy + half_h, W - half_w, H - half_h),
            ]

        arranged = min(len(slots), count)
        for (hwnd, _title), (x, y, w, h) in zip(windows[:arranged], slots[:arranged]):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.MoveWindow(hwnd, x, y, w, h, True)
        return True, f"Arranged {arranged} window(s) in {m if m != 'auto' else ('split' if arranged == 2 else 'grid' if arranged >= 4 else '3-pane')} layout."
    except Exception as exc:
        return False, f"Couldn't arrange windows: {exc}"


def task_view() -> tuple[bool, str]:
    pyautogui.hotkey("win", "tab")
    return True, "Opened Task View."


def snap_layout() -> tuple[bool, str]:
    pyautogui.hotkey("win", "z")
    return True, "Opened Snap Layouts."


def virtual_desktop(action: str) -> tuple[bool, str]:
    act = (action or "").strip().lower()
    mapping = {
        "new": ("win", "ctrl", "d"),
        "next": ("win", "ctrl", "right"),
        "prev": ("win", "ctrl", "left"),
        "previous": ("win", "ctrl", "left"),
        "close": ("win", "ctrl", "f4"),
    }
    keys = mapping.get(act)
    if not keys:
        return False, "Choose new, next, prev, or close for virtual desktop."
    pyautogui.hotkey(*keys)
    return True, f"Virtual desktop: {act}."


def show_desktop() -> tuple[bool, str]:
    pyautogui.hotkey("win", "d")
    return True, "Toggled desktop."


def minimize_all() -> tuple[bool, str]:
    pyautogui.hotkey("win", "m")
    return True, "Minimized all windows."


def pin_window(name: str | None = None, pin: bool = True) -> tuple[bool, str]:
    """Toggle HWND_TOPMOST / HWND_NOTOPMOST on the active or named window."""
    if os.name != "nt":
        return False, "Window pinning is only supported on Windows."
    try:
        import win32con
        import win32gui

        if name and name.strip():
            best = _find_best_hwnd(name)
            if best is None:
                return False, f"No open window found for {name}."
            hwnd, title = best
        else:
            hwnd = win32gui.GetForegroundWindow()
            title = (win32gui.GetWindowText(hwnd) or "").strip() if hwnd else ""
            if not hwnd or title.lower() == "mivi":
                return False, "No active window to pin."
        flag = win32con.HWND_TOPMOST if pin else win32con.HWND_NOTOPMOST
        win32gui.SetWindowPos(
            hwnd, flag, 0, 0, 0, 0, win32con.SWP_NOMOVE | win32con.SWP_NOSIZE
        )
        return True, f"{'Pinned' if pin else 'Unpinned'} {title or 'active window'}."
    except Exception as exc:
        return False, f"Couldn't {'pin' if pin else 'unpin'} window: {exc}"


def find_on_page(query: str) -> tuple[bool, str]:
    text = (query or "").strip()
    if not text:
        return False, "Provide text to find on the page."
    try:
        prev_clip = pyperclip.paste()
    except Exception:
        prev_clip = None
    try:
        pyautogui.hotkey("ctrl", "f")
        time.sleep(0.12)
        pyperclip.copy(text)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.08)
        pyautogui.press("enter")
        return True, f"Searching page for '{text}'."
    finally:
        if prev_clip is not None:
            time.sleep(0.12)
            try:
                pyperclip.copy(prev_clip)
            except Exception:
                pass


def zoom(action: str) -> tuple[bool, str]:
    act = (action or "").strip().lower()
    mapping = {
        "in": ("ctrl", "="),
        "out": ("ctrl", "-"),
        "reset": ("ctrl", "0"),
    }
    keys = mapping.get(act)
    if not keys:
        return False, "Choose in, out, or reset for zoom."
    pyautogui.hotkey(*keys)
    return True, f"Zoom {act}."


def previous_window() -> tuple[bool, str]:
    pyautogui.hotkey("alt", "tab")
    return True, "Switched to previous window."


def open_windows_panel(panel: str) -> tuple[bool, str]:
    act = (panel or "").strip().lower()
    mapping = {
        "quick_settings": ("win", "a"),
        "notifications": ("win", "n"),
        "sound_output": ("win", "ctrl", "v"),
        "clipboard": ("win", "v"),
    }
    keys = mapping.get(act)
    if not keys:
        return False, "Choose quick_settings, notifications, sound_output, or clipboard."
    pyautogui.hotkey(*keys)
    return True, f"Opened {act.replace('_', ' ')}."


def force_kill_app(name: str, confirmed: bool = False) -> tuple[bool, str]:
    """Forcefully terminate a frozen app's PID(s) ONLY when ``confirmed`` is True."""
    if confirmed is not True:
        return False, "Refused to force-kill app: explicit confirmation is required."
    raw = re.sub(r"\s+", " ", (name or "").strip())
    if not raw:
        return False, "Please specify an app to force-kill."
    app_key = _canonical_app_name(raw)
    alias_proc = PROCESS_ALIASES.get(app_key)
    hint_names = {h.lower() for h in PROCESS_HINTS.get(app_key, ())}
    if alias_proc:
        hint_names.add(alias_proc.lower())
    compact = re.sub(r"\s+", "", app_key.lower())
    hint_names.add(f"{compact}.exe")

    killed = 0
    access_denied = False
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            pname = (proc.info.get("name") or "").lower()
            if not pname or proc.pid in (0, 4, os.getpid()):
                continue
            if pname in hint_names or (len(compact) >= 4 and compact in pname):
                proc.kill()
                killed += 1
        except psutil.AccessDenied:
            access_denied = True
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            continue
        except psutil.Error:
            continue

    if killed:
        return True, f"Force-closed {raw} ({killed} process(es))."
    if access_denied:
        return False, f"Windows requires admin privileges to force-kill {raw}."
    return False, f"No running process found for {raw}."


def _sleep_windows():
    try:
        suspend = ctypes.windll.powrprof.SetSuspendState
        suspend.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ubyte]
        suspend.restype = ctypes.c_ubyte
        if not suspend(False, False, False):
            print("[NIGHT] Windows sleep request failed.")
    except (AttributeError, OSError) as exc:
        print(f"[NIGHT] Sleep unavailable: {exc}")


def night_mode(sleep=None, confirm=None, cancel_event=None):
    should_sleep = NIGHT_MODE_SLEEP if sleep is None else sleep is True
    if should_sleep and (not confirm or not confirm(
            "Enable night mode and put this laptop to sleep in 30 seconds?", cancel_event)):
        return False, "Night mode with sleep canceled."
    if cancel_event and cancel_event.is_set():
        return False, "Canceled."
    brightness_ok, brightness_status = set_brightness(0)
    pause_ok, pause_status = media_control("pause")
    if should_sleep:
        def sleep_later():
            try:
                _sleep_windows()
            finally:
                with _timers_lock:
                    _timers.discard(timer)
        timer = threading.Timer(30, sleep_later)
        timer.daemon = True
        with _timers_lock:
            _timers.add(timer)
            timer.start()
        return True, "Night mode started. Sleep is scheduled in 30 seconds."
    details = []
    if not brightness_ok:
        details.append(brightness_status)
    if not pause_ok:
        details.append(pause_status)
    return True, "Night mode requested." + (" " + " ".join(details) if details else "")


def explain_or_translate_selected(mode="explain", assist=None, display=None, cancel_event=None):
    if mode not in {"explain", "translate"}:
        return False, "Choose explain or translate."
    if assist is None:
        from mivi.core.llm_router import assist_text
        assist = assist_text
    user32 = ctypes.windll.user32
    sequence = user32.GetClipboardSequenceNumber()
    pyautogui.hotkey("ctrl", "c")
    time.sleep(0.2)
    if user32.GetClipboardSequenceNumber() == sequence:
        return False, "Select text first."
    selected = pyperclip.paste()
    if not isinstance(selected, str) or not selected.strip() or len(selected) > 4000:
        return False, "Select up to 4,000 characters."
    result = assist(selected, mode, cancel_event)
    if cancel_event and cancel_event.is_set():
        return False, "Canceled."
    if not result or not result.get("text") or not result.get("summary"):
        return False, "The text helper is unavailable."
    pyperclip.copy(result["text"])
    if display:
        display(result["text"])
    return True, result["summary"]


import mivi.core.safety as _safety

UNTRUSTED_TOOLS: frozenset[str] = _safety.UNTRUSTED_TOOLS
SENSITIVE_WRITE_TOOLS: frozenset[str] = _safety.SENSITIVE_WRITE_TOOLS


_UNVERIFIED_MARKERS: tuple[str, ...] = (
    "isn't focused yet",
    "still appears focused",
    "still starting",
    "could not be verified",
    "couldn't verify",
    "unverified",
)


class ToolResult(tuple):
    """Strict {ok, verified, reason, data} contract, also unpackable as (ok, status)."""

    ok: bool
    verified: bool
    reason: str
    data: dict[str, Any]
    untrusted: bool

    def __new__(
        cls,
        ok: bool,
        status: str,
        untrusted: bool = False,
        *,
        verified: bool | None = None,
        reason: str | None = None,
        data: dict[str, Any] | None = None,
    ):
        ok_b = bool(ok)
        status_s = str(status)
        if verified is None:
            low = status_s.lower()
            ver_b = ok_b and not any(m in low for m in _UNVERIFIED_MARKERS)
        else:
            ver_b = bool(verified)
        if reason is None:
            reason_s = "" if (ok_b and ver_b) else status_s
        else:
            reason_s = str(reason)
        data_d = dict(data) if isinstance(data, dict) else {}
        obj = super().__new__(cls, (ok_b, status_s))
        obj.ok = ok_b
        obj.verified = ver_b
        obj.reason = reason_s
        obj.data = data_d
        obj.untrusted = bool(untrusted)
        return obj

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "verified": self.verified,
            "reason": self.reason,
            "data": self.data,
            "untrusted": self.untrusted,
        }

    def get(self, key: str, default: Any = None) -> Any:
        return self.to_dict().get(key, default)

    def __getitem__(self, key):
        if isinstance(key, str):
            mapping = self.to_dict()
            if key in mapping:
                return mapping[key]
            raise KeyError(key)
        return super().__getitem__(key)


def normalize_tool_result(tool: str, raw: Any, untrusted: bool = False) -> ToolResult:
    """Coerce any tool return value into a strict {ok, verified, reason, data} ToolResult."""
    if isinstance(raw, ToolResult):
        return ToolResult(
            raw.ok,
            raw[1],
            untrusted=untrusted or raw.untrusted,
            verified=raw.verified,
            reason=raw.reason,
            data=raw.data,
        )
    if isinstance(raw, dict):
        verified = bool(raw.get("verified", raw.get("ok", False)))
        ok = bool(raw.get("ok", False)) and verified
        reason = str(raw.get("reason") or raw.get("error") or "")
        data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
        if ok:
            if tool == "list_chrome_profiles":
                profiles = data.get("profiles") or []
                status = "\n".join(f"{p.get('name')} ({p.get('id')})" for p in profiles) or "No Chrome profiles found."
            elif tool == "switch_chrome_profile":
                prof = data.get("profile") or {}
                status = f"Switched to Chrome profile '{prof.get('name') or prof.get('id') or 'requested'}'."
            elif tool in {"open_youtube_item", "play_youtube_index"}:
                label = data.get("label") or data.get("title") or "YouTube video"
                status = f"Playing {label}."
            else:
                status = str(raw.get("status") or raw.get("message") or reason or "Done.")
        else:
            status = reason or f"{tool} failed verification."
        return ToolResult(
            ok,
            status,
            untrusted=untrusted or bool(raw.get("untrusted", False)),
            verified=verified,
            reason="" if ok else (reason or status),
            data=data,
        )
    if isinstance(raw, tuple) and len(raw) == 2:
        ok_b, status_s = bool(raw[0]), str(raw[1])
        return ToolResult(ok_b, status_s, untrusted=untrusted)
    return ToolResult(False, f"Invalid tool response from '{tool}': {type(raw).__name__}", untrusted=untrusted, verified=False)


_requires_untrusted_confirmation = _safety.requires_untrusted_confirmation


def execute_action(
    tool: str,
    args: dict[str, Any],
    cancel_event: threading.Event | None = None,
    request_quit=None,
    confirm_action=None,
    request_timer=None,
    transform_text=None,
    assist_text=None,
    display_text=None,
    untrusted_context: bool = False,
) -> ToolResult:
    """Dispatch a validated tool call with untrusted-content tagging and strict contract."""
    safe_args = args if isinstance(args, dict) else {}
    if untrusted_context and _requires_untrusted_confirmation(tool, safe_args):
        approved = bool(
            confirm_action
            and confirm_action(
                f"External/untrusted content was read during this turn.\n"
                f"Allow sensitive action '{tool}'?",
                cancel_event,
            )
        )
        if cancel_event is not None and cancel_event.is_set():
            return ToolResult(False, "Canceled.", untrusted=False, verified=False)
        if not approved:
            return ToolResult(
                False,
                f"Blocked '{tool}': explicit confirmation required after reading external content.",
                untrusted=False,
                verified=False,
            )
    raw = _dispatch_action(
        tool,
        safe_args,
        cancel_event=cancel_event,
        request_quit=request_quit,
        confirm_action=confirm_action,
        request_timer=request_timer,
        transform_text=transform_text,
        assist_text=assist_text,
        display_text=display_text,
    )
    return normalize_tool_result(tool, raw, untrusted=(tool in UNTRUSTED_TOOLS))


def _dispatch_action(
    tool: str,
    args: dict[str, Any],
    cancel_event: threading.Event | None = None,
    request_quit=None,
    confirm_action=None,
    request_timer=None,
    transform_text=None,
    assist_text=None,
    display_text=None,
) -> tuple[bool, str]:
    """Internal tool dispatcher returning (ok, short_status_message)."""
    if cancel_event is not None and cancel_event.is_set():
        return False, "Canceled"

    safe_args = args if isinstance(args, dict) else {}
    try:
        if tool == "uia_list_elements":
            import mivi.tools.uia_tools as uia_tools
            items = uia_tools.uia_list_elements(
                int(safe_args.get("max_depth", 5)),
                int(safe_args.get("limit", 60)),
            )
            if not items:
                return False, "No interactive UIA controls found in the active window."
            lines = [f"- {i.get('control_type')}: {i.get('name') or i.get('automation_id')}" for i in items[:15]]
            return True, f"Found {len(items)} UIA control(s):\n" + "\n".join(lines)
        if tool == "uia_find_element":
            import mivi.tools.uia_tools as uia_tools
            found = uia_tools.uia_find_element(str(safe_args.get("target", "")))
            if not found:
                return False, f"No confident UIA match for '{safe_args.get('target', '')}'."
            return True, f"Found {found['control_type']} '{found['name'] or found['automation_id']}' (confidence {found['confidence']})."
        if tool == "uia_click":
            import mivi.tools.uia_tools as uia_tools
            target = str(safe_args.get("target", "") or "").strip()
            double_click = bool(safe_args.get("double_click", False))
            right_click = bool(safe_args.get("right_click", False))
            if uia_tools.is_risky_target(target):
                approved = bool(
                    confirm_action
                    and confirm_action(f"Click risky target '{target}'?", cancel_event)
                )
                if cancel_event is not None and cancel_event.is_set():
                    return False, "Canceled."
                return uia_tools.uia_click(target, double_click, right_click, confirmed=approved)
            ok, msg = uia_tools.uia_click(target, double_click, right_click, confirmed=False)
            if not ok and msg.startswith("Confirmation required before clicking"):
                approved = bool(confirm_action and confirm_action(msg, cancel_event))
                if cancel_event is not None and cancel_event.is_set():
                    return False, "Canceled."
                if approved:
                    return uia_tools.uia_click(target, double_click, right_click, confirmed=True)
            return ok, msg
        if tool == "uia_fill_field":
            import mivi.tools.uia_tools as uia_tools
            return uia_tools.uia_fill_field(
                str(safe_args.get("field_name", "")),
                safe_args.get("value", ""),
            )
        if tool == "describe_screen":
            import mivi.tools.vision_tools as vision_tools
            return vision_tools.describe_screen(
                str(safe_args.get("question") or "What is on my screen?"),
                cancel_event=cancel_event,
            )
        if tool == "look_and_click":
            import mivi.tools.vision_tools as vision_tools
            target = str(safe_args.get("target", "") or "").strip()
            double_click = bool(safe_args.get("double_click", False))
            right_click = bool(safe_args.get("right_click", False))
            # Never trust confirmed=True from an LLM; always verify risky clicks.
            if vision_tools.is_risky_target(target):
                approved = bool(
                    confirm_action
                    and confirm_action(f"Click risky target '{target}' on screen?", cancel_event)
                )
                if cancel_event is not None and cancel_event.is_set():
                    return False, "Canceled."
                return vision_tools.look_and_click(
                    target, double_click, right_click, confirmed=approved, cancel_event=cancel_event
                )
            ok, msg = vision_tools.look_and_click(
                target, double_click, right_click, confirmed=False, cancel_event=cancel_event
            )
            if not ok and msg.startswith("Confirmation required before clicking"):
                approved = bool(confirm_action and confirm_action(msg, cancel_event))
                if cancel_event is not None and cancel_event.is_set():
                    return False, "Canceled."
                if approved:
                    return vision_tools.look_and_click(
                        target, double_click, right_click, confirmed=True, cancel_event=cancel_event
                    )
            return ok, msg
        if tool == "drag_and_drop":
            import mivi.tools.vision_tools as vision_tools
            return vision_tools.drag_and_drop(
                str(safe_args.get("from_target", "")),
                str(safe_args.get("to_target", "")),
                cancel_event=cancel_event,
            )
        if tool == "fill_form_visually":
            import mivi.tools.vision_tools as vision_tools
            return vision_tools.fill_form_visually(
                safe_args.get("fields"),
                cancel_event=cancel_event,
            )
        if tool == "switch_app_chat":
            import mivi.tools.vision_tools as vision_tools
            return vision_tools.switch_app_chat(
                str(safe_args.get("app", "")),
                str(safe_args.get("target", "")),
                cancel_event=cancel_event,
            )
        if tool == "windows_setting":
            act = str(safe_args.get("action", "") or "").strip().lower()
            if act in {"sleep", "restart", "shutdown"}:
                label = {"sleep": "put this PC to sleep", "restart": "restart this computer", "shutdown": "shut down this computer"}[act]
                # Never trust confirmed=True from an LLM for power actions.
                approved = bool(confirm_action and confirm_action(f"Are you sure you want to {label}?", cancel_event))
                if cancel_event is not None and cancel_event.is_set():
                    return False, "Canceled."
                return windows_setting(act, confirm=None, cancel_event=cancel_event, confirmed=approved)
            return windows_setting(act, confirm=confirm_action, cancel_event=cancel_event)
        if tool == "open_via_start_search":
            return open_via_start_search(str(safe_args.get("app_name", "")))
        if tool == "focus_window":
            return focus_window(str(safe_args.get("name", "")))
        if tool == "arrange_windows":
            return arrange_windows(str(safe_args.get("mode", "auto")))
        if tool == "task_view":
            return task_view()
        if tool == "snap_layout":
            return snap_layout()
        if tool == "virtual_desktop":
            return virtual_desktop(str(safe_args.get("action", "")))
        if tool == "show_desktop":
            return show_desktop()
        if tool == "minimize_all":
            return minimize_all()
        if tool == "pin_window":
            target_name = safe_args.get("name")
            return pin_window(str(target_name) if target_name else None, bool(safe_args.get("pin", True)))
        if tool == "find_on_page":
            return find_on_page(str(safe_args.get("query", "")))
        if tool == "zoom":
            return zoom(str(safe_args.get("action", "")))
        if tool == "previous_window":
            return previous_window()
        if tool == "open_windows_panel":
            return open_windows_panel(str(safe_args.get("panel", "")))
        if tool == "force_kill_app":
            target_name = str(safe_args.get("name", "") or "").strip()
            if not target_name:
                return False, "Please specify an app to force-kill."
            approved = bool(
                confirm_action
                and confirm_action(f"Force-kill '{target_name}' immediately? Unsaved work may be lost.", cancel_event)
            )
            if cancel_event is not None and cancel_event.is_set():
                return False, "Canceled."
            return force_kill_app(target_name, confirmed=approved)
        if tool == "open_folder":
            return open_folder(str(safe_args.get("folder", "")))
        if tool == "read_and_summarize_file":
            import mivi.tools.file_reader as file_reader
            q = safe_args.get("question")
            return file_reader.read_and_summarize_file(
                str(safe_args.get("path_or_latest", "")),
                str(q) if q is not None else None,
                cancel_event=cancel_event,
            )
        if tool == "trash_file":
            path = str(safe_args.get("path", "") or "").strip()
            if not path:
                return False, "No file path specified."
            # Never trust confirmed=True from an LLM; always verify interactively.
            approved = bool(
                confirm_action
                and confirm_action(f"Move to Recycle Bin?\n\n{path}", cancel_event)
            )
            if cancel_event is not None and cancel_event.is_set():
                return False, "Canceled."
            return trash_file(path, confirmed=approved)
        if tool == "empty_recycle_bin":
            approved = bool(
                confirm_action
                and confirm_action(
                    "Permanently empty the Recycle Bin? This cannot be undone.",
                    cancel_event,
                )
            )
            if cancel_event is not None and cancel_event.is_set():
                return False, "Canceled."
            return empty_recycle_bin(confirmed=approved)
        if tool == "gmail_list_unread":
            import mivi.tools.integrations as integrations
            return integrations.gmail_list_unread(safe_args.get("max_results", 5))
        if tool == "gmail_read":
            import mivi.tools.integrations as integrations
            return integrations.gmail_read(str(safe_args.get("message_id", "")))
        if tool == "gmail_draft":
            import mivi.tools.integrations as integrations
            return integrations.gmail_draft(
                str(safe_args.get("to", "")),
                str(safe_args.get("subject", "")),
                str(safe_args.get("body", "")),
            )
        if tool == "gmail_send":
            import mivi.tools.integrations as integrations
            to = str(safe_args.get("to", "") or "").strip()
            subject = str(safe_args.get("subject", "") or "").strip()
            body = str(safe_args.get("body", "") or "").strip()
            approved = bool(
                confirm_action
                and confirm_action(
                    f"Send email to {to}?\nSubject: {subject}\n\n{body}",
                    cancel_event,
                )
            )
            if cancel_event is not None and cancel_event.is_set():
                return False, "Canceled."
            return integrations.gmail_send(to, subject, body, confirmed=approved)
        if tool == "cal_list_events":
            import mivi.tools.integrations as integrations
            return integrations.cal_list_events(
                safe_args.get("max_results", 10),
                safe_args.get("days", 7),
            )
        if tool == "cal_add_event":
            import mivi.tools.integrations as integrations
            return integrations.cal_add_event(
                str(safe_args.get("summary", "")),
                str(safe_args.get("start_iso", "")),
                safe_args.get("end_iso"),
                str(safe_args.get("description", "")),
            )
        if tool == "telegram_send":
            import mivi.tools.integrations as integrations
            chat_id = str(safe_args.get("chat_id", "") or "").strip()
            body = str(safe_args.get("text", "") or "").strip()
            approved = bool(
                confirm_action
                and confirm_action(
                    f"Send Telegram message to {chat_id or 'default chat'}?\n\n{body}",
                    cancel_event,
                )
            )
            if cancel_event is not None and cancel_event.is_set():
                return False, "Canceled."
            return integrations.telegram_send(chat_id, body, confirmed=approved)
        if tool == "slack_send":
            import mivi.tools.integrations as integrations
            channel = str(safe_args.get("channel", "") or "").strip()
            body = str(safe_args.get("text", "") or "").strip()
            approved = bool(
                confirm_action
                and confirm_action(
                    f"Send Slack message to {channel or 'default channel'}?\n\n{body}",
                    cancel_event,
                )
            )
            if cancel_event is not None and cancel_event.is_set():
                return False, "Canceled."
            return integrations.slack_send(channel, body, confirmed=approved)
        if tool == "listen_system_audio":
            import mivi.audio.audio_io as audio_io
            return audio_io.listen_system_audio(
                safe_args.get("seconds", 15),
                summarize=bool(safe_args.get("summarize", False)),
            )
        if tool == "wa_open_chat":
            import mivi.tools.whatsapp_tools as whatsapp_tools
            return whatsapp_tools.wa_open_chat(str(safe_args.get("contact_or_group", "")))
        if tool == "wa_read_messages":
            import mivi.tools.whatsapp_tools as whatsapp_tools
            return whatsapp_tools.wa_read_messages(
                str(safe_args.get("contact_or_group", "")),
                safe_args.get("count", 10),
            )
        if tool == "wa_draft_message":
            import mivi.tools.whatsapp_tools as whatsapp_tools
            return whatsapp_tools.wa_draft_message(
                str(safe_args.get("contact_or_group", "")),
                str(safe_args.get("text", "")),
            )
        if tool == "wa_send_confirmed_message":
            import mivi.tools.whatsapp_tools as whatsapp_tools
            contact = str(safe_args.get("contact_or_group", "") or "").strip()
            text = str(safe_args.get("text", "") or "").strip()
            if not contact or not text:
                draft = whatsapp_tools.get_last_draft()
                if draft:
                    contact = contact or draft.get("contact", "")
                    text = text or draft.get("text", "")
            if not contact or not text:
                return False, "No pending WhatsApp draft to send. Draft a message first."
            # Never trust confirmed=True from an LLM; always verify with the user.
            approved = bool(
                confirm_action
                and confirm_action(
                    f"Send this WhatsApp message to {contact}?\n\n{text}",
                    cancel_event,
                )
            )
            if cancel_event is not None and cancel_event.is_set():
                return False, "Canceled."
            if not approved:
                return whatsapp_tools.wa_send_confirmed_message(contact, text, confirmed=False)
            return whatsapp_tools.wa_send_confirmed_message(contact, text, confirmed=True)
        if tool == "wa_start_call":
            import mivi.tools.whatsapp_tools as whatsapp_tools
            return whatsapp_tools.wa_start_call(
                str(safe_args.get("contact_or_group", "")),
                bool(safe_args.get("video", False)),
            )
        if tool == "log_journal":
            return log_journal(safe_args.get("text"))
        if tool == "log_workout":
            return log_workout(safe_args.get("entry"))
        if tool == "log_expense":
            return log_expense(safe_args.get("amount"), safe_args.get("item"), safe_args.get("category", "general"))
        if tool == "expense_summary":
            return expense_summary(safe_args.get("period", "today"))
        if tool == "add_to_list":
            return add_to_list(safe_args.get("list_name"), safe_args.get("item"))
        if tool == "read_list":
            return read_list(safe_args.get("list_name"))
        if tool == "start_bansuri_practice":
            return start_bansuri_practice(safe_args.get("minutes", 30), request_timer)
        if tool == "night_mode":
            return night_mode(safe_args.get("sleep"), confirm_action, cancel_event)
        if tool == "explain_or_translate_selected":
            return explain_or_translate_selected(safe_args.get("mode", "explain"), assist_text,
                                                 display_text, cancel_event)
        if tool == "snap_window":
            return snap_window(str(safe_args.get("name", "")), str(safe_args.get("side", "")))
        if tool == "launch_workspace":
            return launch_workspace(str(safe_args.get("name", "")), cancel_event, confirm_action)
        if tool == "run_macro":
            import mivi.core.macros as macros
            return macros.run_macro(
                str(safe_args.get("name", "")),
                cancel_event=cancel_event,
                confirm_action=confirm_action,
            )
        if tool == "list_macros":
            import mivi.core.macros as macros
            return macros.list_macros()
        if tool == "play_spotify":
            return play_spotify(str(safe_args.get("query", "")))
        if tool == "play_youtube":
            return play_youtube(str(safe_args.get("query", "")))
        if tool == "open_youtube_item":
            return open_youtube_item(safe_args.get("index"))
        if tool == "play_youtube_index":
            return play_youtube_index(safe_args.get("index"))
        if tool == "youtube_control":
            return youtube_control(str(safe_args.get("action", "")), safe_args.get("value"))
        if tool == "screen_recorder":
            import mivi.tools.capture_tools as capture_tools
            return capture_tools.screen_recorder(
                action=str(safe_args.get("action", "status")),
                mode=str(safe_args.get("mode", "full")),
                fps=safe_args.get("fps"),
                with_audio=bool(safe_args.get("with_audio", False)),
            )
        if tool == "voice_memo":
            import mivi.tools.capture_tools as capture_tools
            return capture_tools.voice_memo(action=str(safe_args.get("action", "status")))
        if tool == "screen_utility":
            import mivi.tools.capture_tools as capture_tools
            return capture_tools.screen_utility(action=str(safe_args.get("action", "region_snip")))
        if tool == "list_chrome_profiles":
            return list_chrome_profiles()
        if tool == "switch_chrome_profile":
            raw_prof = safe_args.get("profile") or safe_args.get("profile_name")
            return switch_chrome_profile(str(raw_prof).strip() if raw_prof is not None else None)
        if tool == "list_chrome_tabs":
            return list_chrome_tabs()
        if tool == "click_dom_target":
            target = safe_args.get("target")
            index = safe_args.get("index")
            return click_dom_target(
                str(target) if target is not None else None,
                int(index) if index is not None else None,
            )
        if tool == "get_page_summary_text":
            return get_page_summary_text(int(safe_args.get("max_chars", 4000)))
        if tool == "add_reminder":
            return add_reminder(str(safe_args.get("text", "")), safe_args.get("minutes_from_now"))
        if tool == "list_reminders":
            return list_reminders()
        if tool == "morning_brief":
            return morning_brief()
        if tool == "open_notepad_and_write":
            return open_notepad_and_write(str(safe_args.get("text", "")), cancel_event)
        if tool == "scroll":
            return scroll(str(safe_args.get("direction", "down")), safe_args.get("amount", 5))
        if tool == "auto_scroll":
            return auto_scroll(
                str(safe_args.get("action", "start")),
                str(safe_args.get("direction", "down")),
                safe_args.get("speed"),
            )
        if tool == "media_control":
            return media_control(str(safe_args.get("action", "")))
        if tool == "open_project":
            return open_project(str(safe_args.get("name", "")))
        if tool == "kill_port":
            return kill_port(safe_args.get("port"), confirm_action, cancel_event)
        if tool == "git_status":
            return git_status(str(safe_args.get("project", "")))
        if tool == "git_quick_commit":
            return git_quick_commit(str(safe_args.get("project", "")), str(safe_args.get("message", "")),
                                    confirm_action, cancel_event)
        if tool == "paste_from_history":
            return paste_from_history(safe_args.get("index"), cancel_event)
        if tool == "insert_snippet":
            return insert_snippet(str(safe_args.get("name", "")), cancel_event)
        if tool == "transform_selected_text":
            return transform_selected_text(str(safe_args.get("instruction", "")), transform_text, cancel_event)
        if tool == "system_status":
            return system_status()
        if tool == "set_volume":
            return set_volume(safe_args.get("level"))
        if tool == "toggle_mute":
            return toggle_mute()
        if tool == "media_key":
            return media_key(str(safe_args.get("action", "")))
        if tool == "set_brightness":
            return set_brightness(safe_args.get("level"))
        if tool == "set_timer":
            return set_timer(safe_args.get("minutes"), safe_args.get("label", "Timer"), request_timer)
        if tool == "recent_files":
            return recent_files(str(safe_args.get("folder", "downloads")), safe_args.get("count", 5))
        if tool == "open_latest_file":
            return open_latest_file(str(safe_args.get("folder", "downloads")), safe_args.get("ext"),
                                    confirm_action, cancel_event)
        if tool == "window_action":
            return window_action(str(safe_args.get("name", "")), str(safe_args.get("action", "")))
        if tool == "list_folder":
            return list_folder(str(safe_args.get("folder", "")))
        if tool == "organize_folder":
            return organize_folder(str(safe_args.get("folder", "")), safe_args.get("dry_run", True) is not False,
                                   cancel_event=cancel_event)
        if tool == "quit_assistant":
            return quit_assistant(request_quit)
        if tool == "take_screenshot":
            return take_screenshot(str(safe_args.get("mode", "full")), bool(safe_args.get("save", True)))
        if tool == "paste_screenshot":
            app = safe_args.get("app")
            target = safe_args.get("target")
            reuse = bool(safe_args.get("reuse_clipboard", True))
            return paste_screenshot(
                str(app) if app else None,
                str(safe_args.get("mode", "full")),
                bool(safe_args.get("press_enter", False)),
                cancel_event=cancel_event,
                target=str(target) if target else None,
                reuse_clipboard=reuse,
            )
        if tool == "paste_last_screenshot":
            app = safe_args.get("app")
            return paste_last_screenshot(str(app) if app else None, bool(safe_args.get("press_enter", False)),
                                         cancel_event=cancel_event)
        if tool == "open_app":
            return open_app(str(safe_args.get("name", "")))
        if tool == "close_app":
            return close_app(str(safe_args.get("name", "")))
        if tool == "switch_app":
            return switch_app(str(safe_args.get("name", "")))
        if tool == "open_url":
            return open_url(str(safe_args.get("url", "")))
        if tool == "chrome_tab_action":
            target = safe_args.get("target")
            return chrome_tab_action(
                str(safe_args.get("action", "")),
                str(target) if target is not None else None,
                cancel_event=cancel_event,
            )
        if tool == "type_text":
            target = safe_args.get("target")
            return type_text(
                str(safe_args.get("text", "")),
                bool(safe_args.get("press_enter", False)),
                str(target) if target is not None else None,
            )
        if tool == "press_key":
            return press_key(str(safe_args.get("key", "")))
        if tool == "save_note":
            title = safe_args.get("title")
            return save_note(
                str(safe_args.get("text", "")),
                str(title) if title is not None else None,
            )
        if tool == "search_files":
            folder = safe_args.get("folder")
            return search_files(
                str(safe_args.get("query", "")),
                str(folder) if folder is not None else None,
                cancel_event=cancel_event,
            )
        if tool == "open_file":
            app = safe_args.get("app")
            return open_file(
                str(safe_args.get("path", "")),
                str(app) if app is not None else None,
            )
        if tool == "move_file":
            return move_file(
                str(safe_args.get("src", "")),
                str(safe_args.get("dst_folder", "")),
            )
        if tool == "undo_last_file_action":
            return undo_last_file_action()
        return False, f"Unknown tool: {tool}"
    except pyautogui.FailSafeException:
        return False, "Action aborted (PyAutoGUI failsafe triggered)"
    except Exception as exc:
        return False, f"Tool '{tool}' error: {exc}"
