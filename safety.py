"""Centralized confirmation and untrusted-content safety rules for Mivi."""

from __future__ import annotations

import re
from typing import Any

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


def is_risky_target(text: str) -> bool:
    """Return True if a click target label refers to a risky or irreversible action."""
    return bool(RISKY_TARGET_RE.search(str(text or "")))


def requires_untrusted_confirmation(tool: str, args: dict[str, Any] | None = None) -> bool:
    """Return True if a tool call must pause for confirmation after untrusted content."""
    safe_args = args if isinstance(args, dict) else {}
    if tool in SENSITIVE_WRITE_TOOLS or tool in {"look_and_click", "uia_click"}:
        return True
    if tool == "windows_setting":
        act = str(safe_args.get("action", "") or "").strip().lower()
        return act in {"sleep", "restart", "shutdown"}
    return False


def requires_pending_confirmation(
    tool_name: str,
    tool_args: dict[str, Any] | None,
    turn_saw_untrusted: bool = False,
    *,
    active_window: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Return (needs_confirm, reason) for the PendingAction confirmation flow."""
    del active_window
    safe_args = tool_args if isinstance(tool_args, dict) else {}
    if tool_name in SENSITIVE_WRITE_TOOLS:
        reason = "untrusted_content" if turn_saw_untrusted else "sensitive_action"
        return True, reason
    if tool_name == "windows_setting":
        act = str(safe_args.get("action", "") or "").strip().lower()
        if act in {"sleep", "restart", "shutdown"}:
            return True, "power_action"
    if tool_name in {"look_and_click", "uia_click"}:
        if turn_saw_untrusted:
            return True, "untrusted_content"
        target = str(safe_args.get("target", "") or "")
        if is_risky_target(target):
            return True, "risky_click"
    return False, ""
