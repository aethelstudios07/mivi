"""Offline checks for fast routing and desktop integrations."""
import json
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import chrome_control
import config
import fast_router
import native_apps
import reminders
import tools


class FastDesktopTests(unittest.TestCase):
    def test_routes_and_aliases(self):
        cases = {
            "Open grow": ("open_app", {"name": "chrome"}),
            "switch to anti gravity": ("switch_app", {"name": "antigravity"}),
            "snap right code ex": ("snap_window", {"name": "codex", "side": "right"}),
            "minimize Notepad": ("window_action", {"name": "notepad", "action": "minimize"}),
            "close YouTube": ("chrome_tab_action", {"action": "close", "target": "youtube"}),
            "previous tab": ("chrome_tab_action", {"action": "prev"}),
            "scroll down": ("scroll", {"direction": "down"}),
            "select all": ("press_key", {"key": "ctrl+a"}),
            "pause": ("media_control", {"action": "pause"}),
            "volume 35": ("set_volume", {"level": 35}),
            "launch coding workspace": ("launch_workspace", {"name": "coding"}),
            "morning brief": ("morning_brief", {}),
            "open video 2": ("open_youtube_item", {"index": 2}),
        }
        with patch.dict(config.PLUGINS, {"personal": True}, clear=False):
            for phrase, (tool, args) in cases.items():
                with self.subTest(phrase):
                    self.assertEqual(fast_router.route_fast(phrase)["actions"], [{"tool": tool, "args": args}])
            self.assertIsNone(fast_router.route_fast("open Chrome and write an email"))
            self.assertIsNone(fast_router.route_fast("volume 999"))

    def test_native_before_web_fallback(self):
        with patch.object(native_apps, "find_native_app", return_value="native.lnk"), \
             patch.object(tools.os, "startfile") as start, patch.object(tools, "open_url") as web:
            self.assertTrue(tools.open_app("chatgpt")[0])
            start.assert_called_once_with("native.lnk")
            web.assert_not_called()
        with patch.object(native_apps, "find_native_app", return_value=None), \
             patch.object(tools, "open_url", return_value=(True, "web")) as web:
            self.assertEqual(tools.open_app("gemini"), (True, "web"))
            web.assert_called_once()

    def test_snap_and_workspace(self):
        window = Mock()
        with patch.object(tools, "_find_matching_windows", return_value=[window]), \
             patch.object(tools, "_force_foreground") as focus, patch.object(tools.pyautogui, "hotkey") as keys:
            self.assertTrue(tools.snap_window("chrome", "left")[0])
            focus.assert_called_once_with(window)
            keys.assert_called_once_with("win", "left")
        coding_ws = {"coding": (("antigravity", "left"), ("chrome", "right"), ("spotify", None))}
        with patch.object(tools, "WORKSPACES", coding_ws), \
             patch.object(tools, "open_app", return_value=(True, "ok")) as launch, \
             patch.object(tools, "_find_matching_windows", return_value=[window]), \
             patch.object(tools, "snap_window", return_value=(True, "ok")) as snap:
            self.assertTrue(tools.launch_workspace("coding")[0])
            self.assertEqual(launch.call_count, 3)
            self.assertEqual(snap.call_count, 2)

    def test_reminder_persistence_and_delivery(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reminders.json"
            store = reminders.ReminderStore(path)
            item = store.add("Check build", 10)
            self.assertEqual(store.pending()[0]["text"], "Check build")
            item["due"] = time.time() - 1
            path.write_text(json.dumps([item]), encoding="utf-8")
            delivered = threading.Event()
            store.start(lambda text: delivered.set())
            try:
                self.assertTrue(delivered.wait(3))
                deadline = time.monotonic() + 3
                while store.pending() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(store.pending(), [])
            finally:
                store.stop()
                store._thread.join(3)

    def test_brief_counts_entries_in_daily_note(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / f"{datetime.now():%Y-%m-%d}.md").write_text(
                "# Notes\n\n## 10:30\nFirst\n\n## 11:20 — Build\nSecond", encoding="utf-8")
            with patch.object(tools, "NOTES_DIR", root), patch.object(reminders.store, "pending", return_value=[]), \
                 patch.object(tools.psutil, "sensors_battery", return_value=None):
                self.assertIn("2 notes today", tools.morning_brief()[1])

    def test_debug_title_ambiguity_and_disabled_endpoint(self):
        with patch.object(chrome_control, "tabs", return_value=[{"title": "YouTube A"}, {"title": "YouTube B"}]):
            with self.assertRaises(ValueError):
                chrome_control._match_title("YouTube")
        with patch.object(chrome_control, "CHROME_DEBUG_ENABLED", False):
            with self.assertRaises(RuntimeError):
                chrome_control.tabs()


if __name__ == "__main__":
    unittest.main()
