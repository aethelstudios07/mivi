"""Offline regression tests for safety extraction, expanded confirmations, tab matching, untrusted isolation, bridge pairing, LLM reuse, and wake bloat."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class SafetyModuleExtractionTests(unittest.TestCase):
    def test_safety_module_exports_moved_confirmation_rules_with_parity(self) -> None:
        import safety
        import main
        import tools
        import uia_tools

        self.assertIs(tools.UNTRUSTED_TOOLS, safety.UNTRUSTED_TOOLS)
        self.assertIs(tools.SENSITIVE_WRITE_TOOLS, safety.SENSITIVE_WRITE_TOOLS)
        self.assertIs(tools._requires_untrusted_confirmation, safety.requires_untrusted_confirmation)
        self.assertTrue(safety.is_risky_target("Delete file"))
        self.assertFalse(safety.is_risky_target("Save draft"))
        self.assertEqual(uia_tools.is_risky_target("Confirm payment"), safety.is_risky_target("Confirm payment"))
        self.assertEqual(
            safety.requires_pending_confirmation("trash_file", {"path": "a.txt"}, True),
            (True, "untrusted_content"),
        )
        self.assertEqual(
            safety.requires_pending_confirmation("windows_setting", {"action": "restart"}, False),
            (True, "power_action"),
        )
        self.assertEqual(
            safety.requires_pending_confirmation("look_and_click", {"target": "Delete"}, False),
            (True, "risky_click"),
        )
        self.assertEqual(
            safety.requires_pending_confirmation("set_volume", {"level": 40}, False),
            (False, ""),
        )
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer") as tts, \
             patch.object(main, "MiviPill"), patch.object(main, "WakeWordListener"), \
             patch.object(main, "BargeInListener"):
            tts.return_value.muted = True
            ctrl = main.MiviController(Mock())
        self.assertEqual(
            ctrl._requires_pending_confirmation("gmail_send", {"to": "a@b.com"}, False),
            (True, "sensitive_action"),
        )


class ExpandedConfirmationsTests(unittest.TestCase):
    def test_dangerous_hotkeys_require_confirmation_normal_shortcuts_do_not(self) -> None:
        import safety

        for combo in ("win+r", "Win+X", "windows+r", "shift+delete", "Shift+Del"):
            with self.subTest(combo=combo):
                self.assertEqual(
                    safety.requires_pending_confirmation("press_key", {"key": combo}, False),
                    (True, "dangerous_hotkey"),
                )
        for safe_combo in ("ctrl+c", "ctrl+v", "ctrl+z", "enter", "alt+tab"):
            with self.subTest(safe_combo=safe_combo):
                self.assertEqual(
                    safety.requires_pending_confirmation("press_key", {"key": safe_combo}, False),
                    (False, ""),
                )

    def test_open_file_executables_and_scripts_require_confirmation(self) -> None:
        import safety

        for ext in (".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".msi", ".lnk", ".reg", ".scr", ".hta", ".jar"):
            with self.subTest(ext=ext):
                self.assertEqual(
                    safety.requires_pending_confirmation("open_file", {"path": f"C:/Downloads/item{ext}"}, False),
                    (True, "executable_file"),
                )
        for safe_ext in (".txt", ".pdf", ".md", ".png", ".docx", ".xlsx"):
            with self.subTest(safe_ext=safe_ext):
                self.assertEqual(
                    safety.requires_pending_confirmation("open_file", {"path": f"C:/Downloads/doc{safe_ext}"}, False),
                    (False, ""),
                )

    def test_risky_browser_clicks_require_confirmation(self) -> None:
        import safety

        self.assertEqual(
            safety.requires_pending_confirmation("click_dom_target", {"target": "Delete repository"}, False),
            (True, "risky_click"),
        )
        self.assertEqual(
            safety.requires_pending_confirmation("click_dom_target", {"target": "Open Settings"}, False),
            (False, ""),
        )
        self.assertEqual(
            safety.requires_pending_confirmation("click_dom_target", {"target": "Open Settings"}, True),
            (True, "untrusted_content"),
        )

    def test_terminal_and_run_dialog_enter_confirmation_toggleable(self) -> None:
        import config
        import safety

        self.assertTrue(hasattr(config, "SAFETY_CONFIRM_TERMINAL_ENTER"))
        self.assertTrue(config.SAFETY_CONFIRM_TERMINAL_ENTER)
        for win in (
            {"process": "WindowsTerminal.exe", "title": "PowerShell"},
            {"process": "powershell.exe", "title": "Windows PowerShell"},
            {"process": "pwsh.exe", "title": "pwsh"},
            {"process": "cmd.exe", "title": "Command Prompt"},
            {"process": "explorer.exe", "title": "Run"},
            {"process": "Code.exe", "title": "Mivi - Terminal"},
        ):
            with self.subTest(win=win):
                self.assertEqual(
                    safety.requires_pending_confirmation(
                        "type_text",
                        {"text": "rm -rf build", "press_enter": True},
                        False,
                        active_window=win,
                    ),
                    (True, "terminal_enter"),
                )
        # Ordinary typing without Enter or in non-terminal window never prompts.
        self.assertEqual(
            safety.requires_pending_confirmation(
                "type_text",
                {"text": "hello", "press_enter": False},
                False,
                active_window={"process": "WindowsTerminal.exe", "title": "PowerShell"},
            ),
            (False, ""),
        )
        self.assertEqual(
            safety.requires_pending_confirmation(
                "type_text",
                {"text": "hello", "press_enter": True},
                False,
                active_window={"process": "notepad.exe", "title": "notes.txt - Notepad"},
            ),
            (False, ""),
        )
        # Toggle off in config disables terminal-Enter prompt.
        with patch.object(config, "SAFETY_CONFIRM_TERMINAL_ENTER", False):
            self.assertEqual(
                safety.requires_pending_confirmation(
                    "type_text",
                    {"text": "echo hi", "press_enter": True},
                    False,
                    active_window={"process": "powershell.exe", "title": "PowerShell"},
                ),
                (False, ""),
            )


if __name__ == "__main__":
    unittest.main()
