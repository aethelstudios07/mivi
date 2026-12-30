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


if __name__ == "__main__":
    unittest.main()
