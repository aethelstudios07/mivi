"""Short-term rolling conversational memory for Mivi (preserves untrusted wrapping)."""

from __future__ import annotations

import re
import threading
from collections import deque
from dataclasses import dataclass

MAX_TURNS = 6
MAX_TOOL_SUMMARY_CHARS = 300
MAX_TOTAL_CHARS = 6000


def _wrap_untrusted(text: str) -> str:
    safe = re.sub(r"</\s*untrusted_data\s*>", "[/untrusted_data]", str(text or ""), flags=re.IGNORECASE)
    return f"<untrusted_data>\n{safe}\n</untrusted_data>"


@dataclass
class TurnRecord:
    user: str
    reply: str
    tool_summary: str = ""
    untrusted: bool = False
    domain: str = ""

    def render(self) -> str:
        safe_user = re.sub(r"</?\s*untrusted_data\s*>", "[untrusted_data]", self.user, flags=re.IGNORECASE)
        reply_text = _wrap_untrusted(self.reply) if self.untrusted else self.reply
        parts = [f"User: {safe_user}", f"Mivi: {reply_text}"]
        if self.tool_summary:
            summary = (
                _wrap_untrusted(self.tool_summary) if self.untrusted else self.tool_summary
            )
            parts.append(f"Tool: {summary}")
        return "\n".join(parts)


class SessionMemory:
    """Thread-safe rolling buffer of the last 6 conversation turns (~6,000 chars cap)."""

    def __init__(
        self,
        max_turns: int = MAX_TURNS,
        max_tool_chars: int = MAX_TOOL_SUMMARY_CHARS,
        max_total_chars: int = MAX_TOTAL_CHARS,
    ) -> None:
        self._max_turns = max(1, int(max_turns))
        self._max_tool_chars = max(50, int(max_tool_chars))
        self._max_total_chars = max(300, int(max_total_chars))
        self._lock = threading.Lock()
        self._turns: deque[TurnRecord] = deque(maxlen=self._max_turns)
        self._last_domain: str = ""
        self._session_tainted: bool = False
        self._taint_sources: list[str] = []

    @property
    def last_domain(self) -> str | None:
        with self._lock:
            return self._last_domain or None

    @property
    def session_tainted(self) -> bool:
        with self._lock:
            return self._session_tainted

    @property
    def taint_sources(self) -> list[str]:
        with self._lock:
            return list(self._taint_sources)

    def is_tainted(self) -> bool:
        with self._lock:
            return self._session_tainted

    def mark_tainted(self, source: str) -> None:
        label = str(source or "").strip() or "untrusted"
        with self._lock:
            self._session_tainted = True
            if label not in self._taint_sources and len(self._taint_sources) < 20:
                self._taint_sources.append(label)

    def add_turn(
        self,
        user_text: str,
        reply: str,
        tool_summary: str = "",
        untrusted: bool = False,
        domain: str = "",
        taint_session: bool | None = None,
    ) -> None:
        clean_user = re.sub(r"\s+", " ", str(user_text or "")).strip()[:400]
        clean_reply = re.sub(r"\s+", " ", str(reply or "")).strip()[:400]
        clean_tool = re.sub(r"\s+", " ", str(tool_summary or "")).strip()
        if len(clean_tool) > self._max_tool_chars:
            clean_tool = clean_tool[: self._max_tool_chars - 3].rstrip() + "..."
        rec = TurnRecord(
            user=clean_user,
            reply=clean_reply,
            tool_summary=clean_tool,
            untrusted=bool(untrusted),
            domain=str(domain or "").strip(),
        )
        should_taint = rec.untrusted if taint_session is None else bool(taint_session)
        with self._lock:
            self._turns.append(rec)
            if rec.domain:
                self._last_domain = rec.domain
            if should_taint:
                self._session_tainted = True
                src_label = rec.domain or "untrusted_turn"
                if src_label not in self._taint_sources and len(self._taint_sources) < 20:
                    self._taint_sources.append(src_label)
            self._trim_locked()

    def _trim_locked(self) -> None:
        while len(self._turns) > 1:
            total = sum(len(t.render()) + 2 for t in self._turns)
            if total <= self._max_total_chars:
                break
            self._turns.popleft()

    def format_for_llm(self) -> str:
        with self._lock:
            if not self._turns:
                return ""
            blocks = [t.render() for t in self._turns]
        joined = "\n---\n".join(blocks)
        if len(joined) > self._max_total_chars:
            joined = joined[-self._max_total_chars :]
        return joined

    def clear(self) -> None:
        with self._lock:
            self._turns.clear()
            self._last_domain = ""
            self._session_tainted = False
            self._taint_sources.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._turns)
