"""Offline wake capture and screenshot tool regression tests."""
import io
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image
import soundfile as sf

import audio_io
import llm_router
import main
import tools


class WakeTests(unittest.TestCase):
    def test_wake_session_routes_without_wake_phrase(self):
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer"), patch.object(main, "MiviPill"), patch.object(main, "WakeWordListener"), patch.object(main, "WAKEWORD_ENABLED", True):
            controller = main.MiviController(Mock())
        token = controller._on_wake_detect()
        self.assertIsNotNone(token)
        self.assertIsNone(controller._on_wake_detect())
        with patch.object(main, "transcribe_audio", return_value="Hey Jarvis, open Chrome"), patch.object(main, "route_command") as route, patch.object(main, "execute_action", return_value=(True, "Opened")) as execute:
            controller._process_audio(b"wav", *token, "hey jarvis")
        route.assert_not_called()
        self.assertEqual(execute.call_args.args[:2], ("open_app", {"name": "chrome"}))
        controller._finish_session(token[0])
        controller._wake.resume.assert_called_once()

    def test_capture_stops_after_speech_and_silence(self):
        silence = np.zeros((1280, 1), dtype=np.int16)
        speech = np.full((1280, 1), 2000, dtype=np.int16)
        capture = audio_io.WakeCapture(silence)
        self.assertFalse(capture.feed(speech))
        for _ in range(18):
            self.assertFalse(capture.feed(silence))
        self.assertTrue(capture.feed(silence))
        wav = capture.wav_bytes()
        data, rate = sf.read(io.BytesIO(wav))
        self.assertEqual(rate, 16000)
        self.assertEqual(len(data), 21 * 1280)

    def test_no_speech_times_out(self):
        silence = np.zeros((1280, 1), dtype=np.int16)
        capture = audio_io.WakeCapture(silence)
        for _ in range(62):
            self.assertFalse(capture.feed(silence))
        self.assertTrue(capture.feed(silence))
        self.assertIsNone(capture.wav_bytes())

    def test_listener_closes_stream_before_delivering(self):
        silence = np.zeros((1280, 1), dtype=np.int16)
        speech = np.full((1280, 1), 2000, dtype=np.int16)
        stream = Mock()
        stream.read.side_effect = [(frame, False) for frame in [silence, speech] + [silence] * 19]
        model = Mock()
        model.predict.return_value = {"hey_jarvis": 0.8}
        delivered = threading.Event()
        results = []
        def complete(token, wav, phrase):
            results.append((token, wav, phrase, stream.close.called))
            delivered.set()
        listener = audio_io.WakeWordListener(lambda: "token", complete, lambda exc: delivered.set())
        paths = (Path("hey_jarvis_v0.1.onnx"), Path("mel.onnx"), Path("embed.onnx"))
        with patch("openwakeword.Model", return_value=model), patch("wake_models.prepare_wake_models", return_value=paths), patch.object(audio_io.sd, "InputStream", return_value=stream):
            listener.start()
            listener.resume()
            try:
                self.assertTrue(delivered.wait(5))
            finally:
                listener.stop()
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0][0], "token")
        self.assertTrue(results[0][1].startswith(b"RIFF"))
        self.assertEqual(results[0][2:], ("hey jarvis", True))

    def test_pause_invalidates_old_stream(self):
        listener = audio_io.WakeWordListener(None, None, None)
        listener.resume()
        generation = listener._generation
        listener.pause()
        listener.resume()
        self.assertFalse(listener._is_current(generation))
        self.assertTrue(listener._is_current(listener._generation))


class ScreenshotTests(unittest.TestCase):
    def test_full_capture_saves_and_copies(self):
        image = Image.new("RGB", (8, 8), "white")
        with tempfile.TemporaryDirectory() as folder, patch.object(tools, "NOTES_DIR", Path(folder)), patch.object(tools, "_capture_screen_image", return_value=image) as grab, patch("pyperclipimg.copy") as copy:
            ok, status = tools.take_screenshot()
            self.assertTrue(ok, status)
            self.assertEqual(len(list((Path(folder) / "screenshots").glob("*.png"))), 1)
            grab.assert_called_once_with("full")
            copy.assert_called_once_with(image)

    def test_active_window_and_invalid_mode(self):
        image = Image.new("RGB", (8, 8))
        with patch.object(tools, "_capture_screen_image", return_value=image) as grab, patch("pyperclipimg.copy"):
            self.assertTrue(tools.take_screenshot("active", False)[0])
            grab.assert_called_once_with("active")
        self.assertFalse(tools.take_screenshot("other")[0])

    def test_paste_captures_before_switch_and_aborts_on_failure(self):
        calls = []
        with patch.object(tools, "take_screenshot", side_effect=lambda **kw: (calls.append(("capture", kw)) or (True, ""))), patch.object(tools, "switch_app", side_effect=lambda app: (calls.append(("switch", app)) or (True, ""))), patch.object(tools.time, "sleep"), patch.object(tools.pyautogui, "hotkey", side_effect=lambda *keys: calls.append(("paste", keys))), patch.object(tools.pyautogui, "press", side_effect=lambda key: calls.append(("press", key))):
            self.assertTrue(tools.paste_screenshot("ChatGPT", "active", True)[0])
        self.assertEqual([c[0] for c in calls], ["capture", "switch", "paste", "press"])
        with patch.object(tools, "take_screenshot", return_value=(True, "")), patch.object(tools, "switch_app", return_value=(False, "missing")), patch.object(tools.pyautogui, "hotkey") as paste:
            self.assertFalse(tools.paste_screenshot("missing")[0])
            paste.assert_not_called()

    def test_tools_survive_router_validation(self):
        result = llm_router._normalize_result({"reply": "Done", "actions": [
            {"tool": "take_screenshot", "args": {"mode": "full"}},
            {"tool": "paste_screenshot", "args": {"mode": "active"}}]})
        self.assertEqual(len(result["actions"]), 2)


if __name__ == "__main__":
    unittest.main()

