"""Entry point for Mivi — lightweight Windows 11 desktop voice assistant."""

from __future__ import annotations

import os
import re
import signal
import sys
import threading
import time
from types import SimpleNamespace

os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import keyboard
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from audio_io import (
    AudioRecorder,
    BargeInListener,
    TTSPlayer,
    WakeWordListener,
    calibrate_ambient_noise,
    transcribe_audio,
)
from battery_watcher import BatteryWatcher
from config import (
    ACTIVE_SESSION_SECONDS,
    AMBIENT_CALIBRATE_BUTTON_SECONDS,
    AMBIENT_CALIBRATE_STARTUP_SECONDS,
    BARGE_IN_ENABLED,
    KILL_HOTKEY,
    NOTES_DIR,
    PTT_HOTKEY,
    WAKEWORD_ENABLED,
)
from fast_router import route_fast
from llm_router import (
    assist_text,
    print_provider_status,
    rewrite_text,
    route_command,
    set_failover_callback,
)
from reminders import store as reminders
from tools import ClipboardMonitor, cancel_all_timers, execute_action, take_screenshot
from ui_pill import MiviPill


class MiviController:
    """Connects global hotkeys, audio I/O, LLM router, tools, and the notch pill UI."""

    def __init__(self, app: QApplication) -> None:
        self._app = app
        self._lock = threading.Lock()
        self._audio_lock = threading.Lock()
        self._recording_ready = threading.Event()
        self._session_id = 0
        self._active_cancel = threading.Event()
        self._f8_held = False
        self._active_mode = False
        self._active_deadline = 0.0
        self._is_speaking = False
        self._live_active = False
        self._shutting_down = False
        self._busy = False
        self._journal_pending = None
        self._wake_enabled = WAKEWORD_ENABLED
        self._provider = "Auto Failover"

        self._recorder = AudioRecorder()
        self._barge_in = BargeInListener()
        self._live = None
        self._clipboard = ClipboardMonitor()
        self._battery = BatteryWatcher(
            self._battery_fired,
            on_emotion=lambda emotion, ms: self._pill.emotion_requested.emit(emotion, ms),
        )
        self._tts = TTSPlayer()
        self._pill = MiviPill(level_provider=self._current_level)
        set_failover_callback(lambda _from, _to: self._pill.emotion_requested.emit("flicker", 650))
        self._wake = WakeWordListener(self._on_wake_detect, self._on_wake_complete, self._on_wake_error)

        self._pill.cancel_requested.connect(self.stop_all)
        self._pill.quit_requested.connect(self.shutdown)
        self._pill.wake_word_toggled.connect(self._toggle_wake)
        self._pill.listen_requested.connect(self._start_active_listen)
        self._pill.journal_listen_requested.connect(self._start_journal_listen)
        self._pill.voice_engine_changed.connect(self._set_voice_engine)
        self._pill.mute_toggled.connect(self._tts.set_muted)
        self._pill.provider_changed.connect(self._set_provider)
        self._pill.screenshot_requested.connect(self._quick_screenshot)
        self._pill.live_mode_toggled.connect(self._toggle_live_mode)
        self._pill.calibrate_mic_requested.connect(self._calibrate_mic)
        self._pill.set_wake_word_enabled(self._wake_enabled)
        self._pill.set_voice_engine(self._tts.use_elevenlabs)
        self._pill.set_live_mode_enabled(False)
        self._app.aboutToQuit.connect(self._cleanup_hooks)

    def _current_level(self) -> float:
        if self._live_active and self._live is not None:
            return self._live.level
        return self._recorder.level

    def start(self) -> None:
        NOTES_DIR.mkdir(parents=True, exist_ok=True)
        print_provider_status()
        self._pill.show()
        self._register_hotkeys()
        self._clipboard.start()
        self._battery.start()
        reminders.start(self._reminder_fired)

        def startup_audio():
            try:
                import native_apps
                native_apps.refresh_apps()
            except Exception:
                pass
            calibrate_ambient_noise(AMBIENT_CALIBRATE_STARTUP_SECONDS)
            with self._lock:
                should_wake = self._wake_enabled and not self._shutting_down and not self._live_active
            if should_wake:
                self._wake.start()
                self._wake.resume()

        threading.Thread(target=startup_audio, name="MiviStartupAudio", daemon=True).start()

        print("=" * 48)
        print("Mivi is running (low-RAM Windows 11 assistant)")
        print(f"  Tap   {PTT_HOTKEY.upper():<12} -> Toggle {ACTIVE_SESSION_SECONDS}s Active Mode / barge-in")
        print(f"  Wake word          -> {'Enabled' if self._wake_enabled else 'Disabled'}")
        print(f"  Press {KILL_HOTKEY.upper():<12} -> Stop / cancel immediately")
        print(f"  Notes folder      -> {NOTES_DIR}")
        print("  Right-click pill or tray icon to Quit.")
        print("=" * 48)

    def _register_hotkeys(self) -> None:
        try:
            keyboard.on_press_key(PTT_HOTKEY, self._on_ptt_down, suppress=False)
            keyboard.on_release_key(PTT_HOTKEY, self._on_ptt_up, suppress=False)
            keyboard.add_hotkey(KILL_HOTKEY, self._on_kill_hotkey, suppress=False)
        except Exception as exc:
            print(f"[HOTKEY] Failed to register global hotkeys: {exc}")
            self._pill.state_changed.emit("error", "", f"Hotkey error: {exc}")
            self._pill.collapse_requested.emit(4000)

    def _cleanup_hooks(self) -> None:
        with self._lock:
            self._shutting_down = True
            self._active_mode = False
            self._active_deadline = 0.0
            self._is_speaking = False
            self._active_cancel.set()
        self._barge_in.stop()
        if self._live is not None:
            self._live.stop()
        self._wake.stop()
        self._clipboard.stop()
        self._battery.stop()
        reminders.stop()
        cancel_all_timers()
        set_failover_callback(None)
        try:
            keyboard.unhook_all()
        except Exception:
            pass
        self._recorder.cancel()
        self._tts.stop()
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
                self._wake.pause(wait=True)
                self._pill.state_changed.emit("listening", "", "Calibrating mic (1s)...")
                floor = calibrate_ambient_noise(AMBIENT_CALIBRATE_BUTTON_SECONDS)
                self._pill.state_changed.emit("action", "", f"Mic calibrated (floor {floor:.3f})")
                self._pill.collapse_requested.emit(2400)
            finally:
                with self._lock:
                    self._busy = False
                    if self._wake_enabled and not self._live_active and not self._shutting_down:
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
        from live_mode import LiveModeSession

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
            self._wake.resume()

    def _toggle_wake(self, enabled: bool) -> None:
        with self._lock:
            if self._shutting_down:
                return
            self._wake_enabled = enabled
            if enabled:
                self._wake.start()
                if not self._busy:
                    self._wake.resume()
            else:
                self._wake.pause()
        print(f"[WAKE] {'Enabled' if enabled else 'Disabled'}")

    def _set_voice_engine(self, elevenlabs: bool) -> None:
        self._tts.use_elevenlabs = elevenlabs

    def _set_provider(self, provider: str) -> None:
        with self._lock:
            self._provider = provider

    def _quick_screenshot(self) -> None:
        def capture() -> None:
            ok, status = take_screenshot()
            print(f"[SCREENSHOT] {status}")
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
        try:
            if allow_barge_in and BARGE_IN_ENABLED and not getattr(self._tts, "muted", False):
                self._wake.pause(wait=True)
                self._barge_in.start(
                    cancel_event,
                    lambda: self._trigger_barge_in(session_id, cancel_event),
                )
                barge_started = True
            self._tts.speak(text, cancel_event=cancel_event)
        finally:
            if barge_started:
                self._barge_in.stop()
            with self._lock:
                if session_id == self._session_id:
                    self._is_speaking = False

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
        print("[BARGE-IN] Interrupted speech; listening for new command.")
        threading.Thread(
            target=self._begin_listening,
            args=(session_id, cancel_event, ready, None, True, True),
            daemon=True,
        ).start()

    def _start_active_listen(self, reset_timer: bool = True) -> None:
        with self._lock:
            if self._shutting_down:
                return
            preroll = self._wake.take_preroll()
            self._wake.pause()
            self._active_cancel.set()
            self._active_mode = True
            if reset_timer:
                self._active_deadline = time.monotonic() + ACTIVE_SESSION_SECONDS
            self._session_id += 1
            session_id = self._session_id
            cancel_event = self._active_cancel = threading.Event()
            ready = self._recording_ready = threading.Event()
            self._busy = True
        threading.Thread(
            target=self._begin_listening,
            args=(session_id, cancel_event, ready, preroll, True, True),
            daemon=True,
        ).start()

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
        """One-tap F8: barge-in if speaking, submit if recording speech, or toggle 60s Active Mode."""
        with self._lock:
            if self._shutting_down or self._live_active:
                return
            speaking = self._is_speaking
            active = self._active_mode
            session_id = self._session_id
            cancel_event = self._active_cancel
            ready = self._recording_ready
        if speaking:
            self._trigger_barge_in(session_id, cancel_event)
            return
        if self._recorder.is_recording is True and self._recorder.has_speech is True:
            self._finish_listening_and_process(session_id, cancel_event, ready)
            return
        if active:
            self._exit_active_mode("Active mode off")
            return
        self._start_active_listen(reset_timer=True)

    def end_active_session(self, mood: str = "sleepy", duration_ms: int = 2400) -> None:
        """Exit Active Mode back to standby without touching PC power state."""
        with self._lock:
            self._active_mode = False
            self._active_deadline = 0.0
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
        self._pill.state_changed.emit("listening", "", "Listening...")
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
        with self._lock:
            if session_id != self._session_id or self._shutting_down:
                return
            self._busy = False
            if self._journal_pending == "armed":
                self._journal_pending = "queued"
                listen_journal = True
            elif self._journal_pending == "recording":
                self._journal_pending = None
            if not listen_journal and self._active_mode:
                if time.monotonic() < self._active_deadline:
                    continue_active = True
                else:
                    self._active_mode = False
                    self._active_deadline = 0.0
                    timed_out_active = True
            if not listen_journal and not continue_active and self._wake_enabled and not self._live_active:
                self._wake.resume()
        if timed_out_active:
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
        with self._lock:
            if self._f8_held or self._shutting_down:
                return
            self._f8_held = True
        # Run outside the Windows keyboard hook thread so it never blocks
        threading.Thread(target=self.toggle_active_mode, daemon=True).start()

    def _on_ptt_up(self, event) -> None:
        del event
        with self._lock:
            self._f8_held = False

    def _on_kill_hotkey(self) -> None:
        threading.Thread(target=self.stop_all, daemon=True).start()

    def stop_all(self) -> None:
        """Immediately halt recording, Live Mode, active mode, LLM failover, actions, and speech."""
        live_session = None
        with self._lock:
            self._journal_pending = None
            self._active_mode = False
            self._active_deadline = 0.0
            self._is_speaking = False
            self._live_active = False
            live_session = self._live
            self._live = None
            self._busy = True
            self._wake.pause()
            self._active_cancel.set()
            self._session_id += 1
            session_id = self._session_id
            self._active_cancel = threading.Event()
            self._recorder.cancel()

        self._barge_in.stop()
        if live_session is not None:
            live_session.stop()
            self._pill.live_status_changed.emit(False)
        self._tts.stop()
        print("[MIVI] Stopped by kill hotkey / user.")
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
    ) -> None:
        try:
            with self._audio_lock:
                if self._is_stale(session_id, cancel_event):
                    return
                self._barge_in.stop()
                self._wake.pause(wait=True)
                self._tts.stop()
                self._recorder.cancel()
                self._recorder.start(preroll=preroll, active_wait=active_wait)
                if self._is_stale(session_id, cancel_event):
                    self._recorder.cancel()
                    return
                self._pill.state_changed.emit("listening", "", "Listening...")
                if tap:
                    threading.Thread(
                        target=self._finish_tap_listen,
                        args=(session_id, cancel_event, ready, active_wait),
                        daemon=True,
                    ).start()
        except Exception as exc:
            if self._is_stale(session_id, cancel_event):
                return
            print(f"[AUDIO] Mic start error: {exc}")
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
    ) -> None:
        ready.wait()
        start_timeout = None
        if active_wait:
            with self._lock:
                remaining = self._active_deadline - time.monotonic()
            if remaining <= 0:
                if not self._is_stale(session_id, cancel_event):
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
        if self._recorder.wait_for_silence(cancel_event, start_timeout=start_timeout) and not self._is_stale(
            session_id, cancel_event
        ):
            self._finish_listening_and_process(session_id, cancel_event, ready)
        elif not self._is_stale(session_id, cancel_event):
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
        self, session_id: int, cancel_event: threading.Event, ready: threading.Event
    ) -> None:
        try:
            ready.wait()
            with self._audio_lock:
                if self._is_stale(session_id, cancel_event):
                    return
                wav_bytes = self._recorder.stop()
            self._process_audio(wav_bytes, session_id, cancel_event)
        finally:
            self._finish_session(session_id)

    def _process_audio(self, wav_bytes: bytes | None, session_id: int,
                       cancel_event: threading.Event, wake_phrase: str = "") -> None:
        if self._is_stale(session_id, cancel_event):
            return

        with self._lock:
            journal_capture = self._journal_pending == "recording"
            if journal_capture:
                self._journal_pending = None

        if not wav_bytes:
            self._pill.state_changed.emit("idle", "", "")
            return

        # 1. Transcribe via Groq Whisper
        self._pill.state_changed.emit("thinking", "", "Transcribing...")
        try:
            transcript = transcribe_audio(wav_bytes)
            if wake_phrase:
                prefix = r"^\s*" + r"[\s,.-]+".join(re.escape(word) for word in wake_phrase.split())
                transcript = re.sub(prefix + r"\b[\s,.:;!?-]*", "", transcript, count=1, flags=re.IGNORECASE)
        except Exception as exc:
            if self._is_stale(session_id, cancel_event):
                return
            print(f"[STT] Error: {exc}")
            self._pill.state_changed.emit("error", "", str(exc))
            self._pill.collapse_requested.emit(3200)
            return

        if self._is_stale(session_id, cancel_event):
            return

        if not transcript:
            self._pill.emotion_requested.emit("confused", 1800)
            self._pill.state_changed.emit("action", "", "Didn't catch that")
            self._pill.collapse_requested.emit(1500)
            return

        print("[STT] Command received.")
        self._pill.state_changed.emit("thinking", transcript, "Thinking...")

        # 2. Route through multi-provider LLM failover
        with self._lock:
            provider = self._provider
        plan = ({"reply": "Journal entry saved.", "actions": [
            {"tool": "log_journal", "args": {"text": transcript}}]}
            if journal_capture else route_fast(transcript))
        if plan is None:
            plan = route_command(transcript, cancel_event=cancel_event, provider=provider)
        if self._is_stale(session_id, cancel_event):
            return
        if plan.get("sleep") or any(a.get("tool") == "standby" for a in (plan.get("actions") or [])):
            self.end_active_session("sleepy", 2400)
            sleep_reply = (plan.get("reply") or "Going back to sleep.").strip()
            self._pill.state_changed.emit("speaking", transcript, sleep_reply)
            self._speak_with_barge_in(sleep_reply, session_id, cancel_event, allow_barge_in=False)
            if not self._is_stale(session_id, cancel_event):
                self._pill.collapse_requested.emit(1500)
            return
        if plan.get("capture") == "journal":
            with self._lock:
                self._journal_pending = "armed"
            prompt = plan["reply"]
            self._pill.state_changed.emit("speaking", transcript, prompt)
            self._speak_with_barge_in(prompt, session_id, cancel_event, allow_barge_in=False)
            return

        reply = (plan.get("reply") or "").strip() or "Done."
        actions = plan.get("actions") or []
        mood = str(plan.get("mood") or "").strip().lower()
        if mood and mood != "neutral":
            self._pill.emotion_requested.emit(mood, 1800)

        # 3. Execute requested actions sequentially
        last_status = ""
        displayed = []
        failures: list[str] = []
        for idx, action in enumerate(actions):
            if self._is_stale(session_id, cancel_event):
                return

            tool_name = str(action.get("tool") or "")
            tool_args = action.get("args") or {}
            ok, status = execute_action(tool_name, tool_args, cancel_event=cancel_event,
                                        request_quit=self._pill.quit_requested.emit,
                                        confirm_action=self._confirm_action,
                                        request_timer=self._timer_fired,
                                        transform_text=self._rewrite_text,
                                        assist_text=self._assist_text,
                                        display_text=displayed.append)
            if tool_name == "quit_assistant" and ok:
                return
            if tool_name in {
                "read_list", "wa_read_messages", "wa_draft_message",
                "describe_screen", "read_and_summarize_file",
                "gmail_list_unread", "gmail_read", "cal_list_events",
                "listen_system_audio",
            } and ok:
                displayed.append(status)
            last_status = status
            print(f"[TOOL] {tool_name} -> {'OK' if ok else 'FAIL'}")

            if self._is_stale(session_id, cancel_event):
                return

            self._pill.state_changed.emit(
                "action" if ok else "error",
                transcript,
                status,
            )
            if ok and tool_name in {"log_workout", "start_bansuri_practice", "git_quick_commit"}:
                self._pill.emotion_requested.emit("rewarding", 2200)
            elif ok and tool_name == "night_mode":
                self._pill.emotion_requested.emit("sleepy", 2600)
            elif not ok:
                failures.append(status)
                low_status = status.lower()
                if any(token in low_status for token in (
                    "not found", "no files matching", "no matching files",
                    "doesn't exist", "does not exist",
                )):
                    self._pill.emotion_requested.emit("confused", 1800)

            # Give newly launched apps a brief moment before subsequent typing/keys
            if ok and idx + 1 < len(actions):
                next_tool = str(actions[idx + 1].get("tool") or "")
                if tool_name in {"open_app", "switch_app"} and next_tool in {
                    "type_text",
                    "press_key",
                    "chrome_tab_action",
                }:
                    time.sleep(0.55)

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
                                              "open_latest_file",
                                              "open_app", "switch_app", "focus_window", "open_via_start_search",
                                              "window_action", "open_folder", "arrange_windows",
                                              "task_view", "snap_layout", "virtual_desktop",
                                              "show_desktop", "minimize_all", "pin_window",
                                              "find_on_page", "zoom", "previous_window",
                                              "open_windows_panel", "force_kill_app",
                                              "windows_setting",
                                              "describe_screen", "look_and_click", "drag_and_drop",
                                              "fill_form_visually", "switch_app_chat",
                                              "read_and_summarize_file", "trash_file", "empty_recycle_bin",
                                              "gmail_list_unread", "gmail_read", "gmail_draft", "gmail_send",
                                              "cal_list_events", "cal_add_event", "telegram_send", "slack_send",
                                              "listen_system_audio",
                                              "wa_open_chat", "wa_read_messages", "wa_draft_message",
                                              "wa_send_confirmed_message", "wa_start_call"} for a in actions) and last_status:
            spoken_reply = last_status[:220]

        pill_state = "error" if failures else "speaking"
        if displayed and not failures:
            self._pill.state_changed.emit("result", "", displayed[-1])
        else:
            self._pill.state_changed.emit(pill_state, transcript, spoken_reply)

        # 4. Speak reply using the configured voice provider (with barge-in support)
        self._speak_with_barge_in(spoken_reply, session_id, cancel_event, allow_barge_in=True)

        if self._is_stale(session_id, cancel_event):
            return

        # Reset the 60-second Active Mode timer after every completed reply.
        with self._lock:
            keep_active = self._active_mode
            if keep_active:
                self._active_deadline = time.monotonic() + ACTIVE_SESSION_SECONDS

        # Keep the subtitle visible briefly after playback (or transition to next listen).
        collapse_ms = 8000 if displayed else 3000
        if not keep_active:
            self._pill.collapse_requested.emit(collapse_ms)

    def shutdown(self) -> None:
        self._cleanup_hooks()
        self._app.quit()


def main() -> int:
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


if __name__ == "__main__":
    raise SystemExit(main())
