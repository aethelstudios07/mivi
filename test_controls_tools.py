"""Offline checks for the control drawer, speech hints, and new desktop tools."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QApplication, QPushButton

import audio_io
import llm_router
import tools
from ui_pill import MiviPill


class ToolTests(unittest.TestCase):
    def test_list_and_organize_preview_then_apply(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(tools, "ALLOWED_DIRS", [Path(temp)]):
            root = Path(temp)
            (root / "photo.png").write_bytes(b"image")
            (root / "main.py").write_text("pass")
            (root / "readme.txt").write_text("hello")
            ok, listing = tools.list_folder(temp)
            self.assertTrue(ok)
            self.assertIn("photo.png", listing)
            self.assertTrue(tools.organize_folder(temp)[0])
            self.assertTrue((root / "photo.png").exists())
            self.assertFalse((root / "Images").exists())
            self.assertTrue(tools.organize_folder(temp, dry_run=False)[0])
            self.assertTrue((root / "Images" / "photo.png").exists())
            self.assertTrue((root / "Code" / "main.py").exists())
            self.assertTrue((root / "Documents" / "readme.txt").exists())

    def test_conflicts_and_outside_paths_are_preserved(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(tools, "ALLOWED_DIRS", [Path(temp)]):
            root = Path(temp)
            (root / "Images").mkdir()
            (root / "Images" / "a.png").write_bytes(b"old")
            (root / "a.png").write_bytes(b"new")
            self.assertTrue(tools.organize_folder(temp, False)[0])
            self.assertEqual((root / "Images" / "a.png").read_bytes(), b"old")
            self.assertEqual((root / "a.png").read_bytes(), b"new")
            self.assertFalse(tools.list_folder(str(root.parent))[0])

    def test_window_and_quit_dispatch(self):
        win = Mock()
        with patch.object(tools, "_find_matching_windows", return_value=[win]):
            self.assertTrue(tools.execute_action("window_action", {"name": "Chrome", "action": "minimize"})[0])
            win.minimize.assert_called_once()
            self.assertFalse(tools.window_action("Chrome", "close")[0])
        quit_callback = Mock()
        self.assertTrue(tools.execute_action("quit_assistant", {}, request_quit=quit_callback)[0])
        quit_callback.assert_called_once()

    def test_selected_provider_only(self):
        groq, gemini = Mock(return_value={"reply": "Groq", "actions": []}), Mock(return_value={"reply": "Gemini", "actions": []})
        with patch.object(llm_router, "PROVIDERS", (("Groq", "", groq), ("Gemini", "", gemini))):
            self.assertEqual(llm_router.route_command("hello", provider="Gemini")["reply"], "Gemini")
        groq.assert_not_called()
        gemini.assert_called_once()

    def test_quit_phrases_route_locally(self):
        for phrase in ("exit Mivi", "quit assistant", "please shut down Mivi"):
            result = llm_router.route_command(phrase)
            self.assertEqual(result["actions"], [{"tool": "quit_assistant", "args": {}}])
        self.assertNotEqual(llm_router.route_command("quit Chrome", provider="unknown")["actions"],
                            [{"tool": "quit_assistant", "args": {}}])

    def test_whisper_hint_and_preroll(self):
        response = Mock(status_code=200, text='{"text":"Open Chrome"}')
        response.json.return_value = {"text": "Open Chrome"}
        with patch.object(audio_io, "GROQ_API_KEY", "test-key"), patch.object(audio_io.requests, "post", return_value=response) as post:
            audio_io.transcribe_audio(b"wav")
        data = post.call_args.kwargs["data"]
        self.assertEqual(data["language"], "en")
        self.assertIn("Open Chrome", data["prompt"])
        listener = audio_io.WakeWordListener(None, None, None)
        listener.resume()
        listener._preroll.append(np.ones((1280, 1), dtype=np.int16))
        listener._last_frame_at = time.monotonic()
        self.assertEqual(listener.take_preroll().shape, (1280, 1))
        listener.pause()
        self.assertIsNone(listener.take_preroll())


class DrawerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_click_drawer_and_controls(self):
        pill = MiviPill(settings=Mock())
        voice, mute, provider, wake, listen = [], [], [], [], []
        pill.voice_engine_changed.connect(voice.append)
        pill.mute_toggled.connect(mute.append)
        pill.provider_changed.connect(provider.append)
        pill.wake_word_toggled.connect(wake.append)
        pill.listen_requested.connect(lambda: listen.append(True))
        try:
            point = pill.pos() + QPoint(pill.width() // 2, 20)
            pill._pointer_press(point)
            pill._pointer_release(point)
            pill._single_click_timer.stop()
            pill._on_single_click_timeout()
            pill._anim.setCurrentTime(pill._anim.duration())
            self.assertTrue(pill._drawer_open)
            pill._drawer_voice.setCurrentIndex(1)
            pill._drawer_mute.setChecked(True)
            pill._drawer_provider.setCurrentText("Gemini")
            pill._drawer_wake.setChecked(True)
            button = next(b for b in pill._drawer.findChildren(QPushButton) if b.text() == "Listen")
            button.click()
            self.assertEqual(voice, [True])
            self.assertEqual(mute, [True])
            self.assertEqual(provider, ["Gemini"])
            self.assertEqual(wake, [True])
            self.assertEqual(listen, [True])
            self.assertFalse(pill._drawer_open)
        finally:
            pill.hide_tray()
            pill.close()


if __name__ == "__main__":
    unittest.main()

