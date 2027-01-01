"""Offline unit tests for F8 second-press commit, abort, debounce, and AudioManager."""
from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

import mivi.audio.audio_io as audio_io
import mivi.core.config as config
import mivi.app as main
from mivi.ui.ui_pill import MiviPill


class AudioManagerCommitAbortTests(unittest.TestCase):
    def _make_manager(self, is_speech_flag: bool = False):
        gate = Mock()
        gate.reset = Mock()
        gate.is_speech.return_value = (is_speech_flag, 0.2)
        return audio_io.AudioManager(speech_gate=gate)

    def test_has_captured_audio_after_0_35s_even_with_quiet_frames_without_vad(self):
        old_ambient = audio_io.get_ambient_rms()
        try:
            audio_io.set_ambient_rms(0.0002)  # realistic quiet room -> floor=0.0015
            am = self._make_manager(is_speech_flag=False)
            am.set_mode(audio_io.AudioMode.CAPTURING, active_wait=True)
            self.assertFalse(am.has_captured_audio())

            # Feed 4 chunks * 512 = 2048 samples (0.128s < 0.15s) -> still False.
            quiet_voice = np.full((512, 1), 80, dtype=np.int16)  # RMS ~0.0024 (>= min_voice_rms=0.0015)
            for _ in range(4):
                am._on_audio(quiet_voice, 512, None, None)
            self.assertFalse(am.has_captured_audio())

            # Feed 8 more chunks -> 12 * 512 = 6144 samples (0.384s >= 0.15s) -> True!
            for _ in range(8):
                am._on_audio(quiet_voice, 512, None, None)
            self.assertTrue(am.has_captured_audio())
            self.assertFalse(am.has_speech)

            # commit_capture() returns WAV bytes immediately without tail sleep.
            cancel = threading.Event()
            with patch.object(audio_io.time, "sleep") as sleep_fn:
                wav = am.commit_capture()
                sleep_fn.assert_not_called()
            self.assertIsNotNone(wav)
            self.assertTrue(wav.startswith(b"RIFF"))
            self.assertTrue(am._force_commit.is_set())
            self.assertTrue(am.wait_for_silence(cancel))  # force_commit breaks out returning True
            self.assertEqual(am.mode, audio_io.AudioMode.PAUSED)
        finally:
            audio_io.set_ambient_rms(old_ambient)

    def test_abort_capture_discards_audio_and_breaks_wait(self):
        am = self._make_manager(is_speech_flag=True)
        am.set_mode(audio_io.AudioMode.CAPTURING, active_wait=True)
        loud = np.full((512, 1), 3000, dtype=np.int16)
        am._on_audio(loud, 512, None, None)
        self.assertTrue(am.has_captured_audio())

        self.assertIsNone(am.abort_capture())
        self.assertEqual(am.mode, audio_io.AudioMode.PAUSED)
        self.assertFalse(am.has_captured_audio())
        self.assertFalse(am.wait_for_silence(threading.Event()))
        self.assertIsNone(am.stop_capture())


class F8ControllerHotkeyTests(unittest.TestCase):
    def _make_controller(self):
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer") as tts, \
             patch.object(main, "MiviPill") as pill_cls, patch.object(main, "WakeWordListener"), \
             patch.object(main, "BargeInListener"):
            tts.return_value.muted = True
            ctrl = main.MiviController(Mock())
            ctrl._audio_manager = Mock()
            ctrl._audio_manager.mode = audio_io.AudioMode.PAUSED
            ctrl._recording_ready.set()
            return ctrl, pill_cls.return_value

    def test_f8_second_press_submit_and_sleep(self):
        ctrl, pill = self._make_controller()
        ctrl._active_mode = True
        ctrl._active_deadline = time.monotonic() + 60
        ctrl._audio_manager.is_capturing = True
        ctrl._audio_manager.has_captured_audio.return_value = True
        ctrl._audio_manager.commit_capture.return_value = b"RIFFfakewav"

        with patch.object(config, "SECOND_PRESS_BEHAVIOR", "submit_and_sleep"), \
             patch.object(config, "F8_DEBOUNCE_MS", 250), \
             patch.object(main, "transcribe_audio", return_value="volume 40"), \
             patch.object(main, "execute_action", return_value=(True, "Volume set to 40%.")), \
             patch.object(ctrl, "_start_active_listen") as reopen_fn:
            ctrl.toggle_active_mode()

        ctrl._audio_manager.commit_capture.assert_called_once()
        pill.state_changed.emit.assert_any_call("thinking", "", "Thinking...")
        pill.emotion_requested.emit.assert_any_call("sleepy", 2400)
        self.assertFalse(ctrl._active_mode)
        self.assertFalse(ctrl._sleep_after_this_turn)
        reopen_fn.assert_not_called()

    def test_f8_second_press_submit_and_continue(self):
        ctrl, pill = self._make_controller()
        ctrl._active_mode = True
        ctrl._active_deadline = time.monotonic() + 60
        ctrl._audio_manager.is_capturing = True
        ctrl._audio_manager.has_captured_audio.return_value = True
        ctrl._audio_manager.commit_capture.return_value = b"RIFFfakewav"

        with patch.object(config, "SECOND_PRESS_BEHAVIOR", "submit_and_continue"), \
             patch.object(config, "F8_DEBOUNCE_MS", 250), \
             patch.object(main, "transcribe_audio", return_value="volume 40"), \
             patch.object(main, "execute_action", return_value=(True, "Volume set to 40%.")), \
             patch.object(ctrl, "_start_active_listen") as reopen_fn:
            ctrl.toggle_active_mode()

        ctrl._audio_manager.commit_capture.assert_called_once()
        pill.state_changed.emit.assert_any_call("thinking", "", "Thinking...")
        self.assertTrue(ctrl._active_mode)
        self.assertFalse(ctrl._sleep_after_this_turn)
        reopen_fn.assert_called_once_with(reset_timer=False)

    def test_f8_with_zero_speech_aborts_and_sleeps(self):
        ctrl, pill = self._make_controller()
        ctrl._active_mode = True
        ctrl._active_deadline = time.monotonic() + 60
        ctrl._audio_manager.is_capturing = True
        ctrl._audio_manager.has_captured_audio.return_value = False

        with patch.object(main, "transcribe_audio") as stt_fn:
            ctrl.toggle_active_mode()

        ctrl._audio_manager.abort_capture.assert_called_once()
        ctrl._audio_manager.commit_capture.assert_not_called()
        stt_fn.assert_not_called()
        self.assertFalse(ctrl._active_mode)
        pill.emotion_requested.emit.assert_any_call("sleepy", 2400)

    def test_shift_f8_and_ctrl_shift_m_abort_mid_speech(self):
        ctrl, _pill = self._make_controller()
        ctrl._active_mode = True
        ctrl._sleep_after_this_turn = True
        ctrl._audio_manager.is_capturing = True
        with patch.object(main, "transcribe_audio") as stt_fn:
            ctrl.cancel_and_sleep()
        ctrl._audio_manager.abort_capture.assert_called_once()
        ctrl._tts.stop.assert_called()
        stt_fn.assert_not_called()
        self.assertFalse(ctrl._active_mode)
        self.assertFalse(ctrl._sleep_after_this_turn)

        ctrl._audio_manager.abort_capture.reset_mock()
        ctrl._active_mode = True
        ctrl._sleep_after_this_turn = True
        with patch.object(main, "transcribe_audio") as stt_fn:
            ctrl.stop_all()
        ctrl._audio_manager.abort_capture.assert_called_once()
        stt_fn.assert_not_called()
        self.assertFalse(ctrl._active_mode)
        self.assertFalse(ctrl._sleep_after_this_turn)

    def test_f8_debounce_ignores_rapid_bounce(self):
        ctrl, _pill = self._make_controller()
        ctrl._audio_manager.is_capturing = False
        with patch.object(config, "F8_DEBOUNCE_MS", 250), \
             patch.object(ctrl, "_start_active_listen") as start_fn:
            ctrl.toggle_active_mode()
            ctrl.toggle_active_mode()  # within 250ms -> ignored
        start_fn.assert_called_once()

    def test_pill_shows_no_f8_subtitle_when_listening(self):
        app = QApplication.instance() or QApplication([])
        pill = MiviPill(settings=Mock())
        try:
            pill._apply_state("listening", "", "")
            self.assertEqual(pill._status_text, "")
            self.assertNotIn("F8 to send", pill._status_text)
        finally:
            pill.hide_tray()
            pill.close()
        self.assertIsNotNone(app)

    def test_confirm_button_resumes_wake_after_tts(self):
        ctrl, _pill = self._make_controller()
        ctrl._wake_enabled = True
        ctrl._active_mode = False
        ctrl._live_active = False
        ctrl._audio_manager.mode = audio_io.AudioMode.BARGE_IN
        pending = Mock(tool="trash_file", args={"path": "x"})
        with patch.object(main, "execute_action", return_value=(True, "Moved.")):
            ctrl._execute_pending_action(pending, resume_wake_after=True)
        ctrl._audio_manager.set_mode.assert_called_with(audio_io.AudioMode.IDLE_WAKE)

    def test_transcribe_audio_logs_http_status_and_body(self):
        resp = Mock(status_code=400, headers={}, text='{"error":"invalid_audio"}')
        with patch.object(config, "STT_ORDER", ["groq_turbo"]), \
             patch.object(audio_io, "GROQ_API_KEY", "test-key"), \
             patch.object(audio_io.requests, "post", return_value=resp), \
             self.assertLogs("mivi.audio", level="INFO") as cm:
            with self.assertRaisesRegex(RuntimeError, "HTTP 400"):
                audio_io.transcribe_audio(b"RIFFbad")
        joined = "\n".join(cm.output)
        self.assertIn("HTTP 400", joined)
        self.assertIn("invalid_audio", joined)


if __name__ == "__main__":
    unittest.main()
