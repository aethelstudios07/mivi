"""Entry point for Mivi — lightweight Windows 11 desktop voice assistant."""

from __future__ import annotations

import ctypes
import atexit
import os
import re
import signal
import sys
import threading
import time
from types import SimpleNamespace
from typing import Callable


def _enable_dpi_awareness() -> None:
    """Enable Per-Monitor V2 DPI awareness BEFORE importing PyQt6, pyautogui, or mss."""
    if os.name != "nt":
        return
    try:
        from ctypes import wintypes

        set_ctx = ctypes.windll.user32.SetProcessDpiAwarenessContext
        set_ctx.argtypes = [ctypes.c_void_p]
        set_ctx.restype = wintypes.BOOL
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 == -4
        set_ctx(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        set_aware = ctypes.windll.shcore.SetProcessDpiAwareness
        set_aware.argtypes = [ctypes.c_int]
        set_aware.restype = ctypes.c_long  # HRESULT
        # PROCESS_PER_MONITOR_DPI_AWARE == 2
        set_aware(2)
    except Exception:
        pass


def _configure_hotkey_win32_types() -> None:
    """Explicitly declare 64-bit-safe argtypes/restype for Win32 hotkey APIs."""
    if os.name != "nt":
        return
    try:
        from ctypes import wintypes

        reg = ctypes.windll.user32.RegisterHotKey
        reg.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        reg.restype = wintypes.BOOL
        unreg = ctypes.windll.user32.UnregisterHotKey
        unreg.argtypes = [wintypes.HWND, ctypes.c_int]
        unreg.restype = wintypes.BOOL
        gle = ctypes.windll.kernel32.GetLastError
        gle.argtypes = []
        gle.restype = wintypes.DWORD
    except Exception:
        pass


_enable_dpi_awareness()
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

from mivi.core.logger_setup import get_logger, install_crash_hooks, setup_logging

log = setup_logging()
install_crash_hooks(log)

import keyboard
from PyQt6.QtCore import QAbstractNativeEventFilter, QTimer
from PyQt6.QtWidgets import QApplication

_CHROME_BRIDGE_PROCESSES: frozenset[str] = frozenset({
    "chrome.exe",
    "chrome_proxy.exe",
    "msedge.exe",
})


class Win32HotkeyEventFilter(QAbstractNativeEventFilter):
    """GUI-thread Win32 WM_HOTKEY event filter immune to widget HWND changes."""

    def __init__(self, on_hotkey: Callable[[int], None]) -> None:
        super().__init__()
        self._on_hotkey = on_hotkey

    def nativeEventFilter(self, eventType, message):  # noqa: N802
        if sys.platform == "win32" and eventType in (b"windows_dispatcher_MSG", b"windows_generic_MSG"):
            try:
                if message is not None:
                    addr = int(message)
                    if addr:
                        from ctypes import wintypes

                        msg = wintypes.MSG.from_address(addr)
                        if msg.message == 0x0312:  # WM_HOTKEY
                            hk_id = int(msg.wParam)
                            log.info("[HOTKEY] WM_HOTKEY received id=%d", hk_id)
                            self._on_hotkey(hk_id)
                            return True, 0
            except Exception as exc:
                log.debug("[HOTKEY] nativeEventFilter error: %s", exc)
        return False, 0

from mivi.audio.audio_io import (
    AudioManager,
    AudioMode,
    AudioRecorder,
    BargeInListener,
    TTSPlayer,
    WakeWordListener,
    calibrate_ambient_noise,
    shutdown_edge_tts_loop,
    transcribe_audio,
)
from mivi.tools.battery_watcher import BatteryWatcher
import mivi.core.config as _cfg
import mivi.core.macros as _macros
import mivi.core.safety as _safety
from mivi.core.config import (
    ACTIVE_SESSION_SECONDS,
    AMBIENT_CALIBRATE_BUTTON_SECONDS,
    AMBIENT_CALIBRATE_STARTUP_SECONDS,
    BARGE_IN_ENABLED,
    KILL_HOTKEY,
    NOTES_DIR,
    PTT_HOTKEY,
    WAKEWORD_ENABLED,
)
from mivi.audio.dictation import DictationSession
from mivi.core.fast_router import route_fast
from mivi.core.llm_router import (
    assist_text,
    print_provider_status,
    rebuild_providers,
    rewrite_text,
    route_command,
    set_failover_callback,
)
from mivi.tools.reminders import store as reminders
from mivi.ui.number_overlay import (
    DEFAULT_OVERLAY_LIMIT,
    DEFAULT_WALK_TIMEOUT_SECONDS,
    NumberOverlayController,
)
from mivi.core.safety import SESSION_TAINT_TOOLS
from mivi.core.session_memory import SessionMemory
from mivi.core.state_manager import (
    PendingActionStore,
    build_action_summary,
    classify_confirmation_reply,
)
from mivi.core.tool_registry import TOOL_TO_DOMAIN
from mivi.tools.tools import (
    SENSITIVE_WRITE_TOOLS,
    UNTRUSTED_TOOLS,
    ClipboardMonitor,
    _unlock_and_focus_hwnd,
    cancel_all_timers,
    execute_action,
    get_active_window_context,
    take_screenshot,
)
from mivi.ui.ui_pill import MiviPill

_ACTIVE_WINDOW_TOOLS: frozenset[str] = frozenset({
    "type_text",
    "press_key",
    "paste_screenshot",
    "paste_from_history",
    "transform_selected_text",
    "find_on_page",
    "zoom",
})

_MUTEX_NAME = r"Local\MiviAssistantSingleInstanceMutex"


_IMPERATIVE_ACTION_RE = re.compile(
    r"^(?:please\s+|can you\s+|could you\s+|go ahead and\s+|look at (?:my |the )?screen and\s+)?"
    r"(?:open|close|play|click|switch|type|focus|move|delete|minimize|maximize|snap|scroll|"
    r"fill|send|draft|run|arrange|zoom|find|undo)\b",
    re.IGNORECASE,
)


def is_imperative_command(text: str) -> bool:
    """Return True if the utterance clearly requests a concrete desktop/browser/UI action."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    return bool(cleaned and _IMPERATIVE_ACTION_RE.search(cleaned))


def _expand_domains_for_retry(transcript: str) -> list[str]:
    low = (transcript or "").lower()
    extras: list[str] = []
    if any(w in low for w in ("screen", "look", "click", "button", "icon", "form", "video")):
        extras.append("vision")
    if any(w in low for w in ("video", "youtube", "tab", "chrome", "profile", "play", "browser", "website")):
        extras.append("browser")
    if not extras:
        extras.append("apps_windows")
    return extras


_DESTRUCTIVE_QUESTION_TOOLS: frozenset[str] = frozenset({
    "close_app", "force_kill_app", "trash_file",
})
_INTERROGATIVE_HINT_RE = re.compile(r"\b(?:are open|is open|what|which)\b", re.IGNORECASE)
_DESTRUCTIVE_VERB_RE = re.compile(
    r"\b(?:close|quit|exit|kill|delete|trash|remove|uninstall)\b", re.IGNORECASE
)


def is_interrogative_without_destructive_verb(text: str) -> bool:
    """Block destructive tools when a question/status phrase has no close/delete verb."""
    cleaned = (text or "").strip()
    return bool(
        cleaned
        and _INTERROGATIVE_HINT_RE.search(cleaned)
        and not _DESTRUCTIVE_VERB_RE.search(cleaned)
    )


def should_speak_reply(
    *,
    from_text: bool,
    untrusted: bool,
    has_failure: bool = False,
    is_confirmation: bool = False,
) -> bool:
    """Gate TTS on silent-text mode only; keep voice read-only queries audible.

    ``untrusted`` still enforces code-level write/send/delete confirmation guardrails.
    """
    del untrusted, has_failure, is_confirmation
    if from_text and bool(_cfg.SILENT_TEXT_REPLIES):
        return False
    return True


def acquire_single_instance_mutex(name: str = _MUTEX_NAME):
    """Acquire a Windows named mutex; return handle or None if another instance is running."""
    if os.name != "nt":
        return True
    try:
        import win32api
        import win32event
        import winerror

        handle = win32event.CreateMutex(None, False, name)
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            win32api.CloseHandle(handle)
            return None
        return handle
    except Exception as exc:
        log.warning("[ERROR] Single-instance mutex check skipped: %s", exc)
        return True


def release_single_instance_mutex(handle) -> None:
    if handle in (None, True) or os.name != "nt":
        return
    try:
        import win32api

        win32api.CloseHandle(handle)
    except Exception:
        pass


_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_MOD_SHIFT = 0x0004
_MOD_WIN = 0x0008
_MOD_NOREPEAT = 0x4000

_VK_SPECIAL: dict[str, int] = {
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
}


def parse_win32_hotkey(spec: str) -> tuple[int, int] | None:
    """Parse a hotkey string (e.g. 'f8', 'shift+f8', 'ctrl+shift+m') to (MOD_*, VK_*)."""
    raw = str(spec or "").strip().lower()
    if not raw:
        return None
    parts = [p.strip() for p in raw.split("+") if p.strip()]
    if not parts:
        return None
    mods = 0
    key_tok = ""
    for part in parts:
        if part in {"ctrl", "control"}:
            mods |= _MOD_CONTROL
        elif part == "shift":
            mods |= _MOD_SHIFT
        elif part == "alt":
            mods |= _MOD_ALT
        elif part in {"win", "windows", "super", "meta"}:
            mods |= _MOD_WIN
        elif not key_tok:
            key_tok = part
        else:
            return None
    if not key_tok:
        return None
    if key_tok in _VK_SPECIAL:
        return mods, _VK_SPECIAL[key_tok]
    if re.fullmatch(r"f([1-9]|1[0-9]|2[0-4])", key_tok):
        return mods, 0x6F + int(key_tok[1:])
    if len(key_tok) == 1 and "a" <= key_tok <= "z":
        return mods, ord(key_tok.upper())
    if len(key_tok) == 1 and "0" <= key_tok <= "9":
        return mods, ord(key_tok)
    return None


class MiviController:
    """Connects global hotkeys, audio I/O, LLM router, tools, and the notch pill UI."""

    def __init__(self, app: QApplication) -> None:
        self._app = app
        self._lock = threading.Lock()
        self._audio_lock = threading.Lock()
        self._recording_ready = threading.Event()
        self._session_id = 0
        self._active_cancel = threading.Event()
        self._prewarm_cancel = threading.Event()
        self._f8_held = False
        self._f8_lock = threading.Lock()
        self._last_f8_press_at = 0.0
        self._last_wake_start_at = 0.0
        self._wake_cooldown_seconds = 1.5
        self._sleep_after_this_turn = False
        self._committed_session_id: int | None = None
        self._active_mode = False
        self._active_deadline = 0.0
        self._is_speaking = False
        self._live_active = False
        self._action_loop_active = False
        self._voice_stop_checking = False
        self._voice_stop_cancel = threading.Event()
        self._shutting_down = False
        self._busy = False
        self._journal_pending = None
        self._wake_enabled = WAKEWORD_ENABLED
        self._provider = "Auto Failover"

        self._recorder = AudioRecorder()
        self._barge_in = BargeInListener()
        self._audio_manager: AudioManager | None = None
        self._live = None
        self._dictation: DictationSession | None = None
        self._memory = SessionMemory()
        self._pending = PendingActionStore()
        self._clipboard = ClipboardMonitor()
        self._battery = BatteryWatcher(
            self._battery_fired,
            on_emotion=lambda emotion, ms: self._pill.emotion_requested.emit(emotion, ms),
        )
        self._tts = TTSPlayer()
        self._pill = MiviPill(level_provider=self._current_level)
        self._number_overlay = NumberOverlayController(
            dom_hide_callback=self._hide_chrome_dom_numbers
        )
        set_failover_callback(lambda _from, _to: self._pill.emotion_requested.emit("flicker", 650))
        self._wake = WakeWordListener(self._on_wake_detect, self._on_wake_complete, self._on_wake_error)

        self._pill.cancel_requested.connect(self.stop_all)
        self._pill.quit_requested.connect(self.shutdown)
        self._pill.wake_word_toggled.connect(self._toggle_wake)
        self._pill.listen_requested.connect(self._on_drawer_listen)
        self._pill.journal_listen_requested.connect(self._start_journal_listen)
        self._pill.voice_engine_changed.connect(self._set_voice_engine)
        self._pill.voice_provider_changed.connect(self._set_voice_provider)
        self._pill.mute_toggled.connect(self._tts.set_muted)
        self._pill.provider_changed.connect(self._set_provider)
        self._pill.screenshot_requested.connect(self._quick_screenshot)
        self._pill.live_mode_toggled.connect(self._toggle_live_mode)
        self._pill.calibrate_mic_requested.connect(self._calibrate_mic)
        self._pill.confirm_clicked.connect(self._handle_confirm_button)
        self._pill.cancel_clicked.connect(self._handle_cancel_button)
        self._pill.text_command_submitted.connect(self._on_text_command)
        self._pill.reload_config_requested.connect(self.reload_config_and_macros)
        self._pill.stop_recording_requested.connect(self._stop_active_recording)
        self._pill.stop_scroll_requested.connect(self._stop_auto_scroll)
        self._pill.hotkey_triggered.connect(self._on_win32_hotkey)
        self._pill.record_toggled.connect(self._toggle_screen_recording)
        self._registered_hotkeys: dict[int, Callable[[], None]] = {}
        self._hotkey_filter: Win32HotkeyEventFilter | None = None
        self._hotkey_hwnd = 0
        self._used_keyboard_fallback = False
        self._pill.set_wake_word_enabled(self._wake_enabled)
        self._pill.set_voice_provider(self._tts.provider)
        self._pill.set_live_mode_enabled(False)
        self._app.aboutToQuit.connect(self._cleanup_hooks)

    def _current_level(self) -> float:
        if self._audio_manager is not None:
            return self._audio_manager.level
        if self._live_active and self._live is not None:
            return self._live.level
        return self._recorder.level

    def start(self) -> None:
        _cfg.NOTES_DIR.mkdir(parents=True, exist_ok=True)
        _macros.load_macros()
        print_provider_status()
        self._pill.show()
        self._register_hotkeys()
        self._clipboard.start()
        self._battery.start()
        if _cfg.is_plugin_enabled("personal"):
            reminders.start(self._reminder_fired)
        if _cfg.is_plugin_enabled("browser"):
            try:
                import mivi.tools.chrome_bridge as chrome_bridge
                chrome_bridge.start_bridge(_cfg.BROWSER_BRIDGE_PORT)
            except Exception as exc:
                log.warning("[ERROR] Chrome bridge startup skipped: %s", exc)

        # Single persistent microphone stream owned by AudioManager.
        self._audio_manager = AudioManager()
        import mivi.tools.capture_tools as capture_tools
        capture_tools.set_audio_manager(self._audio_manager)
        capture_tools.set_recording_indicator_callback(self._pill.recording_indicator_requested.emit)
        atexit.register(capture_tools.shutdown_all_recordings)
        import mivi.tools.auto_scroll as auto_scroll_mod
        auto_scroll_mod.set_state_callback(self._pill.auto_scroll_indicator_requested.emit)
        atexit.register(auto_scroll_mod.stop)
        self._audio_manager.configure_wake(
            None,
            None,
            self._on_wake_error,
            on_wake_trigger=self._on_wake_word,
        )
        self._audio_manager.start()

        def startup_audio():
            try:
                import mivi.tools.native_apps as native_apps
                native_apps.refresh_apps()
            except Exception as exc:
                log.warning("[ERROR] StartApps warmup failed: %s", exc)
            if self._audio_manager is not None:
                self._audio_manager.calibrate(AMBIENT_CALIBRATE_STARTUP_SECONDS)
            else:
                calibrate_ambient_noise(AMBIENT_CALIBRATE_STARTUP_SECONDS)
            with self._lock:
                should_wake = self._wake_enabled and not self._shutting_down and not self._live_active
            if should_wake and self._audio_manager is not None:
                self._audio_manager.ensure_wake_worker()
                self._audio_manager.set_mode(AudioMode.IDLE_WAKE)

        threading.Thread(target=startup_audio, name="MiviStartupAudio", daemon=True).start()
        if _cfg.TTS_CACHE_ENABLED:
            threading.Thread(
                target=lambda: self._tts.prewarm_cache(cancel_event=self._prewarm_cancel),
                name="MiviTTSPrewarm",
                daemon=True,
            ).start()

        log.info("=" * 48)
        log.info("[AUDIO] Mivi is running (low-RAM Windows 11 assistant)")
        log.info("[FAST] Tap %s -> Start listening / commit captured command", PTT_HOTKEY.upper())
        log.info("[AUDIO] Wake word -> %s", "Enabled" if self._wake_enabled else "Disabled")
        log.info("[FAST] Press %s -> Cancel capture & sleep", _cfg.CANCEL_SLEEP_HOTKEY.upper())
        log.info("[FAST] Press %s -> Stop / cancel immediately", KILL_HOTKEY.upper())
        log.info("[TOOL] Notes folder -> %s", NOTES_DIR)
        log.info("Right-click pill or tray icon to Quit.")
        log.info("=" * 48)

    def _on_win32_hotkey(self, hk_id: int) -> None:
        handler = self._registered_hotkeys.get(int(hk_id))
        if handler is not None:
            handler()

    def _register_hotkeys(self) -> None:
        specs: list[tuple[int, str, Callable[[], None], bool]] = [
            (1, PTT_HOTKEY, lambda: self._on_ptt_down(None), True),
        ]
        if _cfg.CANCEL_SLEEP_HOTKEY:
            specs.append((2, _cfg.CANCEL_SLEEP_HOTKEY, self._on_cancel_sleep_hotkey, False))
        specs.append((3, KILL_HOTKEY, self._on_kill_hotkey, False))

        _configure_hotkey_win32_types()
        self._hotkey_hwnd = 0
        self._registered_hotkeys.clear()
        self._used_keyboard_fallback = False

        if os.name == "nt":
            app = QApplication.instance()
            if app is not None and self._hotkey_filter is None:
                self._hotkey_filter = Win32HotkeyEventFilter(self._pill.hotkey_triggered.emit)
                app.installNativeEventFilter(self._hotkey_filter)

        for hk_id, raw_spec, handler, _is_ptt in specs:
            parsed = parse_win32_hotkey(raw_spec)
            registered_native = False
            if os.name == "nt" and parsed is not None:
                mods, vk = parsed
                try:
                    ok = bool(ctypes.windll.user32.RegisterHotKey(None, hk_id, mods | _MOD_NOREPEAT, vk))
                    if ok:
                        self._registered_hotkeys[hk_id] = handler
                        registered_native = True
                        log.info("[HOTKEY] Registered thread-level hotkey '%s' (id=%d).", raw_spec, hk_id)
                    else:
                        err_code: object = "unknown"
                        try:
                            err_code = int(ctypes.windll.kernel32.GetLastError())
                        except Exception:
                            pass
                        log.warning(
                            "[HOTKEY] RegisterHotKey failed for '%s' (err=%s); falling back to keyboard",
                            raw_spec,
                            err_code,
                        )
                except Exception as exc:
                    log.warning(
                        "[HOTKEY] RegisterHotKey failed for '%s' (err=%s); falling back to keyboard",
                        raw_spec,
                        exc,
                    )

            if not registered_native:
                self._used_keyboard_fallback = True
                try:
                    keyboard.add_hotkey(raw_spec, handler, suppress=False)
                    log.info("[HOTKEY] Registered fallback keyboard hook for '%s'.", raw_spec)
                except Exception as exc:
                    log.error("[ERROR] Failed to register global hotkey '%s': %s", raw_spec, exc)
                    self._pill.state_changed.emit("error", "", f"Hotkey error: {exc}")
                    self._pill.collapse_requested.emit(4000)

    def _cleanup_hooks(self) -> None:
        with self._lock:
            self._shutting_down = True
            self._active_mode = False
            self._active_deadline = 0.0
            self._is_speaking = False
            self._active_cancel.set()
            self._prewarm_cancel.set()
        self._barge_in.stop()
        if self._live is not None:
            self._live.stop()
        if self._dictation is not None:
            self._dictation.stop()
        if self._audio_manager is not None:
            self._audio_manager.stop()
        self._wake.stop()
        self._clipboard.stop()
        self._battery.stop()
        reminders.stop()
        try:
            import mivi.tools.auto_scroll as auto_scroll_mod
            auto_scroll_mod.stop("shutdown")
        except Exception:
            pass
        try:
            import mivi.tools.capture_tools as capture_tools
            capture_tools.shutdown_all_recordings()
        except Exception:
            pass
        try:
            import mivi.tools.chrome_bridge as chrome_bridge
            chrome_bridge.stop_bridge()
        except Exception:
            pass
        cancel_all_timers()
        set_failover_callback(None)
        if os.name == "nt" and self._registered_hotkeys:
            _configure_hotkey_win32_types()
            for hk_id in list(self._registered_hotkeys):
                try:
                    ctypes.windll.user32.UnregisterHotKey(None, hk_id)
                except Exception:
                    pass
            self._registered_hotkeys.clear()
        if self._hotkey_filter is not None:
            try:
                app = QApplication.instance()
                if app is not None:
                    app.removeNativeEventFilter(self._hotkey_filter)
            except Exception:
                pass
            self._hotkey_filter = None
        if self._used_keyboard_fallback:
            try:
                keyboard.unhook_all()
            except Exception:
                pass
            self._used_keyboard_fallback = False
        self._recorder.cancel()
        self._tts.stop()
        shutdown_edge_tts_loop()
        self._number_overlay.request_hide()
        self._pill.hide_tray()

    def _is_stale(self, session_id: int, cancel_event: threading.Event) -> bool:
        with self._lock:
            return (
                self._shutting_down
                or cancel_event.is_set()
                or session_id != self._session_id
            )

    def _confirm_action(self, message, cancel_event=None) -> bool:
        self._pill.emotion_requested.emit("scared", 2000)
        request = SimpleNamespace(message=message, cancel_event=cancel_event,
                                  done=threading.Event(), approved=False)
        self._pill.confirmation_requested.emit(request)
        deadline = time.monotonic() + 60
        while not request.done.wait(0.1):
            if self._shutting_down or (cancel_event and cancel_event.is_set()) or time.monotonic() >= deadline:
                request.done.set()
                return False
        return request.approved and not (cancel_event and cancel_event.is_set())

    def _rewrite_text(self, text, instruction, cancel_event=None):
        with self._lock:
            provider = self._provider
        return rewrite_text(text, instruction, cancel_event, provider)

    def _assist_text(self, text, mode, cancel_event=None):
        with self._lock:
            provider = self._provider
        return assist_text(text, mode, cancel_event, provider)

    def _timer_fired(self, label):
        # Wait for any current interaction to finish before speaking the alert.
        while True:
            with self._lock:
                if self._shutting_down:
                    return
                if not self._busy:
                    self._busy = True
                    self._session_id += 1
                    session_id = self._session_id
                    cancel_event = self._active_cancel = threading.Event()
                    self._wake.pause()
                    break
            time.sleep(0.2)
        try:
            alert = f"Timer finished: {label}."
            self._pill.emotion_requested.emit("rewarding", 2200)
            self._pill.state_changed.emit("speaking", "", alert)
            self._tts.speak(alert, cancel_event=cancel_event)
            self._pill.collapse_requested.emit(3000)
        finally:
            self._finish_session(session_id)

    def _reminder_fired(self, text):
        return self._announce_alert(f"Reminder: {text}")

    def _battery_fired(self, percent):
        return self._announce_alert(f"Battery low, {percent} percent. Please plug in.", flash=True)

    def _announce_alert(self, alert, flash=False):
        while True:
            with self._lock:
                if self._shutting_down:
                    return False
                if not self._busy:
                    self._busy = True
                    self._session_id += 1
                    session_id = self._session_id
                    cancel_event = self._active_cancel = threading.Event()
                    self._wake.pause()
                    break
            time.sleep(0.2)
        try:
            if flash:
                self._pill.state_changed.emit("error", "", "Battery low")
                self._pill.flash_requested.emit()
                time.sleep(0.8)
            self._pill.state_changed.emit("speaking", "", alert)
            self._tts.speak(alert, cancel_event=cancel_event)
            self._pill.collapse_requested.emit(3000)
            return True
        finally:
            self._finish_session(session_id)

    def _calibrate_mic(self) -> None:
        def run() -> None:
            with self._lock:
                if self._shutting_down or self._live_active or self._busy:
                    return
                self._busy = True
            try:
                self._pill.state_changed.emit("listening", "", "Calibrating mic (1s)...")
                if self._audio_manager is not None:
                    floor = self._audio_manager.calibrate(AMBIENT_CALIBRATE_BUTTON_SECONDS)
                else:
                    self._wake.pause(wait=True)
                    floor = calibrate_ambient_noise(AMBIENT_CALIBRATE_BUTTON_SECONDS)
                self._pill.state_changed.emit("action", "", f"Mic calibrated (floor {floor:.3f})")
                self._pill.collapse_requested.emit(2400)
            finally:
                with self._lock:
                    self._busy = False
                    if self._wake_enabled and not self._live_active and not self._shutting_down:
                        if self._audio_manager is not None:
                            self._audio_manager.set_mode(AudioMode.IDLE_WAKE)
                        else:
                            self._wake.resume()

        threading.Thread(target=run, name="MiviCalibrateMic", daemon=True).start()

    def _toggle_live_mode(self, enabled: bool) -> None:
        def run() -> None:
            if enabled:
                self._start_live_mode()
            else:
                self._stop_live_mode()

        threading.Thread(target=run, name="MiviLiveToggle", daemon=True).start()

    def _start_live_mode(self) -> None:
        from mivi.audio.live_mode import LiveModeSession

        with self._lock:
            if self._shutting_down or self._live_active:
                return
            self._live_active = True
            self._active_mode = False
            self._active_deadline = 0.0
            self._is_speaking = False
            self._busy = True
            self._active_cancel.set()
            self._session_id += 1
            self._active_cancel = threading.Event()
        self._barge_in.stop()
        self._recorder.cancel()
        self._tts.stop()
        try:
            self._wake.pause(wait=True)
        except Exception:
            pass
        session = LiveModeSession(
            on_state=lambda st, usr, msg: self._pill.state_changed.emit(st, usr, msg),
            on_error=self._on_live_error,
            audio_manager=self._audio_manager,
        )
        self._live = session
        if not session.start():
            return
        self._pill.live_status_changed.emit(True)

    def _stop_live_mode(self, status: str = "Live Mode off") -> None:
        session = None
        with self._lock:
            if not self._live_active and self._live is None:
                return
            self._live_active = False
            self._busy = False
            session = self._live
            self._live = None
        if session is not None:
            session.stop()
        self._pill.live_status_changed.emit(False)
        if status:
            self._pill.state_changed.emit("action", "", status)
            self._pill.collapse_requested.emit(1600)
        with self._lock:
            resume_wake = self._wake_enabled and not self._shutting_down
        if resume_wake:
            if self._audio_manager is not None:
                self._audio_manager.set_mode(AudioMode.IDLE_WAKE)
            else:
                self._wake.resume()

    def _on_live_error(self, message: str) -> None:
        session = None
        with self._lock:
            self._live_active = False
            self._busy = False
            session = self._live
            self._live = None
        if session is not None:
            session.stop()
        self._pill.live_status_changed.emit(False)
        self._pill.emotion_requested.emit("flicker", 900)
        self._pill.state_changed.emit("error", "", message)
        self._pill.collapse_requested.emit(4500)
        with self._lock:
            resume_wake = self._wake_enabled and not self._shutting_down
        if resume_wake:
            if self._audio_manager is not None:
                self._audio_manager.set_mode(AudioMode.IDLE_WAKE)
            else:
                self._wake.resume()

    def _toggle_wake(self, enabled: bool) -> None:
        with self._lock:
            if self._shutting_down:
                return
            self._wake_enabled = enabled
            if enabled:
                if self._audio_manager is not None:
                    self._audio_manager.ensure_wake_worker()
                    if not self._busy and not self._live_active:
                        self._audio_manager.set_mode(AudioMode.IDLE_WAKE)
                else:
                    self._wake.start()
                    if not self._busy:
                        self._wake.resume()
            else:
                if self._audio_manager is not None and self._audio_manager.mode == AudioMode.IDLE_WAKE:
                    self._audio_manager.set_mode(AudioMode.PAUSED)
                else:
                    self._wake.pause()
        log.info("[AUDIO] Wake word %s", "enabled" if enabled else "disabled")

    def _set_voice_engine(self, elevenlabs: bool) -> None:
        self._tts.use_elevenlabs = elevenlabs

    def _set_voice_provider(self, provider: str) -> None:
        self._tts.set_provider(provider)

    def _set_provider(self, provider: str) -> None:
        with self._lock:
            self._provider = provider

    def _on_drawer_listen(self) -> None:
        am = self._audio_manager
        with self._lock:
            listening_or_busy = self._is_speaking or self._active_mode or (am is not None and am.is_capturing)
        if listening_or_busy:
            threading.Thread(target=self.toggle_active_mode, daemon=True).start()
        else:
            self._start_active_listen(reset_timer=True)

    def _toggle_screen_recording(self) -> None:
        def run() -> None:
            import mivi.tools.capture_tools as capture_tools

            if capture_tools._screen_recorder.is_recording() or capture_tools._voice_memo.is_recording():
                res = capture_tools.stop_active_recording()
            else:
                res = capture_tools.screen_recorder(action="start", mode="full", with_audio=False)
            ok = bool(res.get("ok"))
            msg = str(res.get("status") or res.get("reason") or "Recording updated.")
            self._pill.state_changed.emit("action" if ok else "error", "", msg)
            self._pill.collapse_requested.emit(2600)

        threading.Thread(target=run, name="MiviToggleRec", daemon=True).start()

    def _stop_auto_scroll(self) -> None:
        def run() -> None:
            import mivi.tools.auto_scroll as auto_scroll_mod
            res = auto_scroll_mod.stop("pill_button")
            msg = str(res[1]) if isinstance(res, tuple) and len(res) >= 2 else "Scrolling stopped."
            self._pill.state_changed.emit("action", "", msg)
            self._pill.collapse_requested.emit(1800)

        threading.Thread(target=run, name="MiviStopScroll", daemon=True).start()

    def _stop_active_recording(self) -> None:
        def run() -> None:
            import mivi.tools.capture_tools as capture_tools
            res = capture_tools.stop_active_recording()
            ok = bool(res.get("ok"))
            msg = str(res.get("status") or res.get("reason") or "Stopped recording.")
            self._pill.state_changed.emit("action" if ok else "error", "", msg)
            self._pill.collapse_requested.emit(2600)

        threading.Thread(target=run, name="MiviStopRec", daemon=True).start()

    def _quick_screenshot(self) -> None:
        def capture() -> None:
            ok, status = take_screenshot()
            log.info("[TOOL] screenshot -> %s", status)
            with self._lock:
                if self._busy or self._shutting_down:
                    return
            self._pill.state_changed.emit("action" if ok else "error", "", status)
            self._pill.collapse_requested.emit(3000)
        threading.Thread(target=capture, daemon=True).start()

    def _speak_with_barge_in(
        self, text: str, session_id: int, cancel_event: threading.Event, allow_barge_in: bool = True
    ) -> None:
        with self._lock:
            if self._shutting_down or cancel_event.is_set() or session_id != self._session_id:
                return
            self._is_speaking = True
        barge_started = False
        prev_mode_before_tts = None
        if self._audio_manager is not None and hasattr(self._audio_manager, "set_tts_active"):
            self._audio_manager.set_tts_active(True)
        try:
            if allow_barge_in and BARGE_IN_ENABLED and not getattr(self._tts, "muted", False):
                if self._audio_manager is not None:
                    prev_mode_before_tts = self._audio_manager.mode
                    self._audio_manager.set_mode(
                        AudioMode.BARGE_IN,
                        barge_cb=lambda: self._trigger_barge_in(session_id, cancel_event),
                    )
                else:
                    self._wake.pause(wait=True)
                    self._barge_in.start(
                        cancel_event,
                        lambda: self._trigger_barge_in(session_id, cancel_event),
                    )
                barge_started = True
            elif self._audio_manager is not None and self._audio_manager.mode == AudioMode.IDLE_WAKE:
                # Never leave wake-word detection active while Mivi's own speakers play TTS.
                prev_mode_before_tts = self._audio_manager.mode
                self._audio_manager.set_mode(AudioMode.PAUSED)
            on_start = (
                self._audio_manager.notify_tts_started
                if (barge_started and self._audio_manager is not None and hasattr(self._audio_manager, "notify_tts_started"))
                else None
            )
            if on_start is not None:
                self._tts.speak(text, cancel_event=cancel_event, on_playback_start=on_start)
            else:
                self._tts.speak(text, cancel_event=cancel_event)
        finally:
            if barge_started:
                if self._audio_manager is not None and self._audio_manager.mode == AudioMode.BARGE_IN:
                    self._audio_manager.set_mode(AudioMode.PAUSED)
                else:
                    self._barge_in.stop()
            if self._audio_manager is not None and hasattr(self._audio_manager, "set_tts_active"):
                self._audio_manager.set_tts_active(False)
            with self._lock:
                if session_id == self._session_id:
                    self._is_speaking = False
                restore_voice_stop_wake = (
                    prev_mode_before_tts == AudioMode.IDLE_WAKE
                    and self._action_loop_active
                    and _cfg.is_feature_enabled("voice_stop")
                    and self._wake_enabled
                    and not self._live_active
                    and not self._shutting_down
                )
            if restore_voice_stop_wake and self._audio_manager is not None:
                self._audio_manager.set_mode(AudioMode.IDLE_WAKE)

    def _trigger_barge_in(self, expected_session_id: int, old_cancel: threading.Event) -> None:
        with self._lock:
            if self._shutting_down or expected_session_id != self._session_id or old_cancel.is_set():
                return
            old_cancel.set()
            self._is_speaking = False
            self._active_mode = True
            self._active_deadline = time.monotonic() + ACTIVE_SESSION_SECONDS
            self._session_id += 1
            session_id = self._session_id
            cancel_event = self._active_cancel = threading.Event()
            ready = self._recording_ready = threading.Event()
            self._busy = True
        self._tts.stop()
        log.info("[AUDIO] Barge-in interrupted speech; listening for new command.")
        threading.Thread(
            target=self._begin_listening,
            args=(session_id, cancel_event, ready, None, True, True),
            daemon=True,
        ).start()

    def _on_wake_word(self, phrase: str = "", score: float = 0.0) -> None:
        del phrase, score
        with self._lock:
            voice_stop_eligible = (
                _cfg.is_feature_enabled("voice_stop")
                and self._action_loop_active
                and not self._is_speaking
                and not self._voice_stop_checking
                and not self._shutting_down
                and not self._live_active
            )
        if voice_stop_eligible:
            threading.Thread(
                target=self._run_voice_stop_check,
                name="MiviVoiceStopCheck",
                daemon=True,
            ).start()
            return
        # Always dispatch outside any audio callback or wake worker thread.
        threading.Thread(
            target=self.start_active_listen,
            kwargs={"source": "wake_word", "reset_timer": True},
            name="MiviWakeStart",
            daemon=True,
        ).start()

    def _run_voice_stop_check(self) -> None:
        """Listen briefly on the shared AudioManager stream for bare 'stop'/'cancel' during loops."""
        am = self._audio_manager
        if am is None:
            return
        with self._lock:
            if (
                not _cfg.is_feature_enabled("voice_stop")
                or not self._action_loop_active
                or self._is_speaking
                or self._voice_stop_checking
                or self._shutting_down
                or self._live_active
            ):
                return
            self._voice_stop_checking = True
            check_cancel = self._voice_stop_cancel = threading.Event()
        try:
            am.clear_capture_events()
            am.reset_capture_diagnostics()
            am.set_mode(AudioMode.CAPTURING, active_wait=True, flush_preroll=True, settle_ms=250)
            if not am.wait_for_silence(check_cancel, start_timeout=3.0) or check_cancel.is_set():
                return
            wav = am.stop_capture()
            if not wav or check_cancel.is_set():
                return
            meta = am.last_capture_meta() if hasattr(am, "last_capture_meta") else {}
            transcript = (
                transcribe_audio(
                    wav,
                    max_rms=meta.get("max_rms"),
                    speech_started=meta.get("speech_started"),
                    vad_chunks=meta.get("vad_chunks"),
                )
                if isinstance(meta, dict) and "max_rms" in meta
                else transcribe_audio(wav)
            )
            norm = re.sub(r"\s+", " ", (transcript or "").strip().lower()).rstrip(".!?,;:")
            norm = re.sub(r"^please\s+", "", norm)
            if norm in {"stop", "cancel"}:
                log.info("[WAKE] Voice Stop confirmed (%r) -> calling stop_all().", norm)
                self.stop_all()
        except Exception as exc:
            log.debug("[WAKE] Voice Stop check error: %s", exc)
        finally:
            with self._lock:
                self._voice_stop_checking = False
                restore = (
                    self._action_loop_active
                    and not self._is_speaking
                    and self._wake_enabled
                    and not self._live_active
                    and not self._shutting_down
                )
            if restore and am.mode != AudioMode.IDLE_WAKE:
                am.set_mode(AudioMode.IDLE_WAKE)
            elif not restore and am.mode == AudioMode.CAPTURING:
                am.set_mode(AudioMode.PAUSED)

    def start_active_listen(self, source: str = "f8", reset_timer: bool = True) -> bool:
        """Unified thread-safe session entry point for both F8 and wake-word activation."""
        src = (source or "f8").strip().lower()
        is_wake = src == "wake_word"
        now = time.monotonic()
        with self._lock:
            if self._shutting_down or self._live_active:
                return False
            am = self._audio_manager
            am_capturing = bool(am is not None and am.is_capturing)
            if is_wake:
                if not self._wake_enabled:
                    log.info("[WAKE] Ignored wake trigger (wake disabled)")
                    return False
                if self._active_mode or self._busy or am_capturing:
                    log.info(
                        "[WAKE] Ignored duplicate wake trigger (active=%s busy=%s capturing=%s)",
                        self._active_mode,
                        self._busy,
                        am_capturing,
                    )
                    return False
                if (
                    self._last_wake_start_at > 0.0
                    and (now - self._last_wake_start_at) < self._wake_cooldown_seconds
                ):
                    log.info(
                        "[WAKE] Ignored wake trigger within cooldown (%.2fs < %.2fs)",
                        now - self._last_wake_start_at,
                        self._wake_cooldown_seconds,
                    )
                    return False
                self._last_wake_start_at = now
            elif reset_timer and (self._active_mode or am_capturing):
                log.info(
                    "[HOTKEY] Ignored duplicate start_active_listen(source=%s) (active=%s capturing=%s)",
                    src,
                    self._active_mode,
                    am_capturing,
                )
                return False

            preroll = None if is_wake else self._wake.take_preroll()
            self._wake.pause()
            self._active_cancel.set()
            self._sleep_after_this_turn = False
            self._active_mode = True
            if reset_timer:
                self._active_deadline = now + ACTIVE_SESSION_SECONDS
            self._session_id += 1
            session_id = self._session_id
            cancel_event = self._active_cancel = threading.Event()
            ready = self._recording_ready = threading.Event()
            self._busy = True

        is_continue = src == "session_continue"
        flush_preroll = is_wake or is_continue
        settle_ms = 250 if is_wake else (int(getattr(_cfg, "POST_TTS_SETTLE_MS", 300)) if is_continue else 0)
        if am is not None:
            if hasattr(am, "clear_capture_events"):
                am.clear_capture_events()
            if hasattr(am, "reset_capture_diagnostics"):
                am.reset_capture_diagnostics()

        if is_wake:
            log.info(
                "[WAKE] start_active_listen(source=wake_word) | flushed_preroll=%s settle_ms=%d active=True",
                flush_preroll,
                settle_ms,
            )
        else:
            log.info(
                "[HOTKEY] start_active_listen(source=%s) | flushed_preroll=%s settle_ms=%d active=True reset_timer=%s",
                src,
                flush_preroll,
                settle_ms,
                reset_timer,
            )

        threading.Thread(
            target=self._begin_listening,
            args=(session_id, cancel_event, ready, preroll, True, True),
            kwargs={
                "flush_preroll": flush_preroll,
                "settle_ms": settle_ms,
                "source": src,
            },
            daemon=True,
        ).start()
        return True

    def _start_active_listen(self, reset_timer: bool = True) -> bool:
        src = "f8" if reset_timer else "session_continue"
        return self.start_active_listen(source=src, reset_timer=reset_timer)

    def _start_tap_listen(self) -> None:
        with self._lock:
            if self._shutting_down:
                return
            preroll = self._wake.take_preroll()
            self._wake.pause()
            self._active_cancel.set()
            self._session_id += 1
            session_id = self._session_id
            cancel_event = self._active_cancel = threading.Event()
            ready = self._recording_ready = threading.Event()
            self._busy = True
        threading.Thread(target=self._begin_listening,
                         args=(session_id, cancel_event, ready, preroll, True, False), daemon=True).start()

    def toggle_active_mode(self) -> None:
        """Route F8 strictly on key-down with lock + debounce and full state logging."""
        # Immediately halt active continuous auto-scroll on F8 press.
        try:
            import mivi.tools.auto_scroll as auto_scroll_mod

            if auto_scroll_mod.is_active():
                auto_scroll_mod.stop("f8")
        except Exception:
            pass
        with self._f8_lock:
            now = time.monotonic()
            debounce_s = max(0.0, float(_cfg.F8_DEBOUNCE_MS) / 1000.0)
            with self._lock:
                if self._shutting_down or self._live_active:
                    log.info(
                        "[HOTKEY] F8 ignored (shutting_down=%s, live_active=%s).",
                        self._shutting_down,
                        self._live_active,
                    )
                    return
                elapsed_ms = (now - self._last_f8_press_at) * 1000.0 if self._last_f8_press_at > 0.0 else -1.0
                if debounce_s > 0.0 and self._last_f8_press_at > 0.0 and (now - self._last_f8_press_at) < debounce_s:
                    log.info(
                        "[HOTKEY] F8 ignored (debounce %.0fms < %dms).",
                        elapsed_ms,
                        _cfg.F8_DEBOUNCE_MS,
                    )
                    return
                self._last_f8_press_at = now
                speaking = self._is_speaking
                active = self._active_mode
                busy = self._busy
                session_id = self._session_id
                cancel_event = self._active_cancel
                ready = self._recording_ready

            am = self._audio_manager
            am_capturing = bool(am is not None and am.is_capturing)
            am_has_audio = bool(am.has_captured_audio()) if am_capturing else False
            rec_recording = bool(self._recorder.is_recording is True)
            rec_has_speech = bool(self._recorder.has_speech is True) if rec_recording else False
            has_audio = am_has_audio or rec_has_speech

            if speaking:
                state_name = "SPEAKING"
            elif am_capturing or rec_recording:
                state_name = "CAPTURING"
            elif active:
                state_name = "ACTIVE_WAIT"
            else:
                state_name = "IDLE"

            diag_str = ""
            if am is not None and hasattr(am, "capture_diagnostics"):
                try:
                    diag = am.capture_diagnostics()
                    if isinstance(diag, dict):
                        diag_str = f" diag={diag}"
                except Exception:
                    diag_str = ""

            # 1. Speaking -> interrupt TTS immediately (barge-in) and start capturing.
            if speaking:
                branch = "barge_in"
                log.info(
                    "[HOTKEY] F8 press | state=%s active=%s busy=%s has_captured_audio=%s -> branch=%s%s",
                    state_name, active, busy, has_audio, branch, diag_str,
                )
                with self._lock:
                    self._sleep_after_this_turn = False
                self._trigger_barge_in(session_id, cancel_event)
                return

            # 2. Capturing -> commit if audio captured; otherwise abort & sleep.
            if am_capturing:
                if am_has_audio:
                    sleep_after = _cfg.SECOND_PRESS_BEHAVIOR == "submit_and_sleep"
                    branch = "commit_and_sleep" if sleep_after else "commit_and_continue"
                    log.info(
                        "[HOTKEY] F8 press | state=%s active=%s busy=%s has_captured_audio=%s -> branch=%s%s",
                        state_name, active, busy, has_audio, branch, diag_str,
                    )
                    with self._lock:
                        self._committed_session_id = session_id
                        self._sleep_after_this_turn = sleep_after
                    self._commit_active_capture(session_id, cancel_event, ready, use_audio_manager=True)
                    return
                branch = "abort_and_sleep_no_audio"
                log.info(
                    "[HOTKEY] F8 press | state=%s active=%s busy=%s has_captured_audio=%s -> branch=%s%s",
                    state_name, active, busy, has_audio, branch, diag_str,
                )
                am.abort_capture()
                with self._lock:
                    self._sleep_after_this_turn = False
                self.end_active_session("sleepy", 2400)
                self._exit_active_mode("Going to sleep")
                return

            if rec_recording:
                if rec_has_speech:
                    sleep_after = _cfg.SECOND_PRESS_BEHAVIOR == "submit_and_sleep"
                    branch = "commit_and_sleep" if sleep_after else "commit_and_continue"
                    log.info(
                        "[HOTKEY] F8 press | state=%s active=%s busy=%s has_captured_audio=%s -> branch=%s",
                        state_name, active, busy, has_audio, branch,
                    )
                    with self._lock:
                        self._committed_session_id = session_id
                        self._sleep_after_this_turn = sleep_after
                    self._commit_active_capture(session_id, cancel_event, ready, use_audio_manager=False)
                    return
                branch = "abort_and_sleep_no_audio"
                log.info(
                    "[HOTKEY] F8 press | state=%s active=%s busy=%s has_captured_audio=%s -> branch=%s",
                    state_name, active, busy, has_audio, branch,
                )
                self._recorder.cancel()
                with self._lock:
                    self._sleep_after_this_turn = False
                self.end_active_session("sleepy", 2400)
                self._exit_active_mode("Going to sleep")
                return

            # 3. Active session waiting with no captured audio -> exit cleanly to sleep.
            if active:
                branch = "sleep_from_active_wait"
                log.info(
                    "[HOTKEY] F8 press | state=%s active=%s busy=%s has_captured_audio=%s -> branch=%s%s",
                    state_name, active, busy, has_audio, branch, diag_str,
                )
                with self._lock:
                    self._sleep_after_this_turn = False
                self.end_active_session("sleepy", 2400)
                self._exit_active_mode("Active mode off")
                return

            # 4. Idle -> reset stale capture diagnostics BEFORE logging start_active_listen.
            if am is not None and hasattr(am, "reset_capture_diagnostics"):
                am.reset_capture_diagnostics()
                try:
                    diag = am.capture_diagnostics()
                    diag_str = f" diag={diag}" if isinstance(diag, dict) else ""
                except Exception:
                    diag_str = ""
            branch = "start_active_listen"
            log.info(
                "[HOTKEY] F8 press | state=%s active=%s busy=%s has_captured_audio=%s -> branch=%s%s",
                state_name, active, busy, has_audio, branch, diag_str,
            )
            with self._lock:
                self._sleep_after_this_turn = False
            self._start_active_listen(reset_timer=True)

    def _commit_active_capture(
        self,
        session_id: int,
        cancel_event: threading.Event,
        ready: threading.Event,
        use_audio_manager: bool,
    ) -> None:
        log.info("[HOTKEY] F8 second press -> committing captured command.")
        self._pill.state_changed.emit("thinking", "", "Thinking...")
        try:
            ready.wait(timeout=1.0)
            with self._audio_lock:
                if self._is_stale(session_id, cancel_event):
                    return
                if use_audio_manager and self._audio_manager is not None:
                    wav_bytes = self._audio_manager.commit_capture()
                else:
                    wav_bytes = self._recorder.stop()
            self._process_audio(wav_bytes, session_id, cancel_event)
        finally:
            self._finish_session(session_id)

    def _requires_pending_confirmation(
        self,
        tool_name: str,
        tool_args: dict,
        turn_saw_untrusted: bool,
        active_window: dict | None = None,
        *,
        session_tainted: bool = False,
        from_fast_route: bool = False,
    ) -> tuple[bool, str]:
        return _safety.requires_pending_confirmation(
            tool_name,
            tool_args,
            turn_saw_untrusted,
            active_window=active_window,
            session_tainted=session_tainted,
            from_fast_route=from_fast_route,
        )

    def _arm_pending_action(
        self,
        tool_name: str,
        tool_args: dict,
        reason: str,
        transcript: str,
        session_id: int,
        cancel_event: threading.Event,
        from_text: bool = False,
    ) -> None:
        resolved = dict(tool_args or {})
        if tool_name == "wa_send_confirmed_message":
            if not str(resolved.get("contact_or_group") or "").strip() or not str(resolved.get("text") or "").strip():
                try:
                    import mivi.tools.whatsapp_tools as whatsapp_tools
                    draft = whatsapp_tools.get_last_draft()
                except Exception:
                    draft = None
                if draft:
                    resolved.setdefault("contact_or_group", draft.get("contact", ""))
                    if not resolved.get("contact_or_group"):
                        resolved["contact_or_group"] = draft.get("contact", "")
                    if not resolved.get("text"):
                        resolved["text"] = draft.get("text", "")
        summary = build_action_summary(tool_name, resolved)
        self._pending.set(tool_name, resolved, summary, reason=reason, expiry_seconds=15.0)
        prompt = f"Confirm: {summary}? Say yes or click confirm."
        self._pill.emotion_requested.emit("scared", 2000)
        self._pill.pending_confirm_requested.emit(f"Confirm: {summary}?", 15000)
        if should_speak_reply(from_text=from_text, untrusted=False, is_confirmation=True):
            self._speak_with_barge_in(prompt, session_id, cancel_event, allow_barge_in=True)
        self._memory.add_turn(transcript, prompt, tool_summary=f"Pending confirmation: {summary}", domain=TOOL_TO_DOMAIN.get(tool_name, ""))

    def _execute_pending_action(self, pending, resume_wake_after: bool = False) -> None:
        self._pill.pending_confirm_cleared.emit()
        with self._lock:
            self._session_id += 1
            session_id = self._session_id
            cancel_event = self._active_cancel = threading.Event()
        try:
            args = dict(pending.args)
            args["confirmed"] = True
            action_result = execute_action(
                pending.tool,
                args,
                cancel_event=cancel_event,
                request_quit=self._pill.quit_requested.emit,
                confirm_action=lambda *_: True,
                request_timer=self._timer_fired,
                transform_text=self._rewrite_text,
                assist_text=self._assist_text,
            )
            ok, status = action_result
            verified = bool(getattr(action_result, "verified", ok))
            effective_ok = bool(ok and verified)
            reason = str(getattr(action_result, "reason", "") or status)
            tag = "OK" if effective_ok else ("UNVERIFIED" if ok and not verified else "FAIL")
            log.info("[TOOL] Confirmed pending '%s' -> %s%s", pending.tool, tag, "" if effective_ok else f" ({reason})")
            self._pill.emotion_requested.emit("rewarding" if effective_ok else "confused", 1800)
            self._pill.state_changed.emit("speaking" if effective_ok else "error", "", status if effective_ok else reason)
            self._memory.add_turn("yes", status, tool_summary=status, domain=TOOL_TO_DOMAIN.get(pending.tool, ""))
            speak_text = status if effective_ok else reason
            self._speak_with_barge_in(speak_text[:220], session_id, cancel_event, allow_barge_in=True)
            if not self._is_stale(session_id, cancel_event):
                self._pill.collapse_requested.emit(3000)
        finally:
            if resume_wake_after:
                with self._lock:
                    should_wake = (
                        self._wake_enabled
                        and not self._active_mode
                        and not self._live_active
                        and not self._shutting_down
                    )
                if should_wake and self._audio_manager is not None:
                    self._audio_manager.set_mode(AudioMode.IDLE_WAKE)

    def _handle_confirm_button(self) -> None:
        pending = self._pending.pop_if_valid()
        if pending is None:
            return
        threading.Thread(
            target=self._execute_pending_action,
            args=(pending,),
            kwargs={"resume_wake_after": True},
            daemon=True,
        ).start()

    def _handle_cancel_button(self) -> None:
        pending = self._pending.clear("user clicked cancel")
        if pending is None:
            return
        self._pill.state_changed.emit("action", "", "Cancelled.")
        self._memory.add_turn("cancel", "Cancelled.", domain=TOOL_TO_DOMAIN.get(pending.tool, ""))
        self._pill.collapse_requested.emit(1500)

    def end_active_session(self, mood: str = "sleepy", duration_ms: int = 2400) -> None:
        """Exit Active Mode back to standby, clearing short-term memory and pending actions."""
        with self._lock:
            self._active_mode = False
            self._active_deadline = 0.0
        self._memory.clear()
        self._pending.clear("session ended")
        self._pill.pending_confirm_cleared.emit()
        if mood:
            self._pill.emotion_requested.emit(mood, duration_ms)

    def _exit_active_mode(self, label: str = "") -> None:
        with self._lock:
            self._active_mode = False
            self._active_deadline = 0.0
            self._is_speaking = False
            self._journal_pending = None
            self._active_cancel.set()
            self._session_id += 1
            session_id = self._session_id
            self._active_cancel = threading.Event()
            self._recorder.cancel()
        self._barge_in.stop()
        self._tts.stop()
        if label:
            self._pill.state_changed.emit("action", "", label)
            self._pill.collapse_requested.emit(1200)
        else:
            self._pill.state_changed.emit("idle", "", "")
        self._finish_session(session_id)

    def _on_wake_error(self, exc: Exception) -> None:
        del exc
        with self._lock:
            self._wake_enabled = False
        self._pill.wake_status_changed.emit(False)

    def _on_wake_detect(self):
        with self._lock:
            if not self._wake_enabled or self._busy or self._shutting_down:
                return None
            self._busy = True
            self._active_cancel.set()
            self._session_id += 1
            token = (self._session_id, threading.Event())
            self._active_cancel = token[1]
        self._pill.state_changed.emit("listening", "", "")
        return token

    def _on_wake_complete(self, token, wav_bytes, phrase: str) -> None:
        session_id, cancel_event = token
        if self._is_stale(session_id, cancel_event):
            return

        def process() -> None:
            try:
                self._process_audio(wav_bytes, session_id, cancel_event, phrase)
            finally:
                self._finish_session(session_id)

        threading.Thread(target=process, daemon=True).start()

    def _finish_session(self, session_id: int) -> None:
        listen_journal = False
        continue_active = False
        timed_out_active = False
        sleep_after_turn = False
        with self._lock:
            if session_id != self._session_id or self._shutting_down:
                return
            self._busy = False
            if self._committed_session_id == session_id:
                pass
            if self._journal_pending == "armed":
                self._journal_pending = "queued"
                listen_journal = True
            elif self._journal_pending == "recording":
                self._journal_pending = None
            if self._sleep_after_this_turn:
                self._sleep_after_this_turn = False
                self._active_mode = False
                self._active_deadline = 0.0
                sleep_after_turn = True
            elif not listen_journal and self._active_mode:
                if time.monotonic() < self._active_deadline:
                    continue_active = True
                else:
                    self._active_mode = False
                    self._active_deadline = 0.0
                    timed_out_active = True
            if not listen_journal and not continue_active and self._wake_enabled and not self._live_active:
                if self._audio_manager is not None:
                    self._audio_manager.set_mode(AudioMode.IDLE_WAKE)
                else:
                    self._wake.resume()
        if sleep_after_turn:
            if self._pending.get() is None:
                self.end_active_session("sleepy", 2400)
            else:
                self._pill.emotion_requested.emit("sleepy", 2400)
        elif timed_out_active:
            self._pill.emotion_requested.emit("sleepy", 2400)
        if listen_journal:
            self._pill.journal_listen_requested.emit()
        elif continue_active:
            self._start_active_listen(reset_timer=False)

    def _start_journal_listen(self):
        with self._lock:
            if self._shutting_down or self._journal_pending != "queued":
                return
            self._journal_pending = "recording"
        self._start_tap_listen()

    def _on_ptt_down(self, event) -> None:
        del event
        try:
            if keyboard.is_pressed("shift"):
                return
        except Exception:
            pass
        with self._lock:
            if self._shutting_down:
                return
        # Run outside the Windows hotkey callback thread so it never blocks.
        # Debouncing is enforced inside toggle_active_mode() via _f8_lock + F8_DEBOUNCE_MS.
        threading.Thread(target=self.toggle_active_mode, daemon=True).start()

    def _on_ptt_up(self, event) -> None:
        del event
        with self._lock:
            self._f8_held = False

    def _on_cancel_sleep_hotkey(self) -> None:
        threading.Thread(target=self.cancel_and_sleep, daemon=True).start()

    def cancel_and_sleep(self) -> None:
        """Explicitly abort capture/speech without executing and return to sleep."""
        log.info("[HOTKEY] Cancel/sleep triggered -> aborting capture and sleeping.")
        if self._audio_manager is not None:
            self._audio_manager.abort_capture()
        with self._lock:
            self._sleep_after_this_turn = False
            self._committed_session_id = None
            self._journal_pending = None
            self._active_mode = False
            self._active_deadline = 0.0
            self._is_speaking = False
            self._active_cancel.set()
            self._session_id += 1
            session_id = self._session_id
            self._active_cancel = threading.Event()
            self._recorder.cancel()
        self._barge_in.stop()
        self._tts.stop()
        self.end_active_session("sleepy", 2400)
        self._pill.state_changed.emit("action", "", "Cancelled")
        self._pill.collapse_requested.emit(1200)
        self._finish_session(session_id)

    def _on_kill_hotkey(self) -> None:
        threading.Thread(target=self.stop_all, daemon=True).start()

    def stop_all(self) -> None:
        """Immediately halt recording, Live Mode, active mode, LLM failover, actions, and speech."""
        live_session = None
        if self._audio_manager is not None:
            self._audio_manager.abort_capture()
        with self._lock:
            self._sleep_after_this_turn = False
            self._committed_session_id = None
            self._journal_pending = None
            self._active_mode = False
            self._active_deadline = 0.0
            self._is_speaking = False
            self._live_active = False
            live_session = self._live
            self._live = None
            self._busy = True
            self._action_loop_active = False
            self._voice_stop_cancel.set()
            self._wake.pause()
            self._active_cancel.set()
            self._session_id += 1
            session_id = self._session_id
            self._active_cancel = threading.Event()
            self._recorder.cancel()

        dict_session = self._dictation
        self._barge_in.stop()
        if dict_session is not None:
            dict_session.stop()
            self._pill.dictating_indicator_requested.emit(False)
        if live_session is not None:
            live_session.stop()
            self._pill.live_status_changed.emit(False)
        if self._audio_manager is not None:
            self._audio_manager.set_mode(AudioMode.PAUSED)
        self._memory.clear()
        self._pending.clear("stop_all")
        self._pill.pending_confirm_cleared.emit()
        try:
            import mivi.tools.auto_scroll as auto_scroll_mod
            auto_scroll_mod.stop("stop_all")
        except Exception:
            pass
        self._number_overlay.request_hide()
        self._tts.stop()
        log.info("[FAST] Stopped by kill hotkey / user.")
        self._pill.state_changed.emit("action", "", "Stopped")
        self._pill.collapse_requested.emit(1200)
        self._finish_session(session_id)

    def _begin_listening(
        self,
        session_id: int,
        cancel_event: threading.Event,
        ready: threading.Event,
        preroll=None,
        tap: bool = False,
        active_wait: bool = False,
        *,
        flush_preroll: bool = False,
        settle_ms: int = 0,
        source: str = "f8",
    ) -> None:
        try:
            with self._audio_lock:
                if self._is_stale(session_id, cancel_event):
                    return
                self._tts.stop()
                if self._audio_manager is not None:
                    self._audio_manager.set_mode(
                        AudioMode.CAPTURING,
                        active_wait=active_wait,
                        flush_preroll=flush_preroll,
                        settle_ms=settle_ms,
                    )
                else:
                    self._barge_in.stop()
                    self._wake.pause(wait=True)
                    self._recorder.cancel()
                    self._recorder.start(preroll=preroll, active_wait=active_wait)
                if self._is_stale(session_id, cancel_event):
                    if self._audio_manager is not None:
                        self._audio_manager.set_mode(AudioMode.PAUSED)
                    else:
                        self._recorder.cancel()
                    return
                self._pill.state_changed.emit("listening", "", "")
                if tap:
                    threading.Thread(
                        target=self._finish_tap_listen,
                        args=(session_id, cancel_event, ready, active_wait),
                        kwargs={"source": source},
                        daemon=True,
                    ).start()
        except Exception as exc:
            if self._is_stale(session_id, cancel_event):
                return
            log.error("[AUDIO] Mic start error: %s", exc)
            self._pill.state_changed.emit("error", "", f"Mic error: {exc}")
            self._pill.collapse_requested.emit(3000)
            with self._lock:
                if session_id == self._session_id:
                    self._active_mode = False
                    self._active_deadline = 0.0
            self._finish_session(session_id)
        finally:
            ready.set()

    def _finish_tap_listen(
        self,
        session_id: int,
        cancel_event: threading.Event,
        ready: threading.Event,
        active_wait: bool = False,
        *,
        source: str = "f8",
    ) -> None:
        ready.wait()
        start_timeout = None
        tag = "[WAKE]" if source == "wake_word" else "[AUDIO]"
        if active_wait:
            with self._lock:
                remaining = self._active_deadline - time.monotonic()
            if remaining <= 0:
                if not self._is_stale(session_id, cancel_event):
                    log.info("%s Capture exited early (source=%s reason=active_deadline_expired)", tag, source)
                    if self._audio_manager is not None:
                        self._audio_manager.set_mode(AudioMode.PAUSED)
                    else:
                        self._recorder.cancel()
                    with self._lock:
                        if session_id == self._session_id:
                            self._active_mode = False
                            self._active_deadline = 0.0
                    self._pill.emotion_requested.emit("sleepy", 2400)
                    self._pill.state_changed.emit("idle", "", "")
                    self._finish_session(session_id)
                return
            start_timeout = remaining
        waiter = self._audio_manager if self._audio_manager is not None else self._recorder
        if waiter.wait_for_silence(cancel_event, start_timeout=start_timeout) and not self._is_stale(
            session_id, cancel_event
        ):
            reason = waiter.last_exit_reason() if hasattr(waiter, "last_exit_reason") else ""
            if source == "wake_word":
                log.info("[WAKE] Capture completed (source=%s reason=%s)", source, reason or "speech_ended")
            with self._lock:
                already_committed = self._committed_session_id == session_id
            if not already_committed:
                self._finish_listening_and_process(session_id, cancel_event, ready, source=source)
        elif not self._is_stale(session_id, cancel_event):
            with self._lock:
                already_committed = self._committed_session_id == session_id
            if already_committed:
                return
            reason = waiter.last_exit_reason() if hasattr(waiter, "last_exit_reason") else ""
            log.info("%s Capture exited early (source=%s reason=%s)", tag, source, reason or "no_speech_timeout")
            if self._audio_manager is not None:
                self._audio_manager.set_mode(AudioMode.PAUSED)
            else:
                self._recorder.cancel()
            timed_out = False
            with self._lock:
                if active_wait and session_id == self._session_id:
                    self._active_mode = False
                    self._active_deadline = 0.0
                    timed_out = True
            if timed_out:
                self._pill.emotion_requested.emit("sleepy", 2400)
            self._pill.state_changed.emit("idle", "", "")
            self._finish_session(session_id)

    def _finish_listening_and_process(
        self,
        session_id: int,
        cancel_event: threading.Event,
        ready: threading.Event,
        *,
        source: str = "f8",
    ) -> None:
        try:
            ready.wait()
            with self._audio_lock:
                if self._is_stale(session_id, cancel_event):
                    return
                wav_bytes = (
                    self._audio_manager.stop_capture()
                    if self._audio_manager is not None
                    else self._recorder.stop()
                )
            self._process_audio(wav_bytes, session_id, cancel_event, source=source)
        finally:
            self._finish_session(session_id)

    def _process_audio(
        self,
        wav_bytes: bytes | None,
        session_id: int,
        cancel_event: threading.Event,
        wake_phrase: str = "",
        *,
        source: str = "",
    ) -> None:
        if self._is_stale(session_id, cancel_event):
            return

        tag = "[WAKE]" if source == "wake_word" else "[AUDIO]"
        with self._lock:
            journal_capture = self._journal_pending == "recording"
            if journal_capture:
                self._journal_pending = None

        if not wav_bytes:
            meta = (
                self._audio_manager.last_capture_meta()
                if (self._audio_manager is not None and hasattr(self._audio_manager, "last_capture_meta"))
                else {}
            )
            reason = (meta.get("exit_reason") if isinstance(meta, dict) else "") or "empty_wav"
            log.info("%s Capture exited early (source=%s reason=%s)", tag, source or "default", reason)
            self._pill.state_changed.emit("idle", "", "")
            return

        # 1. Transcribe via Groq Whisper (passing capture RMS/speech meta for silence & hallucination gates)
        self._pill.state_changed.emit("thinking", "", "Transcribing...")
        try:
            meta = (
                self._audio_manager.last_capture_meta()
                if (self._audio_manager is not None and hasattr(self._audio_manager, "last_capture_meta"))
                else {}
            )
            if isinstance(meta, dict) and "max_rms" in meta:
                transcript = transcribe_audio(
                    wav_bytes,
                    max_rms=meta.get("max_rms"),
                    speech_started=meta.get("speech_started"),
                    vad_chunks=meta.get("vad_chunks"),
                )
            else:
                transcript = transcribe_audio(wav_bytes)
            if wake_phrase:
                prefix = r"^\s*" + r"[\s,.-]+".join(re.escape(word) for word in wake_phrase.split())
                transcript = re.sub(prefix + r"\b[\s,.:;!?-]*", "", transcript, count=1, flags=re.IGNORECASE)
        except Exception as exc:
            if self._is_stale(session_id, cancel_event):
                return
            log.error("[ERROR] STT error: %s", exc)
            # Stop active-mode recapture loops immediately and return cleanly to IDLE_WAKE.
            with self._lock:
                self._active_mode = False
                self._active_deadline = 0.0
                self._sleep_after_this_turn = False
            msg = "STT limit reached" if ("429" in str(exc) or "limit" in str(exc).lower()) else "STT unavailable"
            self._pill.emotion_requested.emit("flicker", 900)
            self._pill.state_changed.emit("error", "", msg)
            self._pill.collapse_requested.emit(3200)
            return

        if self._is_stale(session_id, cancel_event):
            return

        if not transcript:
            log.info("%s Capture exited early (source=%s reason=empty_stt)", tag, source or "default")
            self._pill.emotion_requested.emit("confused", 1800)
            self._pill.state_changed.emit("action", "", "Didn't catch that")
            self._pill.collapse_requested.emit(1500)
            return

        self._process_text_command(
            transcript,
            session_id=session_id,
            cancel_event=cancel_event,
            journal_capture=journal_capture,
            from_text=False,
            restore_hwnd=0,
        )

    def _on_text_command(self, text: str) -> None:
        cleaned = (text or "").strip()
        if not cleaned:
            return
        last_win = get_active_window_context()
        restore_hwnd = int(last_win.get("hwnd") or 0)
        with self._lock:
            if self._shutting_down or self._live_active:
                return
            self._active_cancel.set()
            self._session_id += 1
            session_id = self._session_id
            cancel_event = self._active_cancel = threading.Event()
            self._busy = True

        def run() -> None:
            try:
                self._process_text_command(
                    cleaned,
                    session_id=session_id,
                    cancel_event=cancel_event,
                    journal_capture=False,
                    from_text=True,
                    restore_hwnd=restore_hwnd,
                )
            finally:
                self._finish_session(session_id)

        threading.Thread(target=run, name="MiviTextCmd", daemon=True).start()

    def reload_config_and_macros(self) -> None:
        """Hot-reload config.yaml, macros.yaml, LLM/vision providers, and plugin hooks."""
        try:
            _cfg.reload_config()
            _macros.load_macros(force=True)
            rebuild_providers()
            try:
                import mivi.tools.vision_tools as vision_tools
                vision_tools.rebuild_vision_providers()
            except Exception as exc:
                log.warning("[ERROR] Vision provider reload skipped: %s", exc)
            self._tts.set_provider(_cfg.TTS_PROVIDER)
            self._pill.set_voice_provider(_cfg.TTS_PROVIDER)
            if _cfg.is_plugin_enabled("personal"):
                reminders.start(self._reminder_fired)
            else:
                reminders.stop()
            try:
                import mivi.tools.chrome_bridge as chrome_bridge
                if _cfg.is_plugin_enabled("browser"):
                    chrome_bridge.start_bridge(_cfg.BROWSER_BRIDGE_PORT)
                else:
                    chrome_bridge.stop_bridge()
            except Exception as exc:
                log.warning("[ERROR] Chrome bridge reload skipped: %s", exc)
            msg = "Config & macros reloaded."
            log.info("[FAST] %s", msg)
            self._pill.emotion_requested.emit("rewarding", 1000)
            self._pill.state_changed.emit("action", "", msg)
            self._pill.collapse_requested.emit(2200)
        except Exception as exc:
            log.error("[ERROR] Reload failed: %s", exc)
            self._pill.state_changed.emit("error", "", f"Reload failed: {exc}")
            self._pill.collapse_requested.emit(3200)

    def _process_text_command(
        self,
        transcript: str,
        session_id: int,
        cancel_event: threading.Event,
        journal_capture: bool = False,
        from_text: bool = False,
        restore_hwnd: int = 0,
    ) -> None:
        if self._is_stale(session_id, cancel_event):
            return

        skip_tts = from_text and bool(_cfg.SILENT_TEXT_REPLIES)
        log.info("[AUDIO] %s command received.", "Text" if from_text else "Voice")
        self._pill.state_changed.emit("thinking", transcript, "Thinking...")

        # 1b. Handle active PendingAction confirmation state machine before routing.
        active_pending = self._pending.get()
        if active_pending is not None:
            decision = classify_confirmation_reply(transcript)
            if decision == "confirm":
                confirmed_action = self._pending.pop_if_valid()
                if confirmed_action is not None:
                    self._execute_pending_action(confirmed_action)
                    return
            elif decision == "cancel":
                self._pending.clear("user cancelled by voice")
                self._pill.pending_confirm_cleared.emit()
                self._pill.state_changed.emit("speaking", transcript, "Cancelled.")
                self._memory.add_turn(transcript, "Cancelled.", domain=TOOL_TO_DOMAIN.get(active_pending.tool, ""))
                if not skip_tts:
                    self._speak_with_barge_in("Cancelled.", session_id, cancel_event, allow_barge_in=False)
                if not self._is_stale(session_id, cancel_event):
                    self._pill.collapse_requested.emit(1500)
                return
            else:
                # Unrelated command: discard pending confirmation and proceed normally.
                self._pending.clear("superseded by new command")
                self._pill.pending_confirm_cleared.emit()

        # 2. Route through fast lane, then domain-filtered multi-provider LLM failover
        with self._lock:
            provider = self._provider
        active_window = get_active_window_context()
        overlay_fn = getattr(getattr(self, "_number_overlay", None), "is_visible", None)
        overlay_visible = bool(overlay_fn()) if callable(overlay_fn) else None
        fast_plan = ({"reply": "Journal entry saved.", "actions": [
            {"tool": "log_journal", "args": {"text": transcript}}]}
            if journal_capture else route_fast(transcript, number_overlay_visible=overlay_visible))
        from_fast_route = fast_plan is not None
        if fast_plan is not None:
            log.info("[FAST] Matched local route.")
            plan = fast_plan
        else:
            plan = route_command(
                transcript,
                cancel_event=cancel_event,
                provider=provider,
                active_window=active_window,
                history=self._memory.format_for_llm(),
                last_domain=self._memory.last_domain,
            )
        if self._is_stale(session_id, cancel_event):
            return
        if plan.get("voice_stop") and _cfg.is_feature_enabled("voice_stop"):
            log.info("[FAST] Voice Stop matched -> invoking stop_all().")
            self.stop_all()
            return
        # Handle optional Show Numbers overlay routes locally on main Qt GUI thread via signals.
        plan_actions = plan.get("actions") or []
        overlay_tool = str(plan_actions[0].get("tool") or "") if len(plan_actions) == 1 else ""
        if overlay_tool in {"show_numbers", "hide_numbers", "click_number"} and _cfg.is_feature_enabled("show_numbers"):
            self._handle_number_overlay_command(
                overlay_tool,
                plan_actions[0].get("args") or {},
                transcript=transcript,
                session_id=session_id,
                cancel_event=cancel_event,
                active_window=active_window,
                turn_saw_untrusted=False,
                from_text=from_text,
            )
            return
        if overlay_tool in {"start_dictation", "stop_dictation"} and _cfg.is_feature_enabled("dictation"):
            self._handle_dictation_command(
                overlay_tool,
                transcript=transcript,
                session_id=session_id,
                cancel_event=cancel_event,
                from_text=from_text,
            )
            return
        if plan.get("sleep") or any(a.get("tool") == "standby" for a in (plan.get("actions") or [])):
            self.end_active_session("sleepy", 2400)
            sleep_reply = (plan.get("reply") or "Going back to sleep.").strip()
            self._pill.state_changed.emit("speaking", transcript, sleep_reply)
            if not skip_tts:
                self._speak_with_barge_in(sleep_reply, session_id, cancel_event, allow_barge_in=False)
            if not self._is_stale(session_id, cancel_event):
                self._pill.collapse_requested.emit(1500)
            return
        if plan.get("capture") == "journal":
            with self._lock:
                self._journal_pending = "armed"
            prompt = plan["reply"]
            self._pill.state_changed.emit("speaking", transcript, prompt)
            if not skip_tts:
                self._speak_with_barge_in(prompt, session_id, cancel_event, allow_barge_in=False)
            return

        reply = (plan.get("reply") or "").strip() or "Done."
        actions = plan.get("actions") or []
        mood = str(plan.get("mood") or "").strip().lower()
        if mood and mood != "neutral":
            self._pill.emotion_requested.emit(mood, 1800)

        # Anti-Hallucination Action Guard: never speak confirmation when an imperative command returned 0 actions.
        imperative_failed = False
        if fast_plan is None and not actions and is_imperative_command(transcript):
            log.error("[ERROR] LLM returned zero actions for imperative command")
            extra_domains = _expand_domains_for_retry(transcript)
            retry_plan = route_command(
                transcript,
                cancel_event=cancel_event,
                provider=provider,
                active_window=active_window,
                history=self._memory.format_for_llm(),
                last_domain=self._memory.last_domain,
                extra_domains=extra_domains,
                retry_hint=(
                    "The user requested a concrete OS, browser, or UI action. "
                    "Return a valid tool call in 'actions'; do NOT return an empty actions list."
                ),
            )
            if self._is_stale(session_id, cancel_event):
                return
            retry_actions = retry_plan.get("actions") or []
            if retry_actions:
                actions = retry_actions
                reply = (retry_plan.get("reply") or "").strip() or "Done."
            else:
                imperative_failed = True
                reply = "I couldn't execute that action."
                self._pill.emotion_requested.emit("confused", 1800)

        # 3. Execute requested actions sequentially with untrusted-content & PendingAction tracking
        last_status = ""
        last_domain = ""
        displayed = []
        failures: list[str] = []
        turn_saw_untrusted = False
        turn_tainted_session = False
        enable_voice_stop_wake = (
            _cfg.is_feature_enabled("voice_stop")
            and bool(actions)
            and (
                len(actions) > 1
                or any(str(a.get("tool") or "") in {"run_macro", "launch_workspace"} for a in actions)
            )
            and self._audio_manager is not None
        )
        if enable_voice_stop_wake:
            with self._lock:
                self._action_loop_active = True
                can_wake_now = self._wake_enabled and not self._is_speaking and not self._live_active and not self._shutting_down
            if can_wake_now and self._audio_manager is not None:
                self._audio_manager.ensure_wake_worker()
                self._audio_manager.set_mode(AudioMode.IDLE_WAKE)
        try:
            for idx, action in enumerate(actions):
                if self._is_stale(session_id, cancel_event):
                    return

                tool_name = str(action.get("tool") or "")
                tool_args = action.get("args") or {}
                if tool_name == "open_url" and "google.com/search" in str(tool_args.get("url") or "").lower():
                    from mivi.core.fast_router import is_likely_misheard_short_command

                    if is_likely_misheard_short_command(transcript):
                        reason = "Skipped Google Search for likely misheard short command."
                        log.warning("[ROUTER] %s (transcript=%r)", reason, transcript)
                        failures.append(reason)
                        last_status = reason
                        self._pill.state_changed.emit("error", transcript, reason)
                        continue
                last_domain = TOOL_TO_DOMAIN.get(tool_name, last_domain)
                if tool_name in _DESTRUCTIVE_QUESTION_TOOLS and is_interrogative_without_destructive_verb(transcript):
                    reason = f"Blocked '{tool_name}' on an interrogative phrase without a close/delete verb."
                    log.warning("[TOOL] %s -> FAIL (%s)", tool_name, reason)
                    failures.append(reason)
                    last_status = reason
                    self._pill.state_changed.emit("error", transcript, reason)
                    continue
                needs_confirm, confirm_reason = self._requires_pending_confirmation(
                    tool_name,
                    tool_args,
                    turn_saw_untrusted,
                    active_window=active_window,
                    session_tainted=self._memory.is_tainted(),
                    from_fast_route=from_fast_route,
                )
                if needs_confirm:
                    self._arm_pending_action(
                        tool_name, tool_args, confirm_reason, transcript, session_id, cancel_event, from_text=from_text
                    )
                    return

                # Critical focus handoff: restore last non-Mivi window before typed active-window tools.
                if from_text and restore_hwnd and tool_name in _ACTIVE_WINDOW_TOOLS:
                    try:
                        _unlock_and_focus_hwnd(restore_hwnd)
                        time.sleep(0.12)
                    except Exception as exc:
                        log.warning("[ERROR] Focus handoff failed before '%s': %s", tool_name, exc)

                extra_kw = {"untrusted_context": True} if turn_saw_untrusted else {}
                action_result = execute_action(
                    tool_name,
                    tool_args,
                    cancel_event=cancel_event,
                    request_quit=self._pill.quit_requested.emit,
                    confirm_action=self._confirm_action,
                    request_timer=self._timer_fired,
                    transform_text=self._rewrite_text,
                    assist_text=self._assist_text,
                    display_text=displayed.append,
                    **extra_kw,
                )
                ok, status = action_result
                verified = bool(getattr(action_result, "verified", ok))
                effective_ok = bool(ok and verified)
                reason = str(getattr(action_result, "reason", "") or status)
                if tool_name in UNTRUSTED_TOOLS or getattr(action_result, "untrusted", False):
                    turn_saw_untrusted = True
                    if tool_name in SESSION_TAINT_TOOLS:
                        turn_tainted_session = True
                        self._memory.mark_tainted(tool_name)
                        log.info("[TOOL] Marked turn & session tainted after '%s'", tool_name)
                    else:
                        log.info("[TOOL] Marked turn untrusted (session clean) after '%s'", tool_name)
                if tool_name == "quit_assistant" and effective_ok:
                    return
                if tool_name in {
                    "read_list", "wa_read_messages", "wa_draft_message",
                    "describe_screen", "read_and_summarize_file",
                    "gmail_list_unread", "gmail_read", "cal_list_events",
                    "listen_system_audio", "list_macros",
                    "get_page_summary_text", "uia_list_elements", "list_chrome_profiles",
                } and effective_ok:
                    displayed.append(status)
                last_status = status if effective_ok else reason
                tag = "OK" if effective_ok else ("UNVERIFIED" if ok and not verified else "FAIL")
                log.info("[TOOL] %s -> %s%s", tool_name, tag, "" if effective_ok else f" ({reason})")

                if self._is_stale(session_id, cancel_event):
                    return

                self._pill.state_changed.emit(
                    "action" if effective_ok else "error",
                    transcript,
                    last_status,
                )
                if effective_ok and tool_name in {"log_workout", "start_bansuri_practice", "git_quick_commit"}:
                    self._pill.emotion_requested.emit("rewarding", 2200)
                elif effective_ok and tool_name == "night_mode":
                    self._pill.emotion_requested.emit("sleepy", 2600)
                elif not effective_ok:
                    failures.append(reason)
                    low_status = reason.lower()
                    if any(token in low_status for token in (
                        "not found", "no files matching", "no matching files",
                        "doesn't exist", "does not exist",
                    )):
                        self._pill.emotion_requested.emit("confused", 1800)

                # Give newly launched apps a brief moment before subsequent typing/keys
                if effective_ok and idx + 1 < len(actions):
                    next_tool = str(actions[idx + 1].get("tool") or "")
                    if tool_name in {"open_app", "switch_app"} and next_tool in {
                        "type_text",
                        "press_key",
                        "chrome_tab_action",
                    }:
                        if cancel_event.wait(0.55):
                            return
        finally:
            if enable_voice_stop_wake:
                with self._lock:
                    self._action_loop_active = False
                    self._voice_stop_cancel.set()
                if self._audio_manager is not None and self._audio_manager.mode == AudioMode.IDLE_WAKE:
                    self._audio_manager.set_mode(AudioMode.PAUSED)

        if self._is_stale(session_id, cancel_event):
            return

        # Adjust spoken reply if an action failed or search returned details
        spoken_reply = reply
        if failures:
            spoken_reply = failures[-1]
        elif actions and any(a.get("tool") in {"search_files", "list_folder", "organize_folder", "system_status",
                                              "expense_summary", "read_list", "explain_or_translate_selected",
                                              "log_journal", "log_workout", "log_expense", "add_to_list",
                                              "start_bansuri_practice", "night_mode",
                                              "list_reminders", "morning_brief", "list_chrome_tabs", "add_reminder",
                                              "git_status", "recent_files", "open_project", "kill_port",
                                              "git_quick_commit", "paste_from_history", "insert_snippet",
                                              "transform_selected_text", "set_volume", "toggle_mute",
                                              "media_key", "set_brightness", "set_timer",
                                              "open_latest_file", "run_macro", "list_macros",
                                              "open_app", "switch_app", "focus_window", "open_via_start_search",
                                              "window_action", "open_folder", "arrange_windows",
                                              "task_view", "snap_layout", "virtual_desktop",
                                              "show_desktop", "minimize_all", "pin_window",
                                              "find_on_page", "zoom", "previous_window",
                                              "open_windows_panel", "force_kill_app",
                                              "windows_setting",
                                              "describe_screen", "look_and_click", "drag_and_drop",
                                              "fill_form_visually", "switch_app_chat",
                                              "uia_list_elements", "uia_find_element", "uia_click", "uia_fill_field",
                                              "click_dom_target", "get_page_summary_text",
                                              "list_chrome_profiles", "switch_chrome_profile",
                                              "open_youtube_item", "play_youtube_index", "youtube_control",
                                              "screen_recorder", "voice_memo", "screen_utility", "auto_scroll",
                                              "read_and_summarize_file", "trash_file", "empty_recycle_bin",
                                              "gmail_list_unread", "gmail_read", "gmail_draft", "gmail_send",
                                              "cal_list_events", "cal_add_event", "telegram_send", "slack_send",
                                              "listen_system_audio",
                                              "wa_open_chat", "wa_read_messages", "wa_draft_message",
                                              "wa_send_confirmed_message", "wa_start_call"} for a in actions) and last_status:
            spoken_reply = last_status[:220]

        pill_state = "error" if (failures or imperative_failed) else "speaking"
        if displayed and not failures:
            self._pill.state_changed.emit("result", "", displayed[-1])
        else:
            self._pill.state_changed.emit(pill_state, transcript, spoken_reply)

        # 4. Record short-term memory & speak reply (skip TTS for typed cmds when silent_text_replies=true)
        self._memory.add_turn(
            transcript,
            spoken_reply,
            tool_summary=last_status,
            untrusted=turn_saw_untrusted,
            domain=last_domain,
            taint_session=turn_tainted_session,
        )
        silent_scroll_adj = (
            not failures
            and bool(_cfg.FEATURE_AUTO_SCROLL_SILENT_ADJUSTMENTS)
            and len(actions) == 1
            and actions[0].get("tool") == "auto_scroll"
            and str((actions[0].get("args") or {}).get("action") or "").strip().lower()
            in {"faster", "slower", "pause", "resume", "reverse", "set_speed"}
        )
        if (
            not skip_tts
            and not silent_scroll_adj
            and should_speak_reply(
                from_text=from_text,
                untrusted=turn_saw_untrusted,
                has_failure=bool(failures),
            )
        ):
            self._speak_with_barge_in(spoken_reply, session_id, cancel_event, allow_barge_in=True)

        if self._is_stale(session_id, cancel_event):
            return

        # Reset the active-mode timer after every completed reply (or arm configurable follow-up window).
        follow_up_on = _cfg.is_feature_enabled("follow_up_listening")
        with self._lock:
            sleep_after = self._sleep_after_this_turn
            if self._active_mode and not sleep_after:
                keep_active = True
                if follow_up_on:
                    follow_s = max(1.0, float(_cfg.FEATURE_FOLLOW_UP_SECONDS))
                    self._active_deadline = time.monotonic() + follow_s
                    log.info("[AUDIO] Follow-up listening window set to %.1fs.", follow_s)
                else:
                    self._active_deadline = time.monotonic() + _cfg.ACTIVE_SESSION_SECONDS
            elif (
                follow_up_on
                and not sleep_after
                and not skip_tts
                and not failures
                and not imperative_failed
                and self._pending.get() is None
            ):
                follow_s = max(1.0, float(_cfg.FEATURE_FOLLOW_UP_SECONDS))
                self._active_mode = True
                self._active_deadline = time.monotonic() + follow_s
                keep_active = True
                log.info("[AUDIO] Follow-up listening armed for %.1fs.", follow_s)
            else:
                keep_active = False

        # Keep the subtitle visible briefly after playback (or transition to next listen).
        collapse_ms = 8000 if displayed else 3000
        if not keep_active:
            self._pill.collapse_requested.emit(collapse_ms)

    def _handle_dictation_command(
        self,
        tool_name: str,
        *,
        transcript: str,
        session_id: int,
        cancel_event: threading.Event,
        from_text: bool,
    ) -> None:
        skip_tts = from_text and bool(_cfg.SILENT_TEXT_REPLIES)
        if tool_name == "stop_dictation":
            if self._dictation is not None:
                self._dictation.stop()
            self._pill.dictating_indicator_requested.emit(False)
            self._pill.state_changed.emit("action", transcript, "Dictation stopped.")
            if not skip_tts and should_speak_reply(from_text=from_text, untrusted=False):
                self._speak_with_barge_in("Dictation stopped.", session_id, cancel_event, allow_barge_in=False)
            if not self._is_stale(session_id, cancel_event):
                self._pill.collapse_requested.emit(1500)
            return

        if self._audio_manager is None:
            msg = "Microphone stream unavailable for dictation."
            self._pill.state_changed.emit("error", transcript, msg)
            self._pill.collapse_requested.emit(2400)
            return

        session = DictationSession(
            get_active_window=get_active_window_context,
            transcribe_fn=transcribe_audio,
            on_indicator=self._pill.dictating_indicator_requested.emit,
            on_status=lambda st, usr, msg: self._pill.state_changed.emit(st, usr, msg),
            on_emotion=lambda emo, ms: self._pill.emotion_requested.emit(emo, ms),
        )
        with self._lock:
            self._dictation = session
            self._sleep_after_this_turn = False
        try:
            if not skip_tts and should_speak_reply(from_text=from_text, untrusted=False):
                self._speak_with_barge_in("Dictating.", session_id, cancel_event, allow_barge_in=False)
            self._pill.state_changed.emit("idle", "", "")
            exit_msg = session.run(self._audio_manager, cancel_event, AudioMode)
            if not self._is_stale(session_id, cancel_event):
                self._pill.state_changed.emit("action", "", exit_msg)
                self._pill.collapse_requested.emit(2000)
        finally:
            with self._lock:
                if self._dictation is session:
                    self._dictation = None

    @staticmethod
    def _hide_chrome_dom_numbers(tab_id: int | None = None) -> None:
        try:
            import mivi.tools.chrome_bridge as chrome_bridge

            if chrome_bridge.is_connected():
                chrome_bridge.hide_dom_numbers(tab_id=tab_id)
        except Exception as exc:
            log.debug("[OVERLAY] hide_dom_numbers failed: %s", exc)

    def _handle_number_overlay_command(
        self,
        tool_name: str,
        tool_args: dict,
        *,
        transcript: str,
        session_id: int,
        cancel_event: threading.Event,
        active_window: dict | None,
        turn_saw_untrusted: bool,
        from_text: bool,
    ) -> None:
        """Handle show_numbers, hide_numbers, and click_number via Chrome DOM or native Qt UIA overlay."""
        skip_tts = from_text and bool(_cfg.SILENT_TEXT_REPLIES)
        hwnd = int((active_window or {}).get("hwnd") or 0)
        proc = str((active_window or {}).get("process") or "").strip().lower()

        if tool_name == "show_numbers":
            fg_title = str((active_window or {}).get("title") or "").strip().replace("\n", " ")[:120]
            bridge_connected = False
            chrome_bridge_mod = None
            try:
                import mivi.tools.chrome_bridge as chrome_bridge_mod

                bridge_connected = bool(chrome_bridge_mod.is_connected())
            except Exception as exc:
                log.debug("[OVERLAY] Failed checking chrome_bridge connection state: %s", exc)
            is_browser_proc = proc in _CHROME_BRIDGE_PROCESSES
            trying_path = "chrome_dom" if (is_browser_proc and bridge_connected) else "uia"
            log.info(
                "[OVERLAY] show_numbers | fg_proc=%s fg_title='%s' bridge_connected=%s -> trying=%s",
                proc or "unknown",
                fg_title,
                bridge_connected,
                trying_path,
            )

            # Prefer real DOM numbering on Chrome/PWA/Edge http(s) windows when the bridge is connected.
            if is_browser_proc:
                if not bridge_connected or chrome_bridge_mod is None:
                    log.info("[OVERLAY] chrome_dom skipped/failed: bridge not connected; falling back to UIA")
                else:
                    try:
                        ok, dom_res = chrome_bridge_mod.show_dom_numbers(
                            limit=DEFAULT_OVERLAY_LIMIT,
                            foreground_title=fg_title,
                        )
                        if ok and isinstance(dom_res, dict) and dom_res.get("ok") and int(dom_res.get("count") or 0) > 0:
                            tab_id = dom_res.get("tabId")
                            entries = self._number_overlay.set_dom_overlay(
                                hwnd,
                                dom_res.get("items") or [],
                                tab_id=int(tab_id) if isinstance(tab_id, int) else None,
                            )
                            log.info("[OVERLAY] Showing %d Chrome DOM badge(s) for hwnd=%s tab=%s", len(entries), hwnd, tab_id)
                            msg = f"Showing {len(entries)} numbers."
                            self._pill.state_changed.emit("speaking", transcript, msg)
                            if not skip_tts and should_speak_reply(from_text=from_text, untrusted=False):
                                self._speak_with_barge_in(msg, session_id, cancel_event, allow_barge_in=True)
                            if not self._is_stale(session_id, cancel_event):
                                self._pill.collapse_requested.emit(2400)
                            return
                        res_text = str(dom_res or "").lower()
                        restricted_page = (
                            "not an http(s) webpage" in res_text
                            or any(s in res_text for s in ("chrome://", "about:", "edge://", "chrome-extension://"))
                        )
                        if restricted_page:
                            msg = "Numbers aren't supported on Chrome system pages; open a website first."
                            log.info("[OVERLAY] Restricted Chrome page (%s); skipping UIA titlebar fallback", dom_res)
                            self._pill.emotion_requested.emit("confused", 1800)
                            self._pill.state_changed.emit("error", transcript, msg)
                            if not skip_tts and should_speak_reply(from_text=from_text, untrusted=False):
                                self._speak_with_barge_in(msg, session_id, cancel_event, allow_barge_in=True)
                            if not self._is_stale(session_id, cancel_event):
                                self._pill.collapse_requested.emit(2400)
                            return
                        log.info("[OVERLAY] chrome_dom skipped/failed: %s; falling back to UIA", dom_res)
                    except Exception as exc:
                        log.info("[OVERLAY] chrome_dom skipped/failed: %s; falling back to UIA", exc)

            import mivi.tools.uia_tools as uia_tools

            items = uia_tools.uia_list_elements(
                max_depth=10,
                limit=DEFAULT_OVERLAY_LIMIT,
                hwnd=hwnd,
                timeout_seconds=DEFAULT_WALK_TIMEOUT_SECONDS,
            )
            if not items:
                if proc in {"gemini.exe", "chrome.exe", "chrome_proxy.exe", "msedge.exe", "codex.exe", "chatgpt.exe"} or (
                    hasattr(uia_tools, "last_walk_was_chromium_blocked") and uia_tools.last_walk_was_chromium_blocked()
                ):
                    msg = "This app blocks UI accessibility; use Chrome for numbered clicking."
                else:
                    msg = "No clickable elements found."
                self._pill.emotion_requested.emit("confused", 1800)
                self._pill.state_changed.emit("error", transcript, msg)
            else:
                entries = self._number_overlay.request_show(hwnd, items)
                msg = f"Showing {len(entries)} numbers." if entries else "No clickable elements found."
                self._pill.state_changed.emit("speaking" if entries else "error", transcript, msg)
            if not skip_tts and should_speak_reply(from_text=from_text, untrusted=False):
                self._speak_with_barge_in(msg, session_id, cancel_event, allow_barge_in=True)
            if not self._is_stale(session_id, cancel_event):
                self._pill.collapse_requested.emit(2400)
            return

        if tool_name == "hide_numbers":
            self._number_overlay.request_hide()
            msg = "Numbers hidden."
            self._pill.state_changed.emit("action", transcript, msg)
            if not skip_tts and should_speak_reply(from_text=from_text, untrusted=False):
                self._speak_with_barge_in(msg, session_id, cancel_event, allow_barge_in=True)
            if not self._is_stale(session_id, cancel_event):
                self._pill.collapse_requested.emit(1500)
            return

        # click_number: ALWAYS check safety.py BEFORE clicking (for both DOM and native overlays).
        idx = int(tool_args.get("index") or 0)
        mode = self._number_overlay.get_mode()
        entry = self._number_overlay.get_entry(idx)
        if entry is None:
            msg = f"Number {idx} is not on screen."
            self._pill.emotion_requested.emit("confused", 1500)
            self._pill.state_changed.emit("error", transcript, msg)
            if not skip_tts and should_speak_reply(from_text=from_text, untrusted=False):
                self._speak_with_barge_in(msg, session_id, cancel_event, allow_barge_in=True)
            if not self._is_stale(session_id, cancel_event):
                self._pill.collapse_requested.emit(1800)
            return

        label = str(entry.get("name") or entry.get("label") or entry.get("automation_id") or f"element {idx}").strip()
        safety_tool = "click_dom_target" if mode == "dom" else "uia_click"
        needs_confirm, confirm_reason = self._requires_pending_confirmation(
            safety_tool,
            {"target": label},
            turn_saw_untrusted,
            active_window=active_window,
        )
        if needs_confirm:
            self._number_overlay.request_hide()
            self._arm_pending_action(
                safety_tool,
                {"target": label},
                confirm_reason,
                transcript,
                session_id,
                cancel_event,
                from_text=from_text,
            )
            return

        if mode == "dom":
            import mivi.tools.chrome_bridge as chrome_bridge

            tab_id = entry.get("tab_id")
            self._number_overlay.request_hide(send_dom_hide=False)
            ok, dom_res = chrome_bridge.click_dom_number(idx, tab_id=tab_id)
            if ok and isinstance(dom_res, dict) and dom_res.get("ok"):
                msg = f"Clicked {idx}."
                self._pill.state_changed.emit("action", transcript, msg)
            else:
                reason = (
                    str(dom_res.get("reason") or dom_res.get("error") or "DOM click failed.")
                    if isinstance(dom_res, dict)
                    else str(dom_res or "DOM click failed.")
                )
                msg = reason
                self._pill.state_changed.emit("error", transcript, msg)
            if not skip_tts and should_speak_reply(from_text=from_text, untrusted=False):
                self._speak_with_barge_in(msg, session_id, cancel_event, allow_barge_in=True)
            if not self._is_stale(session_id, cancel_event):
                self._pill.collapse_requested.emit(1800)
            return

        import mivi.tools.uia_tools as uia_tools

        self._number_overlay.request_hide()
        rect = entry.get("rect")
        if rect:
            uia_tools._click_rect_center(rect)
            msg = f"Clicked {idx}."
            self._pill.state_changed.emit("action", transcript, msg)
        else:
            msg = f"Element {idx} has no clickable bounds."
            self._pill.state_changed.emit("error", transcript, msg)
        if not skip_tts and should_speak_reply(from_text=from_text, untrusted=False):
            self._speak_with_barge_in(msg, session_id, cancel_event, allow_barge_in=True)
        if not self._is_stale(session_id, cancel_event):
            self._pill.collapse_requested.emit(1800)

    def shutdown(self) -> None:
        self._cleanup_hooks()
        self._app.quit()


def main() -> int:
    mutex = acquire_single_instance_mutex()
    if mutex is None:
        log.info("[ERROR] Mivi is already running; exiting duplicate instance.")
        return 0

    try:
        app = QApplication(sys.argv)
        app.setApplicationName("Mivi")
        app.setQuitOnLastWindowClosed(False)

        controller = MiviController(app)
        controller.start()

        # Keep Ctrl+C responsive in Windows console while Qt event loop runs
        def _handle_sigint(signum, frame) -> None:
            del signum, frame
            controller.shutdown()

        signal.signal(signal.SIGINT, _handle_sigint)
        sig_timer = QTimer()
        sig_timer.setInterval(250)
        sig_timer.timeout.connect(lambda: None)
        sig_timer.start()

        return app.exec()
    finally:
        release_single_instance_mutex(mutex)


if __name__ == "__main__":
    raise SystemExit(main())
