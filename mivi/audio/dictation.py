"""Continuous dictation on AudioManager's shared stream with safe scratch-that & clipboard restore."""

from __future__ import annotations

import re
import threading
import time
from typing import Any, Callable

import pyautogui
import pyperclip

import mivi.core.config as _cfg
import mivi.core.safety as _safety
from mivi.core.logger_setup import get_logger

log = get_logger("dictation")

DICTATION_SILENCE_LIMIT_SECONDS = 60.0
_BACKSPACE_INTERVAL_SECONDS = 0.002


def normalize_dictation_phrase(text: str) -> str:
    """Lowercase, collapse whitespace, and strip trailing punctuation (Whisper adds periods)."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip().lower())
    cleaned = re.sub(r"[.!?,;:]+$", "", cleaned).strip()
    cleaned = re.sub(r"^please\s+", "", cleaned).strip()
    return cleaned


def classify_dictation_utterance(text: str) -> tuple[str, str]:
    """Classify one transcribed dictation chunk as stop, scratch, new_line, new_paragraph, or text."""
    raw = (text or "").strip()
    if not raw:
        return "empty", ""
    norm = normalize_dictation_phrase(raw)
    if norm in {"stop dictation", "end dictation", "exit dictation"}:
        return "stop", ""
    if _cfg.is_feature_enabled("voice_stop") and norm in {"stop", "cancel"}:
        return "stop", ""
    if norm == "scratch that":
        return "scratch", ""
    if norm == "new line":
        return "new_line", "\n"
    if norm == "new paragraph":
        return "new_paragraph", "\n\n"
    return "text", raw


def _paste_preserving_clipboard(text: str) -> bool:
    import mivi.tools.tools as _tools

    # Never overwrite images/files on the clipboard; use SendInput Unicode directly.
    if _tools.clipboard_has_non_text():
        ok_uni, _msg = _tools.send_unicode_text(text)
        if ok_uni:
            return True
        log.warning("[DICTATION] Aborted clipboard overwrite because non-text data is present.")
        return False

    try:
        prev_clip = pyperclip.paste()
    except Exception:
        prev_clip = None
    try:
        pyperclip.copy(text)
        time.sleep(0.03)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.05)
        return True
    except Exception as exc:
        log.warning("[DICTATION] Paste failed: %s", exc)
        return False
    finally:
        if prev_clip is not None:
            time.sleep(0.03)
            try:
                pyperclip.copy(prev_clip)
            except Exception:
                pass


def _send_backspaces_fast(count: int) -> None:
    """Delete ``count`` characters cleanly with zero sluggish global pyautogui.PAUSE delay."""
    n = max(0, int(count))
    if n <= 0:
        return
    old_pause = getattr(pyautogui, "PAUSE", 0.04)
    try:
        pyautogui.PAUSE = 0.0
        pyautogui.press("backspace", presses=n, interval=_BACKSPACE_INTERVAL_SECONDS)
    finally:
        pyautogui.PAUSE = old_pause


class DictationSession:
    """Runs continuous dictation over the existing AudioManager single persistent stream."""

    def __init__(
        self,
        *,
        get_active_window: Callable[[], dict[str, Any]],
        transcribe_fn: Callable[..., str],
        on_indicator: Callable[[bool], None] | None = None,
        on_status: Callable[[str, str, str], None] | None = None,
        on_emotion: Callable[[str, int], None] | None = None,
        silence_limit_seconds: float = DICTATION_SILENCE_LIMIT_SECONDS,
    ) -> None:
        self._get_active_window = get_active_window
        self._transcribe_fn = transcribe_fn
        self._on_indicator = on_indicator
        self._on_status = on_status
        self._on_emotion = on_emotion
        self._silence_limit_s = max(1.0, float(silence_limit_seconds))
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._active = False
        self._last_hwnd = 0
        self._last_count = 0
        self._last_text = ""

    def is_active(self) -> bool:
        with self._lock:
            return self._active

    def stop(self) -> None:
        self._stop_event.set()

    def last_insertion(self) -> dict[str, Any]:
        with self._lock:
            return {
                "hwnd": self._last_hwnd,
                "count": self._last_count,
                "text": self._last_text,
            }

    def handle_utterance(
        self,
        transcript: str,
        active_window: dict[str, Any] | None = None,
    ) -> tuple[bool, str, bool]:
        """Process one transcribed chunk. Returns (ok, status, should_stop)."""
        win = active_window if active_window is not None else self._get_active_window()
        hwnd = int((win or {}).get("hwnd") or 0)
        kind, payload = classify_dictation_utterance(transcript)
        if kind == "empty":
            return True, "", False
        if kind == "stop":
            log.info("[DICTATION] Voice stop command received (%r).", transcript)
            return True, "Dictation stopped.", True

        if kind in {"new_line", "new_paragraph"}:
            if _safety.is_terminal_or_run_dialog(win):
                log.info("[DICTATION] Disabled %s inside terminal/Run dialog.", kind)
                return False, "New line disabled in terminal.", False
            presses = 1 if kind == "new_line" else 2
            old_pause = getattr(pyautogui, "PAUSE", 0.04)
            try:
                pyautogui.PAUSE = 0.0
                for _ in range(presses):
                    pyautogui.hotkey("shift", "enter")
            finally:
                pyautogui.PAUSE = old_pause
            with self._lock:
                self._last_hwnd = hwnd
                self._last_count = presses
                self._last_text = "\n" * presses
            return True, "New line" if presses == 1 else "New paragraph", False

        if kind == "scratch":
            with self._lock:
                saved_hwnd = self._last_hwnd
                saved_count = self._last_count
            if saved_count <= 0:
                return False, "Nothing to scratch.", False
            if hwnd != saved_hwnd:
                log.warning(
                    "[DICTATION] Refused scratch that (focus changed %s -> %s).",
                    saved_hwnd,
                    hwnd,
                )
                return False, "Focus changed; scratch refused.", False
            _send_backspaces_fast(saved_count)
            with self._lock:
                self._last_count = 0
                self._last_text = ""
            log.info("[DICTATION] Scratched %d char(s) from hwnd=%s.", saved_count, hwnd)
            return True, "Scratched.", False

        # Plain text insertion preserving clipboard and adding one separator space inside same window.
        with self._lock:
            same_win_cont = (
                hwnd != 0
                and self._last_hwnd == hwnd
                and self._last_count > 0
                and bool(self._last_text)
                and not self._last_text[-1].isspace()
            )
        text_to_paste = (" " + payload) if same_win_cont else payload
        if not _paste_preserving_clipboard(text_to_paste):
            return False, "Dictation paste failed.", False
        with self._lock:
            self._last_hwnd = hwnd
            self._last_count = len(text_to_paste)
            self._last_text = text_to_paste
        return True, f"Dictated {len(text_to_paste)} chars.", False

    def run(
        self,
        audio_manager: Any,
        cancel_event: threading.Event,
        audio_mode_enum: Any,
    ) -> str:
        """Continuously capture & transcribe on ``audio_manager`` until stopped, silent 60s, or STT error."""
        self._stop_event.clear()
        with self._lock:
            self._active = True
            self._last_hwnd = 0
            self._last_count = 0
            self._last_text = ""
        if self._on_indicator is not None:
            self._on_indicator(True)
        last_speech_at = time.monotonic()
        exit_reason = "Dictation stopped."
        try:
            while not cancel_event.is_set() and not self._stop_event.is_set():
                elapsed_silence = time.monotonic() - last_speech_at
                remaining = self._silence_limit_s - elapsed_silence
                if remaining <= 0.0:
                    exit_reason = "Dictation stopped (60s silence)."
                    log.info("[DICTATION] Exiting after %.0fs of silence.", self._silence_limit_s)
                    break

                audio_manager.clear_capture_events()
                audio_manager.reset_capture_diagnostics()
                audio_manager.set_mode(
                    audio_mode_enum.CAPTURING,
                    active_wait=True,
                    flush_preroll=False,
                    settle_ms=0,
                )
                got_speech = audio_manager.wait_for_silence(
                    cancel_event,
                    start_timeout=min(float(_cfg.NO_SPEECH_TIMEOUT_SECONDS), remaining),
                )
                if cancel_event.is_set() or self._stop_event.is_set():
                    audio_manager.abort_capture()
                    exit_reason = "Dictation stopped."
                    break
                if not got_speech:
                    audio_manager.set_mode(audio_mode_enum.PAUSED)
                    continue

                wav = audio_manager.stop_capture()
                if not wav:
                    continue

                meta = (
                    audio_manager.last_capture_meta()
                    if hasattr(audio_manager, "last_capture_meta")
                    else {}
                )
                try:
                    transcript = (
                        self._transcribe_fn(
                            wav,
                            max_rms=meta.get("max_rms"),
                            speech_started=meta.get("speech_started"),
                            vad_chunks=meta.get("vad_chunks"),
                        )
                        if isinstance(meta, dict) and "max_rms" in meta
                        else self._transcribe_fn(wav)
                    )
                except Exception as exc:
                    log.error("[DICTATION] STT failed (%s); exiting dictation cleanly.", exc)
                    if self._on_emotion is not None:
                        self._on_emotion("flicker", 900)
                    msg = (
                        "STT limit reached — dictation stopped."
                        if ("429" in str(exc) or "limit" in str(exc).lower())
                        else "STT unavailable — dictation stopped."
                    )
                    if self._on_status is not None:
                        self._on_status("error", "", msg)
                    exit_reason = msg
                    break

                if not (transcript or "").strip():
                    continue
                last_speech_at = time.monotonic()
                _ok, status, should_stop = self.handle_utterance(transcript)
                if should_stop:
                    exit_reason = status or "Dictation stopped."
                    break
                if self._on_status is not None and status:
                    self._on_status("action", transcript, status)
            return exit_reason
        finally:
            if audio_manager is not None and audio_manager.mode == audio_mode_enum.CAPTURING:
                audio_manager.set_mode(audio_mode_enum.PAUSED)
            with self._lock:
                self._active = False
            if self._on_indicator is not None:
                self._on_indicator(False)
