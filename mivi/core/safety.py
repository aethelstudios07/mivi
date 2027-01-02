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

# Only tools that ingest external page/body content taint SessionMemory across turns.
SESSION_TAINT_TOOLS: frozenset[str] = frozenset({
    "describe_screen",
    "get_page_summary_text",
    "read_and_summarize_file",
    "gmail_list_unread",
    "gmail_read",
    "wa_read_messages",
    "listen_system_audio",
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

READ_ONLY_TOOLS: frozenset[str] = frozenset({
    "search_files",
    "list_folder",
    "recent_files",
    "system_status",
    "expense_summary",
    "read_list",
    "list_reminders",
    "morning_brief",
    "git_status",
    "list_macros",
    "list_chrome_tabs",
    "list_chrome_profiles",
    "get_page_summary_text",
    "describe_screen",
    "uia_list_elements",
    "uia_find_element",
    "read_and_summarize_file",
    "gmail_list_unread",
    "gmail_read",
    "cal_list_events",
    "wa_read_messages",
    "listen_system_audio",
    "explain_or_translate_selected",
})

STATE_CHANGING_EXFIL_TOOLS: frozenset[str] = frozenset({
    "open_url",
    "click_dom_target",
    "click_dom_number",
    "look_and_click",
    "uia_click",
    "uia_fill_field",
    "press_key",
    "move_file",
    "organize_folder",
    "trash_file",
    "empty_recycle_bin",
    "open_file",
    "gmail_send",
    "gmail_draft",
    "wa_send_confirmed_message",
    "telegram_send",
    "slack_send",
    "git_commit",
    "git_quick_commit",
    "force_kill_app",
    "windows_setting",
    "run_macro",
})

RISKY_TARGET_RE = re.compile(
    r"\b(?:delete|pay|buy|send|confirm|publish|uninstall)\b",
    re.IGNORECASE,
)

EXECUTABLE_EXTENSIONS: frozenset[str] = frozenset({
    ".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js",
    ".msi", ".lnk", ".reg", ".scr", ".hta", ".jar",
    ".py", ".pyw", ".com", ".pif", ".wsf", ".msc", ".cpl", ".chm",
})

_POWER_OR_SECURITY_SETTINGS = frozenset({
    "sleep", "restart", "shutdown", "defender", "firewall",
    "security", "uac", "proxy", "vpn", "developer",
})

_SAFE_MACRO_ACTIONS = frozenset({
    "open_app",
    "open_url",
    "snap_window",
    "minimize_app",
    "set_volume",
    "set_brightness",
    "wait",
    "night_mode",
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


def _is_risky_tainted_press_key(key: str) -> bool:
    raw = str(key or "").strip().lower()
    if not raw:
        return False
    if is_dangerous_hotkey(raw):
        return True
    parts = [p.strip() for p in raw.split("+") if p.strip()]
    if len(parts) > 1:
        return True
    return any(p in {"enter", "return"} for p in parts)


def _is_power_or_security_setting(action: str) -> bool:
    act = str(action or "").strip().lower()
    if not act:
        return False
    return act in _POWER_OR_SECURITY_SETTINGS or any(
        tok in act for tok in ("sleep", "restart", "shutdown", "firewall", "defender", "security", "proxy", "uac")
    )


def validate_macro_step(step: dict[str, Any]) -> tuple[bool, str]:
    """Validate a single macros.yaml step against safety rules before loading/execution."""
    if not isinstance(step, dict):
        return False, "Macro step must be a mapping."
    action = str(step.get("action") or "").strip().lower()
    if action not in _SAFE_MACRO_ACTIONS:
        return False, f"Blocked disallowed macro action '{action}'."
    if action == "open_app":
        raw_name = str(step.get("name") or "").strip()
        if not raw_name:
            return False, "Macro open_app step is missing 'name'."
        if is_blocked_secret_path(raw_name):
            return False, f"Blocked secret path in macro open_app: '{raw_name}'."
        if is_executable_file(raw_name):
            # Allow simple bare Windows app names like "chrome.exe" or "notepad.exe", block paths & scripts.
            suf = Path(raw_name).suffix.lower()
            has_sep = ("/" in raw_name) or ("\\" in raw_name) or (":" in raw_name)
            if has_sep or suf != ".exe":
                return False, f"Blocked executable/script in macro open_app: '{raw_name}'."
    elif action == "open_url":
        raw_url = str(step.get("url") or "").strip().lower()
        if not raw_url.startswith(("http://", "https://")):
            return False, f"Blocked non-http(s) URL in macro open_url: '{raw_url}'."
    return True, ""


def requires_untrusted_confirmation(tool: str, args: dict[str, Any] | None = None) -> bool:
    """Return True if a tool call must pause for confirmation under untrusted/tainted content."""
    safe_args = args if isinstance(args, dict) else {}
    if tool in READ_ONLY_TOOLS:
        return False
    if tool in SENSITIVE_WRITE_TOOLS:
        return True
    if tool == "windows_setting":
        return _is_power_or_security_setting(str(safe_args.get("action", "") or ""))
    if tool == "press_key":
        return _is_risky_tainted_press_key(str(safe_args.get("key") or ""))
    if tool == "open_file" and is_executable_file(str(safe_args.get("path") or "")):
        return True
    if tool in STATE_CHANGING_EXFIL_TOOLS:
        return True
    return False


def requires_pending_confirmation(
    tool_name: str,
    tool_args: dict[str, Any] | None,
    turn_saw_untrusted: bool = False,
    *,
    active_window: dict[str, Any] | None = None,
    session_tainted: bool = False,
    from_fast_route: bool = False,
) -> tuple[bool, str]:
    """Return (needs_confirm, reason) for the PendingAction confirmation flow."""
    safe_args = tool_args if isinstance(tool_args, dict) else {}
    is_tainted = bool(turn_saw_untrusted or session_tainted)
    if tool_name in SENSITIVE_WRITE_TOOLS:
        reason = "untrusted_content" if is_tainted else "sensitive_action"
        return True, reason
    if tool_name == "windows_setting":
        act = str(safe_args.get("action", "") or "").strip().lower()
        if act in {"sleep", "restart", "shutdown"}:
            return True, "power_action"
        if is_tainted and not from_fast_route and _is_power_or_security_setting(act):
            return True, "untrusted_content"
    if tool_name in {"look_and_click", "uia_click", "click_dom_target"}:
        if is_tainted and not from_fast_route:
            return True, "untrusted_content"
        target = str(safe_args.get("target", "") or "")
        if is_risky_target(target):
            return True, "risky_click"
    if tool_name == "press_key" and is_dangerous_hotkey(str(safe_args.get("key") or "")):
        return True, "dangerous_hotkey"
    if tool_name == "open_file" and is_executable_file(str(safe_args.get("path") or "")):
        return True, "executable_file"
    if tool_name in {"type_text", "type_in_page"}:
        explicit_target = str(safe_args.get("target") or "").strip().lower()
        if bool(safe_args.get("press_enter", False)) and bool(_cfg.SAFETY_CONFIRM_TERMINAL_ENTER):
            if is_terminal_or_run_dialog(active_window) or explicit_target in {"terminal", "powershell", "pwsh", "cmd", "run"}:
                return True, "terminal_enter"
        if explicit_target and is_risky_target(explicit_target):
            return True, "risky_click"
        return False, ""
    if is_tainted and not from_fast_route and requires_untrusted_confirmation(tool_name, safe_args):
        return True, "untrusted_content"
    return False, ""
