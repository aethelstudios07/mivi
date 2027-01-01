"""Thread-safe PendingAction confirmation state machine for Mivi."""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from typing import Any

from mivi.core.logger_setup import get_logger

log = get_logger("state")

DEFAULT_EXPIRY_SECONDS = 15.0

_AFFIRMATIVE_RE = re.compile(
    r"^(?:please\s+)?(?:yes|yeah|yep|yup|confirm|go ahead|do it|proceed|sure|ok(?:ay)?\s+(?:confirm|do it|go ahead|proceed))(?:[.!?]+)?$",
    re.IGNORECASE,
)
_NEGATIVE_RE = re.compile(
    r"^(?:please\s+)?(?:no|nope|cancel|abort|stop|never ?mind|don't(?:\s+do\s+it)?)(?:[.!?]+)?$",
    re.IGNORECASE,
)


@dataclass
class PendingAction:
    tool: str
    args: dict[str, Any]
    summary: str
    expires_at: float
    reason: str = ""

    def is_expired(self, now: float | None = None) -> bool:
        return (time.monotonic() if now is None else now) >= self.expires_at


class PendingActionStore:
    """Stores at most one active PendingAction with automatic expiry tracking."""

    def __init__(self, expiry_seconds: float = DEFAULT_EXPIRY_SECONDS) -> None:
        self._expiry_seconds = max(1.0, float(expiry_seconds))
        self._lock = threading.Lock()
        self._pending: PendingAction | None = None

    def set(
        self,
        tool: str,
        args: dict[str, Any],
        summary: str,
        reason: str = "",
        expiry_seconds: float | None = None,
    ) -> PendingAction:
        ttl = self._expiry_seconds if expiry_seconds is None else max(1.0, float(expiry_seconds))
        action = PendingAction(
            tool=str(tool),
            args=dict(args or {}),
            summary=str(summary).strip(),
            expires_at=time.monotonic() + ttl,
            reason=str(reason or "").strip(),
        )
        with self._lock:
            self._pending = action
        log.info("[TOOL] Pending confirmation armed for '%s' (expires in %.0fs).", tool, ttl)
        return action

    def get(self) -> PendingAction | None:
        with self._lock:
            action = self._pending
            if action is None:
                return None
            if action.is_expired():
                log.info("[TOOL] Pending confirmation expired for '%s'.", action.tool)
                self._pending = None
                return None
            return action

    def pop_if_valid(self) -> PendingAction | None:
        with self._lock:
            action = self._pending
            self._pending = None
            if action is None:
                return None
            if action.is_expired():
                log.info("[TOOL] Pending confirmation expired for '%s'.", action.tool)
                return None
            return action

    def clear(self, log_reason: str = "") -> PendingAction | None:
        with self._lock:
            action = self._pending
            self._pending = None
        if action is not None and log_reason:
            log.info("[TOOL] Pending confirmation cleared for '%s' (%s).", action.tool, log_reason)
        return action


def classify_confirmation_reply(transcript: str) -> str | None:
    """Return 'confirm', 'cancel', or None for an unrelated command."""
    text = re.sub(r"\s+", " ", (transcript or "").strip())
    if not text:
        return None
    if _AFFIRMATIVE_RE.fullmatch(text):
        return "confirm"
    if _NEGATIVE_RE.fullmatch(text):
        return "cancel"
    return None


def build_action_summary(tool: str, args: dict[str, Any]) -> str:
    """Create a short, exact confirmation summary suitable for TTS and the pill."""
    a = args if isinstance(args, dict) else {}
    if tool == "trash_file":
        return f"move {a.get('path', 'that file')} to Recycle Bin"
    if tool == "empty_recycle_bin":
        return "permanently empty the Recycle Bin"
    if tool == "wa_send_confirmed_message":
        recipient = a.get("contact_or_group") or "recipient"
        text = str(a.get("text") or "")[:60]
        return f"send WhatsApp to {recipient}: '{text}'"
    if tool == "gmail_send":
        return f"send email to {a.get('to', 'recipient')} ({str(a.get('subject') or 'no subject')[:40]})"
    if tool == "telegram_send":
        return f"send Telegram to {a.get('chat_id') or 'default chat'}: '{str(a.get('text') or '')[:50]}'"
    if tool == "slack_send":
        return f"send Slack to {a.get('channel') or 'default channel'}: '{str(a.get('text') or '')[:50]}'"
    if tool == "force_kill_app":
        return f"force-kill {a.get('name', 'app')}"
    if tool == "windows_setting":
        act = str(a.get("action") or "").lower()
        labels = {
            "sleep": "put this PC to sleep",
            "restart": "restart this computer",
            "shutdown": "shut down this computer",
        }
        return labels.get(act, f"run {act}")
    if tool in {"look_and_click", "click_dom_target", "uia_click"}:
        return f"click '{a.get('target', 'target')}' on screen"
    if tool == "press_key":
        return f"press hotkey '{a.get('key', '')}'"
    if tool == "open_file":
        return f"open executable/script '{a.get('path', '')}'"
    if tool == "type_text":
        preview = str(a.get("text") or "")[:40]
        return f"run '{preview}' with Enter"
    return f"run {tool}"
