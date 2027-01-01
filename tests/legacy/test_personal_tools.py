"""Offline tests for personal logs, routines, and alerts."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import battery_watcher
import config
import fast_router
import llm_router
import main
import tools


class PersonalToolsTests(unittest.TestCase):
    def test_logs_and_lists(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.multiple(tools, NOTES_DIR=root, JOURNAL_DIR=root / "journal", LISTS_DIR=root / "lists"):
                tools.log_journal("A good day")
                tools.log_workout("3 sets of 8")
                tools.log_expense("12.30", "Coffee")
                tools.log_expense("2.70", "Tea", "drinks")
                tools.add_to_list("reading", "A book")
                self.assertIn("15.00", tools.expense_summary()[1])
                self.assertIn("- [ ] A book", tools.read_list("reading")[1])
                self.assertIn("3 sets of 8", (root / "fitness.md").read_text(encoding="utf-8"))
                self.assertEqual(len(list((root / "journal").glob("*.md"))), 1)
                with self.assertRaises(ValueError):
                    tools.add_to_list("../escape", "no")
                for invalid in ("NaN", "-1", "1.001"):
                    with self.assertRaises(ValueError):
                        tools.log_expense(invalid, "bad")

    def test_fast_triggers_preserve_entry_case(self):
        cases = {
            "Journal entry Felt Good": ("log_journal", {"text": "Felt Good"}),
            "Log workout 3 sets of 8": ("log_workout", {"entry": "3 sets of 8"}),
            "Log expense 45.50 for Coffee": ("log_expense", {"amount": "45.50", "item": "Coffee"}),
            "Add Dune to reading": ("add_to_list", {"list_name": "reading", "item": "Dune"}),
            "Night mode": ("night_mode", {}),
            "Start bansuri practice": ("start_bansuri_practice", {"minutes": 30}),
            "Translate this": ("explain_or_translate_selected", {"mode": "translate"}),
        }
        with patch.dict(config.PLUGINS, {"personal": True}, clear=False):
            for phrase, (tool, args) in cases.items():
                with self.subTest(phrase):
                    self.assertEqual(fast_router.route_fast(phrase)["actions"], [{"tool": tool, "args": args}])
            self.assertEqual(fast_router.route_fast("journal entry")["capture"], "journal")

    def test_battery_alert_once_until_recharged(self):
        notify = Mock()
        watcher = battery_watcher.BatteryWatcher(notify)
        with patch.object(battery_watcher.psutil, "sensors_battery") as battery:
            battery.return_value = SimpleNamespace(percent=19, power_plugged=False)
            watcher.check()
            watcher.check()
            notify.assert_called_once_with(19)
            battery.return_value = SimpleNamespace(percent=19, power_plugged=True)
            watcher.check()
            battery.return_value = SimpleNamespace(percent=18, power_plugged=False)
            watcher.check()
            self.assertEqual(notify.call_count, 2)

    def test_practice_uses_nonblocking_timer(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(tools, "NOTES_DIR", Path(directory)), \
             patch("practice_audio.start_drone", return_value=False), patch("practice_audio.stop_drone"), \
             patch.object(tools, "set_timer", return_value=(True, "ok")) as timer:
            self.assertTrue(tools.start_bansuri_practice(15)[0])
            self.assertIn("15 minutes", (Path(directory) / "bansuri.md").read_text(encoding="utf-8"))
            self.assertFalse(tools.start_bansuri_practice(15)[0])
            timer.call_args.args[2]("Bansuri practice")
            self.assertFalse(tools._bansuri_active)

    def test_night_sleep_requires_confirmation(self):
        with patch.object(tools, "set_brightness") as brightness, patch.object(tools, "media_control") as media:
            self.assertFalse(tools.night_mode(sleep=True, confirm=lambda *_: False)[0])
            brightness.assert_not_called()
            media.assert_not_called()

    def test_journal_prompt_captures_next_utterance(self):
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer"), \
             patch.object(main, "MiviPill"), patch.object(main, "WakeWordListener"):
            controller = main.MiviController(Mock())
        with patch.dict(config.PLUGINS, {"personal": True}, clear=False), \
             patch.object(main, "transcribe_audio", side_effect=["journal entry", "A calm morning"]), \
             patch.object(main, "execute_action", return_value=(True, "Saved")) as execute, \
             patch.object(main, "route_command") as llm, patch.object(controller, "_start_tap_listen"):
            controller._process_audio(b"wav", 0, controller._active_cancel)
            self.assertEqual(controller._journal_pending, "armed")
            controller._finish_session(0)
            controller._start_journal_listen()
            self.assertEqual(controller._journal_pending, "recording")
            controller._process_audio(b"wav", 0, controller._active_cancel)
            self.assertEqual(execute.call_args.args[:2], ("log_journal", {"text": "A calm morning"}))
            llm.assert_not_called()

    def test_text_helper_copies_full_result_and_returns_summary(self):
        user32 = SimpleNamespace(GetClipboardSequenceNumber=Mock(side_effect=[1, 2]))
        display = Mock()
        assist = Mock(return_value={"text": "Full translation", "summary": "A short summary."})
        with patch.object(tools.ctypes, "windll", SimpleNamespace(user32=user32)), \
             patch.object(tools.pyautogui, "hotkey"), patch.object(tools.time, "sleep"), \
             patch.object(tools.pyperclip, "paste", return_value="Selected"), \
             patch.object(tools.pyperclip, "copy") as copy:
            self.assertEqual(tools.explain_or_translate_selected("translate", assist, display),
                             (True, "A short summary."))
            copy.assert_called_once_with("Full translation")
            display.assert_called_once_with("Full translation")
        caller = Mock(return_value={"reply": "Summary", "result_text": "Full text", "actions": []})
        with patch.object(llm_router, "PROVIDERS", (("Groq", "", caller),)):
            self.assertEqual(llm_router.assist_text("Input"), {"text": "Full text", "summary": "Summary"})


if __name__ == "__main__":
    unittest.main()
