"""Centralized confirmation and untrusted-content safety rules for Mivi."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import mivi.core.config as _cfg

UNTRUSTED_TOOLS: frozenset[str] = frozenset({
    "read_and_summarize_file",
    "describe_screen",
    "gmail_list_unread",
    "gmail_read",
    "wa_read_messages",
    "listen_system_audio",
    "list_chrome_tabs",
    "get_page_summary_text",
})

SENSITIVE_WRITE_TOOLS: frozenset[str] = frozenset({
    "trash_file",
    "empty_recycle_bin",
    "gmail_send",
    "wa_send_confirmed_message",
    "telegram_send",
    "slack_send",
    "force_kill_app",
})

RISKY_TARGET_RE = re.compile(
    r"\b(?:delete|pay|buy|send|confirm|publish|uninstall)\b",
    re.IGNORECASE,
)

EXECUTABLE_EXTENSIONS: frozenset[str] = frozenset({
    ".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js",
    ".msi", ".lnk", ".reg", ".scr", ".hta", ".jar",
})

_KEY_NORM: dict[str, str] = {
    "windows": "win",
    "super": "win",
    "meta": "win",
    "lwin": "win",
    "rwin": "win",
    "winleft": "win",
    "winright": "win",
    "del": "delete",
    "shiftleft": "shift",
    "shiftright": "shift",
}

DANGEROUS_HOTKEYS: frozenset[frozenset[str]] = frozenset({
    frozenset({"win", "r"}),
    frozenset({"win", "x"}),
    frozenset({"shift", "delete"}),
})

TERMINAL_PROCESSES: frozenset[str] = frozenset({
    "windowsterminal.exe",
    "powershell.exe",
    "pwsh.exe",
    "cmd.exe",
})

_IDE_PROCESSES: frozenset[str] = frozenset({
    "code.exe",
    "antigravity.exe",
    "antigravity ide.exe",
})


def is_blocked_secret_path(path: str | Path) -> bool:
    """Return True for %LOCALAPPDATA%\\Mivi paths and sensitive credential/key filenames."""
    raw_str = os.path.expandvars(os.path.expanduser(str(path or "").strip()))
    if not raw_str:
        return False
    candidate = Path(raw_str)
    try:
        resolved = candidate.resolve()
    except OSError:
        resolved = candidate

    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    mivi_secret_dir = (Path(local_app) / "Mivi") if local_app else (Path.home() / ".mivi")
    try:
        mivi_dir_resolved = mivi_secret_dir.resolve()
    except OSError:
        mivi_dir_resolved = mivi_secret_dir
    for check in (candidate, resolved):
        for root in (mivi_secret_dir, mivi_dir_resolved):
            try:
                if check.is_relative_to(root):
                    return True
            except (OSError, ValueError):
                pass
        parts_low = [p.lower() for p in check.parts]
        for idx in range(len(parts_low) - 1):
            if parts_low[idx] == "mivi" and idx > 0 and parts_low[idx - 1] in {"local", ".mivi"}:
                return True

    for name_raw in (candidate.name, resolved.name):
        name = name_raw.lower()
        if not name:
            continue
        if name == ".env":
            return True
        if name.startswith(".env.") and name != ".env.example":
            return True
        if name.startswith("bridge_secret"):
            return True
        if name in {"credentials.json", "token.json"}:
            return True
        if "client_secret" in name:
            return True
        if name.endswith(".pem") or name.endswith(".key"):
            return True
    return False


def is_risky_target(text: str) -> bool:
    """Return True if a click target label refers to a risky or irreversible action."""
    return bool(RISKY_TARGET_RE.search(str(text or "")))


def is_dangerous_hotkey(key: str) -> bool:
    """Return True for high-risk shell/destructive shortcuts (Win+R, Win+X, Shift+Delete)."""
    parts = [p.strip().lower() for p in str(key or "").split("+") if p.strip()]
    normalized = frozenset(_KEY_NORM.get(p, p) for p in parts)
    return normalized in DANGEROUS_HOTKEYS


def is_executable_file(path: str) -> bool:
    """Return True if path ends with an executable or script extension."""
    raw = str(path or "").strip()
    if not raw:
        return False
    return Path(raw).suffix.lower() in EXECUTABLE_EXTENSIONS


def is_terminal_or_run_dialog(active_window: dict[str, Any] | None) -> bool:
    """Return True if active window is a shell/terminal, IDE terminal, or Windows Run dialog."""
    if not isinstance(active_window, dict):
        return False
    proc = str(active_window.get("process") or "").strip().lower()
    title = str(active_window.get("title") or "").strip().lower()
    if active_window.get("is_terminal") is True:
        return True
    if proc in TERMINAL_PROCESSES:
        return True
    if title == "run" and (not proc or proc == "explorer.exe"):
        return True
    if proc in _IDE_PROCESSES and any(tok in title for tok in ("terminal", "powershell", "pwsh", "cmd", "command prompt")):
        return True
    return False


def requires_untrusted_confirmation(tool: str, args: dict[str, Any] | None = None) -> bool:
    """Return True if a tool call must pause for confirmation after untrusted content."""
    safe_args = args if isinstance(args, dict) else {}
    if tool in SENSITIVE_WRITE_TOOLS or tool in {"look_and_click", "uia_click", "click_dom_target"}:
        return True
    if tool == "windows_setting":
        act = str(safe_args.get("action", "") or "").strip().lower()
        return act in {"sleep", "restart", "shutdown"}
    if tool == "press_key" and is_dangerous_hotkey(str(safe_args.get("key") or "")):
        return True
    if tool == "open_file" and is_executable_file(str(safe_args.get("path") or "")):
        return True
    return False


def requires_pending_confirmation(
    tool_name: str,
    tool_args: dict[str, Any] | None,
    turn_saw_untrusted: bool = False,
    *,
    active_window: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Return (needs_confirm, reason) for the PendingAction confirmation flow."""
    safe_args = tool_args if isinstance(tool_args, dict) else {}
    if tool_name in SENSITIVE_WRITE_TOOLS:
        reason = "untrusted_content" if turn_saw_untrusted else "sensitive_action"
        return True, reason
    if tool_name == "windows_setting":
        act = str(safe_args.get("action", "") or "").strip().lower()
        if act in {"sleep", "restart", "shutdown"}:
            return True, "power_action"
    if tool_name in {"look_and_click", "uia_click", "click_dom_target"}:
        if turn_saw_untrusted:
            return True, "untrusted_content"
        target = str(safe_args.get("target", "") or "")
        if is_risky_target(target):
            return True, "risky_click"
    if tool_name == "press_key" and is_dangerous_hotkey(str(safe_args.get("key") or "")):
        return True, "dangerous_hotkey"
    if tool_name == "open_file" and is_executable_file(str(safe_args.get("path") or "")):
        return True, "executable_file"
    if tool_name == "type_text" and bool(safe_args.get("press_enter", False)) and bool(_cfg.SAFETY_CONFIRM_TERMINAL_ENTER):
        explicit_target = str(safe_args.get("target") or "").strip().lower()
        if is_terminal_or_run_dialog(active_window) or explicit_target in {"terminal", "powershell", "pwsh", "cmd", "run"}:
            return True, "terminal_enter"
    return False, ""
