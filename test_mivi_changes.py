"""Offline checks for speech routing and the floating pill."""
import os
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtWidgets import QApplication

import audio_io
import llm_router
from ui_pill import IDLE_HEIGHT, IDLE_WIDTH, MiviPill, SHADOW_MARGIN


class AudioTests(unittest.TestCase):
    def test_transcription_uses_english(self):
        response = Mock(status_code=200, text='{"text":" open Chrome "}')
        response.json.return_value = {"text": " open Chrome "}
        with patch.object(audio_io, "GROQ_API_KEY", "test-key"), patch.object(
            audio_io.requests, "post", return_value=response
        ) as post:
            self.assertEqual(audio_io.transcribe_audio(b"wav"), "open Chrome")
            self.assertEqual(post.call_args.kwargs["data"]["language"], "en")

    def test_recording_tail(self):
        recorder = audio_io.AudioRecorder()
        recorder._recording = True
        recorder._start_time = time.monotonic() - 1
        recorder._chunks = [np.zeros((1600, 1), dtype=np.int16)]
        with patch.object(audio_io.time, "sleep") as sleep:
            self.assertTrue(recorder.stop().startswith(b"RIFF"))
            sleep.assert_called_once_with(0.2)

    def test_tts_defaults_to_edge_and_opt_in_falls_back(self):
        player = audio_io.TTSPlayer()
        player.use_elevenlabs = False
        with patch.object(
            player, "_synthesize_elevenlabs"
        ) as eleven, patch.object(player, "_synthesize_edge_tts", return_value=b"mp3") as edge, patch.object(
            player, "_play_mp3"
        ) as play:
            player.speak("Hello")
            eleven.assert_not_called()
            edge.assert_called_once()
            play.assert_called_once_with(b"mp3", None)
        player.use_elevenlabs = True
        with patch.object(
            player, "_synthesize_elevenlabs", return_value=None
        ) as eleven, patch.object(player, "_synthesize_edge_tts", return_value=b"mp3") as edge, patch.object(
            player, "_play_mp3"
        ):
            player.speak("Hello")
            eleven.assert_called_once()
            edge.assert_called_once()


class RouterTests(unittest.TestCase):
    def test_failover_order_and_success(self):
        calls = []
        def failure(name):
            def call(*args):
                calls.append(name)
                raise RuntimeError("HTTP 404")
            return call
        def success(*args):
            calls.append("Gemini")
            return {"reply": "Done", "actions": []}
        providers = tuple((name, "", failure(name)) for name in ("Groq", "OpenRouter", "NVIDIA NIM"))
        self.assertEqual([p[0] for p in llm_router.PROVIDERS],
                         ["Groq", "OpenRouter", "NVIDIA NIM", "Gemini"])
        with patch.object(llm_router, "PROVIDERS", providers + (("Gemini", "", success),)):
            self.assertEqual(llm_router.route_command("hello")["reply"], "Done")
        self.assertEqual(calls, ["Groq", "OpenRouter", "NVIDIA NIM", "Gemini"])


class PillTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_expand_preserves_position_and_reset(self):
        pill = MiviPill(settings=Mock())
        pill.hide_tray()
        pill._center_x = 420
        pill._top_y = 100
        pill._apply_geometry()
        for state, user, status in (("listening", "", ""), ("thinking", "hello", "Thinking..."),
                                    ("speaking", "hello", "Opening Chrome..."), ("idle", "", "")):
            pill._apply_state(state, user, status)
            pill._anim.setCurrentTime(pill._anim.duration())
            self.app.processEvents()
            self.assertLessEqual(abs(pill.geometry().center().x() - 420), 1)
            self.assertEqual(pill.y() + SHADOW_MARGIN, 100)
            pill.grab()
        self.assertEqual(pill._size, (IDLE_WIDTH, IDLE_HEIGHT))
        pill._start_blink()
        pill.grab()
        pill.reset_position()
        pill.close()


if __name__ == "__main__":
    unittest.main()

