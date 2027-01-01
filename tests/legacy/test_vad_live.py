"""Offline tests for Silero VAD ONNX, proximity gating, drawer controls, and Gemini Live Mode."""
from __future__ import annotations

import os
import threading
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtWidgets import QApplication, QPushButton

import audio_io
import config
import live_mode
import main
from ui_pill import MiviPill


class MemorySettings:
    def __init__(self):
        self.values = {}

    def value(self, key, default=None):
        return self.values.get(key, default)

    def setValue(self, key, value):
        self.values[key] = value

    def sync(self):
        pass


class SileroVadAndProximityTests(unittest.TestCase):
    def test_config_thresholds_and_real_onnx_loads_without_torch(self):
        self.assertEqual(config.VAD_SPEECH_THRESHOLD, 0.55)
        self.assertEqual(config.VAD_CHUNK_SAMPLES, 512)
        self.assertEqual(config.VAD_SILENCE_STOP_SECONDS, 1.1)
        self.assertEqual(config.MAX_LISTEN_SECONDS, 12)
        self.assertEqual(config.GEMINI_LIVE_MODEL, "gemini-4-live")
        self.assertTrue(config.VAD_MODEL_PATH.is_file())

        vad = audio_io.SileroVAD()
        silence = np.zeros(512, dtype=np.int16)
        prob = vad.probability(silence)
        self.assertIsNotNone(prob)
        self.assertLess(prob, 0.2)
        vad.reset()

    def test_two_stage_gate_blocks_distant_voice_and_low_prob_noise(self):
        old_ambient = audio_io.get_ambient_rms()
        try:
            # Verify max_auto_floor caps high ambient noise at 0.0060 by default.
            audio_io.set_ambient_rms(0.02)
            self.assertAlmostEqual(audio_io.get_proximity_floor(), config.MAX_AUTO_FLOOR, places=4)

            with patch.object(config, "MAX_AUTO_FLOOR", 0.08), \
                 patch.object(config, "AMBIENT_MULTIPLIER", 2.5):
                floor = audio_io.set_ambient_rms(0.02)  # 0.02 * 2.5 = 0.050
                self.assertAlmostEqual(floor, 0.050, places=3)

                # High VAD prob (0.9) but below proximity floor -> rejected!
                high_vad = Mock()
                high_vad.probability.return_value = 0.9
                gate = audio_io.SpeechGate(vad=high_vad, threshold=0.55)
                quiet_chunk = np.full(512, 500, dtype=np.int16)  # RMS ~0.015 < 0.050
                is_speech, _ = gate.is_speech(quiet_chunk)
                self.assertFalse(is_speech)
                high_vad.probability.assert_not_called()

                # Loud noise above proximity floor but low VAD prob (0.2) -> rejected!
                low_vad = Mock()
                low_vad.probability.return_value = 0.2
                gate2 = audio_io.SpeechGate(vad=low_vad, threshold=0.55)
                loud_chunk = np.full(512, 4000, dtype=np.int16)  # RMS ~0.122 >= 0.050
                is_speech, _ = gate2.is_speech(loud_chunk)
                self.assertFalse(is_speech)
                low_vad.probability.assert_called_once()

                # Loud AND VAD prob >= 0.55 -> accepted!
                gate3 = audio_io.SpeechGate(vad=high_vad, threshold=0.55)
                is_speech, _ = gate3.is_speech(loud_chunk)
                self.assertTrue(is_speech)
        finally:
            audio_io.set_ambient_rms(old_ambient)

    def test_hard_cutoffs_1_1s_silence_and_12s_cap(self):
        rec = audio_io.AudioRecorder()
        rec._recording = True
        rec._active_wait = True
        rec._speech_started = True
        now = time.monotonic()
        rec._start_time = now - 3.0
        rec._speech_start_time = now - 3.0
        rec._last_voice_at = now - 1.2
        cancel = threading.Event()
        self.assertTrue(rec.wait_for_silence(cancel))

        rec._last_voice_at = now
        rec._speech_start_time = now - 12.2
        self.assertTrue(rec.wait_for_silence(cancel))

    def test_f8_while_recording_submits_immediately(self):
        with patch.object(main, "AudioRecorder") as rec_cls, patch.object(main, "TTSPlayer") as tts, \
             patch.object(main, "MiviPill"), patch.object(main, "WakeWordListener"), \
             patch.object(main, "BargeInListener"):
            tts.return_value.muted = True
            rec_cls.return_value.is_recording = True
            rec_cls.return_value.has_speech = True
            ctrl = main.MiviController(Mock())
        with patch.object(ctrl, "_commit_active_capture") as submit:
            ctrl.toggle_active_mode()
        submit.assert_called_once()


class LiveModeAndDrawerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_drawer_live_toggle_and_calibrate_button(self):
        pill = MiviPill(settings=MemorySettings())
        live_events = []
        calibrated = []
        pill.live_mode_toggled.connect(live_events.append)
        pill.calibrate_mic_requested.connect(lambda: calibrated.append(True))
        try:
            self.assertFalse(pill._drawer_live.isChecked())
            pill._drawer_live.click()
            self.assertEqual(live_events, [True])
            self.assertTrue(pill._drawer_live.isChecked())
            pill.set_live_mode_enabled(False)
            self.assertFalse(pill._drawer_live.isChecked())
            cal_btn = next(b for b in pill._drawer.findChildren(QPushButton) if b.text() == "Calibrate")
            cal_btn.click()
            self.assertEqual(calibrated, [True])
        finally:
            pill.hide_tray()
            pill.close()

    def test_live_mode_missing_key_and_error_messages(self):
        errors = []
        session = live_mode.LiveModeSession(on_state=lambda *_: None, on_error=errors.append)
        with patch.object(live_mode, "GEMINI_API_KEY", ""):
            self.assertFalse(session.start())
        self.assertEqual(len(errors), 1)
        self.assertIn("GEMINI_API_KEY", errors[0])

        self.assertIn("limit", live_mode._friendly_live_error(RuntimeError("429 RESOURCE_EXHAUSTED")).lower())
        self.assertIn("gemini-4-live", live_mode._friendly_live_error(RuntimeError("404 NOT_FOUND")))
        self.assertIn("disconnected", live_mode._friendly_live_error(RuntimeError("WebSocket closed")).lower())
        self.assertEqual(live_mode._parse_pcm_rate("audio/pcm;rate=24000"), 24000)

    def test_main_live_error_falls_back_cleanly(self):
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer") as tts, \
             patch.object(main, "MiviPill") as pill_cls, patch.object(main, "WakeWordListener") as wake_cls, \
             patch.object(main, "BargeInListener"):
            tts.return_value.muted = True
            ctrl = main.MiviController(Mock())
        ctrl._live_active = True
        ctrl._wake_enabled = True
        ctrl._on_live_error("Gemini Live disconnected. Switched to standard mode.")
        self.assertFalse(ctrl._live_active)
        pill_cls.return_value.live_status_changed.emit.assert_called_with(False)
        pill_cls.return_value.emotion_requested.emit.assert_called_with("flicker", 900)
        wake_cls.return_value.resume.assert_called_once()


if __name__ == "__main__":
    unittest.main()
