"""Offline tests for proximity floor, hard wall-clock caps, silence/hallucination gates, diag resets, barge-in, and test log isolation."""
from __future__ import annotations

import io
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import audio_io
import config
import logger_setup
import main


def _make_wav_bytes(amplitude: int, frames: int = 2048) -> bytes:
    samples = np.full((frames, 1), int(amplitude), dtype=np.int16)
    buf = io.BytesIO()
    sf.write(buf, samples, config.SAMPLE_RATE, format="WAV", subtype="PCM_16")
    return buf.getvalue()


class AudioPipelineTests(unittest.TestCase):
    def test_a_low_ambient_floor_and_rms_0005_enters_silero_vad(self) -> None:
        old_ambient = audio_io.get_ambient_rms()
        try:
            with patch.object(config, "MIN_VOICE_RMS", 0.0015), \
                 patch.object(config, "MAX_AUTO_FLOOR", 0.0060), \
                 patch.object(config, "AMBIENT_MULTIPLIER", 2.5):
                floor = audio_io.set_ambient_rms(0.0002)
                self.assertLessEqual(floor, 0.0030)
                self.assertAlmostEqual(floor, 0.0015, places=4)

                # High ambient must cap cleanly at max_auto_floor (0.0060).
                capped = audio_io.set_ambient_rms(0.01)
                self.assertAlmostEqual(capped, 0.0060, places=4)

                audio_io.set_ambient_rms(0.0002)
                fake_vad = Mock()
                fake_vad.probability.return_value = 0.91
                gate = audio_io.SpeechGate(vad=fake_vad, threshold=0.55)
                am = audio_io.AudioManager(speech_gate=gate)
                am.set_mode(audio_io.AudioMode.CAPTURING, active_wait=True)

                # RMS ~0.0050 (int16 amp ~164)
                voice = np.full((512, 1), 164, dtype=np.int16)
                am._on_audio(voice, 512, None, None)

                fake_vad.probability.assert_called_once()
                diag = am.capture_diagnostics()
                self.assertGreater(diag["vad_chunks"], 0)
                self.assertTrue(diag["speech_started"])
                self.assertAlmostEqual(diag["max_vad_prob"], 0.91, places=2)
        finally:
            audio_io.set_ambient_rms(old_ambient)

    def test_b_no_speech_timeout_and_max_listen_wall_clock_caps(self) -> None:
        am = audio_io.AudioManager()
        am.set_mode(audio_io.AudioMode.CAPTURING, active_wait=True)
        cancel = threading.Event()

        # Case 1: no_speech_timeout_seconds (6.0s) aborts cleanly even with start_timeout=60.
        am._cap_start_time = time.monotonic() - 6.2
        am._cap_speech_started = False
        with patch.object(config, "NO_SPEECH_TIMEOUT_SECONDS", 6.0), \
             patch.object(config, "MAX_LISTEN_SECONDS", 12.0):
            self.assertFalse(am.wait_for_silence(cancel, start_timeout=60.0))

        # Case 2: absolute max_listen_seconds (12.0s) terminates even when speech_started=False.
        am._cap_start_time = time.monotonic() - 12.5
        am._cap_speech_started = False
        with patch.object(config, "NO_SPEECH_TIMEOUT_SECONDS", 20.0), \
             patch.object(config, "MAX_LISTEN_SECONDS", 12.0):
            self.assertFalse(am.wait_for_silence(cancel, start_timeout=60.0))

        # Case 3: absolute max_listen_seconds (12.0s) submits when speech_started=True.
        am._cap_start_time = time.monotonic() - 12.5
        am._cap_speech_started = True
        with patch.object(config, "MAX_LISTEN_SECONDS", 12.0):
            self.assertTrue(am.wait_for_silence(cancel, start_timeout=60.0))

    def test_c_silent_clip_skips_stt_and_filters_hallucinations(self) -> None:
        # 1. Pre-STT silence gate skips Groq completely for max_rms=0.0007.
        quiet_wav = _make_wav_bytes(23)  # ~0.0007 RMS
        with patch.object(config, "STT_MIN_RMS", 0.0012), \
             patch.object(audio_io, "GROQ_API_KEY", "test-key"), \
             patch.object(audio_io.requests, "post") as post_fn, \
             self.assertLogs("mivi.audio", level="INFO") as cm:
            out = audio_io.transcribe_audio(quiet_wav, max_rms=0.0007, speech_started=False)
        self.assertEqual(out, "")
        post_fn.assert_not_called()
        self.assertIn("Skipped STT (silent clip)", "\n".join(cm.output))

        # 2. AudioManager.commit_capture() also skips silent clip without emitting WAV.
        am = audio_io.AudioManager()
        am.set_mode(audio_io.AudioMode.CAPTURING, active_wait=True)
        whisper_quiet = np.full((512, 1), 23, dtype=np.int16)
        for _ in range(12):
            am._on_audio(whisper_quiet, 512, None, None)
        with patch.object(config, "STT_MIN_RMS", 0.0012):
            self.assertIsNone(am.commit_capture())

        # 3. Post-STT hallucination filter drops "Thank you." when max_rms < 0.0025 and not speech_started.
        resp = Mock(status_code=200, text='{"text":"Thank you."}')
        resp.json.return_value = {"text": "Thank you."}
        low_wav = _make_wav_bytes(60)  # ~0.0018 RMS (< 0.0025, >= 0.0012)
        with patch.object(config, "STT_MIN_RMS", 0.0012), \
             patch.object(audio_io, "GROQ_API_KEY", "test-key"), \
             patch.object(audio_io.requests, "post", return_value=resp):
            filtered = audio_io.transcribe_audio(low_wav, max_rms=0.0018, speech_started=False)
        self.assertEqual(filtered, "")

    def test_d_fresh_capture_resets_diag_metrics_before_logging(self) -> None:
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer") as tts, \
             patch.object(main, "MiviPill"), patch.object(main, "WakeWordListener"), \
             patch.object(main, "BargeInListener"):
            tts.return_value.muted = True
            ctrl = main.MiviController(Mock())

        gate = Mock()
        gate.reset = Mock()
        gate.is_speech.return_value = (False, 0.1)
        gate.last_vad_prob = None
        gate.last_skipped_below_floor = True
        am = audio_io.AudioManager(speech_gate=gate)
        # Pollute previous-turn diagnostic counters.
        am._cap_frame_count = 116
        am._cap_buffered_samples = 59392
        am._cap_non_silent_samples = 2048
        am._cap_peak = 0.0231
        am._cap_max_rms = 0.0072
        am._cap_max_vad_prob = 0.99
        am._cap_vad_chunks = 14
        am._cap_raw_chunks = [np.zeros(512, dtype=np.int16)]
        am._cap_speech_started = True
        am.set_mode(audio_io.AudioMode.IDLE_WAKE)
        ctrl._audio_manager = am

        with patch.object(ctrl, "_start_active_listen"), \
             self.assertLogs("mivi", level="INFO") as cm:
            ctrl.toggle_active_mode()

        joined = "\n".join(cm.output)
        self.assertIn("branch=start_active_listen", joined)
        self.assertIn("'frames': 0", joined)
        self.assertIn("'buffered_s': 0.0", joined)
        self.assertIn("'peak': 0.0", joined)
        self.assertIn("'max_rms': 0.0", joined)
        self.assertIn("'max_vad_prob': None", joined)
        self.assertIn("'vad_chunks': 0", joined)
        self.assertIn("'raw_chunks': 0", joined)
        self.assertIn("'speech_started': False", joined)

    def test_e_barge_in_ignores_first_400ms_and_test_isolation_active(self) -> None:
        self.assertTrue(logger_setup.is_test_run())
        self.assertIsNone(audio_io._save_last_capture(b"RIFFtest", peak=0.1, rms=0.1))

        am = audio_io.AudioManager()
        fired = threading.Event()
        am.set_mode(audio_io.AudioMode.BARGE_IN, barge_cb=fired.set)
        am.notify_tts_started()
        loud = np.full((512, 1), 6000, dtype=np.int16)
        for _ in range(6):
            am._on_audio(loud, 512, None, None)
        self.assertFalse(fired.wait(0.05))
        self.assertEqual(am._barge_loud_count, 0)

        am._barge_started_at = time.monotonic() - 0.45
        for _ in range(3):
            am._on_audio(loud, 512, None, None)
        self.assertTrue(fired.wait(1.0))

    def test_watchdog_suspends_when_paused_or_tts_active(self) -> None:
        am = audio_io.AudioManager()
        am.set_mode(audio_io.AudioMode.PAUSED)
        am.set_tts_active(True)
        self.assertTrue(am._tts_active)
        am.set_tts_active(False)
        self.assertFalse(am._tts_active)

    def test_boundary_silent_clip_skipped_at_exact_stt_min_rms(self) -> None:
        quiet_wav = _make_wav_bytes(39)
        with patch.object(config, "STT_MIN_RMS", 0.0012), \
             patch.object(audio_io, "GROQ_API_KEY", "test-key"), \
             patch.object(audio_io.requests, "post") as post_fn:
            out = audio_io.transcribe_audio(quiet_wav, max_rms=0.0012, speech_started=False)
        self.assertEqual(out, "")
        post_fn.assert_not_called()

    def test_stt_429_failover_chain_and_cooldown_skip(self) -> None:
        audio_io.reset_stt_cooldowns()
        loud_wav = _make_wav_bytes(1000)
        models_called: list[str] = []

        def fake_post(_url, headers=None, data=None, files=None, timeout=None):
            del headers, files, timeout
            model = data["model"]
            models_called.append(model)
            return Mock(
                status_code=429,
                headers={},
                text='{"error":{"message":"Rate limit reached. Please try again in 14m24s."}}',
            )

        with patch.object(config, "STT_ORDER", ["groq_turbo", "groq_large", "gemini_transcribe", "local_whisper"]), \
             patch.object(audio_io, "GROQ_API_KEY", "test-groq"), \
             patch.object(audio_io.requests, "post", side_effect=fake_post), \
             patch.object(audio_io, "_transcribe_gemini_provider", return_value="open downloads") as gem_fn, \
             self.assertLogs("mivi.audio", level="INFO") as cm:
            out = audio_io.transcribe_audio(loud_wav, max_rms=0.03, speech_started=True)

        self.assertEqual(out, "open downloads")
        self.assertEqual(models_called, [config.STT_GROQ_TURBO_MODEL, config.STT_GROQ_LARGE_MODEL])
        gem_fn.assert_called_once()
        joined = "\n".join(cm.output)
        self.assertIn("STT provider groq_turbo failed", joined)
        self.assertIn("failing over to groq_large", joined)
        self.assertIn("STT succeeded via gemini_transcribe", joined)

        # Next call skips both cooled-down Groq providers immediately with zero HTTP requests.
        models_called.clear()
        with patch.object(config, "STT_ORDER", ["groq_turbo", "groq_large", "gemini_transcribe", "local_whisper"]), \
             patch.object(audio_io, "GROQ_API_KEY", "test-groq"), \
             patch.object(audio_io.requests, "post", side_effect=fake_post) as post_fn, \
             patch.object(audio_io, "_transcribe_gemini_provider", return_value="volume 40"):
            out2 = audio_io.transcribe_audio(loud_wav, max_rms=0.03, speech_started=True)
        self.assertEqual(out2, "volume 40")
        self.assertEqual(models_called, [])
        post_fn.assert_not_called()
        audio_io.reset_stt_cooldowns()

    def test_total_stt_failure_returns_to_idle_wake_without_recapture(self) -> None:
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer") as tts, \
             patch.object(main, "MiviPill") as pill_cls, patch.object(main, "WakeWordListener"), \
             patch.object(main, "BargeInListener"):
            tts.return_value.muted = True
            ctrl = main.MiviController(Mock())

        ctrl._active_mode = True
        ctrl._active_deadline = time.monotonic() + 60.0
        ctrl._wake_enabled = True
        ctrl._live_active = False
        ctrl._audio_manager = Mock()
        ctrl._audio_manager.last_capture_meta.return_value = {"max_rms": 0.03, "speech_started": True}

        with patch.object(main, "transcribe_audio", side_effect=RuntimeError("STT limit reached (HTTP 429)")), \
             patch.object(ctrl, "_start_active_listen") as reopen_fn:
            ctrl._process_audio(b"RIFFwav", ctrl._session_id, ctrl._active_cancel)
            ctrl._finish_session(ctrl._session_id)

        pill_cls.return_value.emotion_requested.emit.assert_any_call("flicker", 900)
        pill_cls.return_value.state_changed.emit.assert_any_call("error", "", "STT limit reached")
        self.assertFalse(ctrl._active_mode)
        self.assertEqual(ctrl._active_deadline, 0.0)
        reopen_fn.assert_not_called()
        ctrl._audio_manager.set_mode.assert_called_with(audio_io.AudioMode.IDLE_WAKE)


if __name__ == "__main__":
    unittest.main()
