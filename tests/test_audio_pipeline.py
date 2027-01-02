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

import mivi.audio.audio_io as audio_io
import mivi.core.config as config
import mivi.core.logger_setup as logger_setup
import mivi.app as main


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

                # Adaptive ambient floor scales freely without the old rigid 0.0060 cap.
                adapted = audio_io.set_ambient_rms(0.01)
                self.assertAlmostEqual(adapted, 0.025, places=4)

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

    def test_wake_trigger_clears_stale_events_resets_oww_and_enters_capturing(self) -> None:
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer") as tts, \
             patch.object(main, "MiviPill"), patch.object(main, "WakeWordListener"), \
             patch.object(main, "BargeInListener"):
            tts.return_value.muted = True
            ctrl = main.MiviController(Mock())

        gate = Mock()
        gate.reset = Mock()
        gate.is_speech.return_value = (False, 0.0)
        am = audio_io.AudioManager(speech_gate=gate)
        # Pollute stale abort/commit events, wake buffer, wake queue, and diagnostics.
        am._force_abort.set()
        am._force_commit.set()
        am._wake_buf = np.full((640,), 500, dtype=np.int16)
        am._wake_queue.put_nowait(np.full((1280,), 500, dtype=np.int16))
        am._cap_frame_count = 42
        am._cap_speech_started = True
        am.set_mode(audio_io.AudioMode.IDLE_WAKE)
        # Re-set stale events & queued frame right before wake fires.
        am._force_abort.set()
        am._force_commit.set()
        am._wake_buf = np.full((640,), 500, dtype=np.int16)
        am._wake_queue.put_nowait(np.full((1280,), 500, dtype=np.int16))

        dispatched = threading.Event()
        entered = threading.Event()

        def trigger_handler(phrase: str, score: float) -> None:
            self.assertEqual(phrase, "hey jarvis")
            self.assertGreater(score, 0.5)
            dispatched.set()
            ctrl.start_active_listen(source="wake_word", reset_timer=True)
            # Wait briefly for _begin_listening daemon thread to switch AudioManager mode.
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not am.is_capturing:
                time.sleep(0.01)
            entered.set()

        am._wake_phrase = "hey jarvis"
        am.configure_wake(None, None, None, on_wake_trigger=trigger_handler)
        ctrl._audio_manager = am
        ctrl._wake_enabled = True

        fake_oww = Mock()
        fake_oww.predict.return_value = {"hey_jarvis": 0.92}
        fake_frame = np.full((1280,), 1000, dtype=np.int16)

        with self.assertLogs("mivi", level="INFO") as cm:
            fired = am._handle_wake_prediction(fake_oww, fake_frame, threshold=0.5, now=100.0)
            self.assertTrue(fired)
            self.assertTrue(dispatched.wait(2.0))
            self.assertTrue(entered.wait(2.0))
            # Let _begin_listening finish signaling pill state cleanly.
            ctrl._recording_ready.wait(timeout=2.0)

        fake_oww.reset.assert_called_once()
        self.assertEqual(am._wake_buf.size, 0)
        self.assertTrue(am._wake_queue.empty())
        self.assertFalse(am._force_abort.is_set())
        self.assertFalse(am._force_commit.is_set())
        self.assertTrue(ctrl._active_mode)
        self.assertFalse(ctrl._sleep_after_this_turn)
        self.assertEqual(am.mode, audio_io.AudioMode.CAPTURING)
        joined = "\n".join(cm.output)
        self.assertIn("[WAKE] Detected 'hey jarvis' (score=0.92)", joined)
        self.assertIn("[WAKE] start_active_listen(source=wake_word) | flushed_preroll=True settle_ms=250 active=True", joined)
        am.abort_capture()

    def test_wake_flushes_preroll_and_settle_tail_without_premature_submit(self) -> None:
        old_ambient = audio_io.get_ambient_rms()
        clock = [200.0]
        try:
            audio_io.set_ambient_rms(0.0002)
            fake_vad = Mock()
            fake_vad.probability.return_value = 0.95
            gate = audio_io.SpeechGate(vad=fake_vad, threshold=0.55)
            am = audio_io.AudioManager(speech_gate=gate)

            # Seed pre-roll with loud residual "jarvis" audio.
            loud_tail = np.full((512, 1), 4000, dtype=np.int16)
            for _ in range(10):
                am._preroll.append(loud_tail)
                am._preroll_samples += loud_tail.size

            with patch.object(audio_io.time, "monotonic", side_effect=lambda: clock[0]), \
                 patch.object(config, "NO_SPEECH_TIMEOUT_SECONDS", 6.0), \
                 patch.object(config, "MAX_LISTEN_SECONDS", 12.0), \
                 patch.object(config, "VAD_SILENCE_STOP_SECONDS", 1.1):
                am.set_mode(
                    audio_io.AudioMode.CAPTURING,
                    active_wait=True,
                    flush_preroll=True,
                    settle_ms=250,
                )
                self.assertEqual(len(am._preroll), 0)
                self.assertEqual(am._preroll_samples, 0)

                # Loud residual frames during the first 250ms MUST be discarded.
                for t in (200.03, 200.10, 200.20, 200.24):
                    clock[0] = t
                    am._on_audio(loud_tail, 512, None, None)

                fake_vad.probability.assert_not_called()
                diag = am.capture_diagnostics()
                self.assertEqual(diag["frames"], 0)
                self.assertEqual(diag["vad_chunks"], 0)
                self.assertFalse(diag["speech_started"])
                self.assertEqual(len(am._preroll), 0)

                # At t=206.20 (6.20s after wake start, but only 5.95s post-settle), timeout must NOT fire yet.
                clock[0] = 206.20
                cancel = threading.Event()
                timer = threading.Timer(0.06, cancel.set)
                timer.start()
                try:
                    self.assertFalse(am.wait_for_silence(cancel, start_timeout=60.0))
                finally:
                    timer.cancel()
                self.assertEqual(am.last_exit_reason(), "cancel_event")

                # At t=206.30 (6.05s post-settle), no_speech_timeout fires cleanly.
                clock[0] = 206.30
                self.assertFalse(am.wait_for_silence(threading.Event(), start_timeout=60.0))
                self.assertEqual(am.last_exit_reason(), "no_speech_timeout")
        finally:
            audio_io.set_ambient_rms(old_ambient)

    def test_wake_speech_after_1_5s_captures_and_auto_submits_after_silence(self) -> None:
        old_ambient = audio_io.get_ambient_rms()
        clock = [300.0]
        try:
            audio_io.set_ambient_rms(0.0002)
            fake_vad = Mock()
            gate = audio_io.SpeechGate(vad=fake_vad, threshold=0.55)
            am = audio_io.AudioManager(speech_gate=gate)

            with patch.object(audio_io.time, "monotonic", side_effect=lambda: clock[0]), \
                 patch.object(config, "NO_SPEECH_TIMEOUT_SECONDS", 6.0), \
                 patch.object(config, "MAX_LISTEN_SECONDS", 12.0), \
                 patch.object(config, "VAD_SILENCE_STOP_SECONDS", 1.1):
                am.set_mode(
                    audio_io.AudioMode.CAPTURING,
                    active_wait=True,
                    flush_preroll=True,
                    settle_ms=250,
                )
                # First 200ms loud wake tail ignored.
                tail = np.full((512, 1), 3500, dtype=np.int16)
                clock[0] = 300.10
                am._on_audio(tail, 512, None, None)
                self.assertFalse(am.has_speech)

                # User begins speaking 1.5s after "hey jarvis".
                fake_vad.probability.return_value = 0.93
                voice = np.full((512, 1), 300, dtype=np.int16)
                for i in range(10):
                    clock[0] = 301.50 + i * 0.032
                    am._on_audio(voice, 512, None, None)
                self.assertTrue(am.has_speech)
                self.assertTrue(am.has_captured_audio())

                # 1.15s of trailing silence triggers clean silence_auto_submit.
                fake_vad.probability.return_value = 0.05
                quiet = np.full((512, 1), 10, dtype=np.int16)
                clock[0] = 302.95
                am._on_audio(quiet, 512, None, None)
                self.assertTrue(am.wait_for_silence(threading.Event(), start_timeout=60.0))
                self.assertEqual(am.last_exit_reason(), "silence_auto_submit")

                with patch.object(audio_io.time, "sleep"):
                    wav = am.stop_capture()
                self.assertIsNotNone(wav)
                self.assertTrue(wav.startswith(b"RIFF"))
        finally:
            audio_io.set_ambient_rms(old_ambient)

    def test_double_wake_within_cooldown_ignored_and_does_not_abort_capture(self) -> None:
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer") as tts, \
             patch.object(main, "MiviPill"), patch.object(main, "WakeWordListener"), \
             patch.object(main, "BargeInListener"):
            tts.return_value.muted = True
            ctrl = main.MiviController(Mock())

        gate = Mock()
        gate.reset = Mock()
        gate.is_speech.return_value = (False, 0.0)
        am = audio_io.AudioManager(speech_gate=gate)
        am._wake_phrase = "hey jarvis"
        trigger_calls: list[tuple[str, float]] = []
        am.configure_wake(None, None, None, on_wake_trigger=lambda p, s: trigger_calls.append((p, s)))
        am.set_mode(audio_io.AudioMode.IDLE_WAKE)
        ctrl._audio_manager = am
        ctrl._wake_enabled = True

        fake_oww = Mock()
        fake_oww.predict.return_value = {"hey_jarvis": 0.90}
        frame = np.full((1280,), 1000, dtype=np.int16)

        # First wake fires; controller starts active listen.
        self.assertTrue(am._handle_wake_prediction(fake_oww, frame, threshold=0.5, now=500.0))
        self.assertTrue(ctrl.start_active_listen(source="wake_word", reset_timer=True))
        ctrl._recording_ready.wait(timeout=2.0)
        first_sid = ctrl._session_id
        self.assertEqual(am.mode, audio_io.AudioMode.CAPTURING)
        self.assertTrue(ctrl._active_mode)

        # Second wake inside cooldown is ignored at both AudioManager and MiviController layers.
        self.assertFalse(am._handle_wake_prediction(fake_oww, frame, threshold=0.5, now=500.8))
        self.assertFalse(ctrl.start_active_listen(source="wake_word", reset_timer=True))

        # Active capture MUST remain uninterrupted with the exact same session_id.
        self.assertEqual(ctrl._session_id, first_sid)
        self.assertEqual(am.mode, audio_io.AudioMode.CAPTURING)
        self.assertTrue(ctrl._active_mode)
        self.assertFalse(am._force_abort.is_set())
        am.abort_capture()


class TtsLowLatencyTests(unittest.TestCase):
    def setUp(self) -> None:
        audio_io.clear_tts_cache(remove_disk=False)
        audio_io.reset_tts_circuit_breaker()

    def tearDown(self) -> None:
        audio_io.clear_tts_cache(remove_disk=False)
        audio_io.reset_tts_circuit_breaker()

    def test_defaults_edge_tts_skips_elevenlabs_even_with_key(self) -> None:
        import yaml

        self.assertEqual(config.DEFAULT_CONFIG["audio"]["tts_provider"], "edge_tts")
        self.assertTrue(config.DEFAULT_CONFIG["audio"]["tts_cache_enabled"])
        self.assertEqual(config.DEFAULT_CONFIG["audio"]["tts_cache_max_files"], 250)
        example = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))
        self.assertEqual(example["audio"]["tts_provider"], "edge_tts")
        self.assertTrue(example["audio"]["tts_cache_enabled"])
        self.assertEqual(example["audio"]["tts_cache_max_files"], 250)
        self.assertEqual(example["audio"]["piper_model"], "models/piper/en_US-amy-medium.onnx")

        with patch.object(config, "TTS_PROVIDER", "edge_tts"):
            player = audio_io.TTSPlayer()
        with patch.object(audio_io, "ELEVENLABS_API_KEY", "test-el-key"), \
             patch.object(audio_io.requests, "post") as post_fn, \
             patch.object(player, "_synthesize_edge_tts", return_value=b"ID3mp3") as edge_fn, \
             patch.object(player, "_play_mp3"):
            player.speak("Hello there.")
        post_fn.assert_not_called()
        edge_fn.assert_called_once()

    def test_short_phrase_hits_ram_and_disk_tts_cache_on_second_call(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp) / "tts_cache"
            with patch.object(config, "TTS_PROVIDER", "edge_tts"), \
                 patch.object(config, "ROUTINE_CONFIRMATIONS_SILENT", False), \
                 patch.object(config, "TTS_CACHE_ENABLED", True), \
                 patch.object(config, "TTS_CACHE_DIR", cache_dir):
                player = audio_io.TTSPlayer()
                with patch.object(player, "_synthesize_edge_tts", return_value=b"FAKE_MP3_BYTES") as edge_fn, \
                     patch.object(player, "_play_mp3") as play_fn, \
                     self.assertLogs("mivi.audio", level="INFO") as cm:
                    player.speak("Done.")
                    player.speak("done.")  # Case-insensitive normalized cache hit (RAM LRU).
                self.assertEqual(edge_fn.call_count, 1)
                self.assertEqual(play_fn.call_count, 2)
                self.assertIn("cache_hit=True", "\n".join(cm.output))

                # Evict RAM cache and confirm disk cache still serves without calling edge_tts.
                audio_io.clear_tts_cache(remove_disk=False)
                self.assertTrue(any(cache_dir.glob("*.mp3")))
                with patch.object(player, "_synthesize_edge_tts", return_value=b"SHOULD_NOT_CALL") as edge_fn2, \
                     patch.object(player, "_play_mp3") as play_fn2:
                    player.speak("Done.")
                edge_fn2.assert_not_called()
                play_fn2.assert_called_once_with(b"FAKE_MP3_BYTES", None, on_start=None)

    def test_multi_sentence_pipelining_plays_sentence_1_before_sentence_2_finishes(self) -> None:
        parts = audio_io.split_tts_sentences("First sentence. Second sentence!")
        self.assertEqual(parts, ["First sentence.", "Second sentence!"])

        sent1_playing = threading.Event()
        release_sent2 = threading.Event()
        order: list[str] = []

        with patch.object(config, "TTS_PROVIDER", "edge_tts"), \
             patch.object(config, "TTS_CACHE_ENABLED", False):
            player = audio_io.TTSPlayer()

        def fake_synth(text: str, _cancel=None, **_kw):
            if text.startswith("First"):
                order.append("synth1")
                return b"MP3_1", "mp3", "edge_tts", False
            order.append("synth2_start")
            self.assertTrue(release_sent2.wait(timeout=2.0), "Sentence 1 never started before sentence 2 blocked")
            order.append("synth2_end")
            return b"MP3_2", "mp3", "edge_tts", False

        def fake_play(data: bytes, _cancel=None, on_start=None):
            del on_start
            if data == b"MP3_1":
                order.append("play1")
                sent1_playing.set()
                release_sent2.set()
            else:
                order.append("play2")

        with patch.object(player, "_synthesize_cached", side_effect=fake_synth), \
             patch.object(player, "_play_mp3", side_effect=fake_play):
            player.speak("First sentence. Second sentence!")

        self.assertTrue(sent1_playing.is_set())
        self.assertLess(order.index("play1"), order.index("synth2_end"))
        self.assertLess(order.index("synth2_end"), order.index("play2"))

    def test_piper_local_falls_back_cleanly_to_edge_tts_when_missing(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            fake_model = Path(tmp) / "en_US-amy-medium.onnx"
            fake_model.write_bytes(b"fake-onnx")
            with patch.object(config, "TTS_PROVIDER", "piper_local"), \
                 patch.object(config, "PIPER_MODEL", str(fake_model)), \
                 patch.object(config, "TTS_CACHE_ENABLED", False):
                player = audio_io.TTSPlayer()
                with patch("mivi.audio.audio_io.importlib.import_module", side_effect=ImportError("No module named 'piper'")), \
                     patch.object(player, "_synthesize_edge_tts", return_value=b"EDGE_FALLBACK") as edge_fn, \
                     patch.object(player, "_play_mp3") as play_fn, \
                     self.assertLogs("mivi.audio", level="WARNING") as cm:
                    player.speak("Hello one.")
                    player.speak("Hello two.")
                self.assertEqual(edge_fn.call_count, 2)
                self.assertEqual(play_fn.call_count, 2)
                # Logged once per session.
                self.assertEqual(sum("piper_local unavailable" in line for line in cm.output), 1)


if __name__ == "__main__":
    unittest.main()
