"""Offline unit tests for tightened show_numbers fast routing and Whisper prompt defaults."""
from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mivi.core.config as config# noqa: E402
import mivi.core.fast_router as fast_router# noqa: E402


class ShowNumbersRoutingTests(unittest.TestCase):
    def test_show_numbers_variations_hit_fast_route_and_never_open_calculator(self) -> None:
        show_phrases = (
            "Show numbers.",
            "Show number.",
            "Show numbers on screen.",
            "Show number on screen.",
            "Show number on the screen.",
            "Show numbers on the screen.",
            "Share numbers.",
            "Share numbers on screen.",
            "Number the screen.",
            "Label screen.",
        )
        hide_phrases = (
            "Hide numbers.",
            "Hide number.",
            "Clear numbers.",
            "Remove numbers.",
        )
        with patch.dict(config.FEATURES, {"show_numbers": True}):
            for phrase in show_phrases:
                with self.subTest(phrase=phrase):
                    res = fast_router.route_fast(phrase)
                    self.assertIsNotNone(res)
                    self.assertEqual(res["actions"], [{"tool": "show_numbers", "args": {}}])
                    self.assertNotIn("calculator", str(res).lower())
            for phrase in hide_phrases:
                with self.subTest(phrase=phrase):
                    res = fast_router.route_fast(phrase)
                    self.assertIsNotNone(res)
                    self.assertEqual(res["actions"], [{"tool": "hide_numbers", "args": {}}])

    def test_click_press_select_number_only_match_when_overlay_visible(self) -> None:
        with patch.dict(config.FEATURES, {"show_numbers": True}):
            # Overlay hidden -> never intercept click/press/select.
            for phrase in ("click 1", "press 2", "select 3"):
                with self.subTest(hidden=phrase):
                    res = fast_router.route_fast(phrase, number_overlay_visible=False)
                    tool = res["actions"][0]["tool"] if (res and res.get("actions")) else None
                    self.assertNotEqual(tool, "click_number")

            # Explicit overlay visible -> routes to click_number.
            for phrase, expected in (("click 1", 1), ("press 2", 2), ("select 3", 3)):
                with self.subTest(visible=phrase):
                    res = fast_router.route_fast(phrase, number_overlay_visible=True)
                    self.assertIsNotNone(res)
                    self.assertEqual(res["actions"], [{"tool": "click_number", "args": {"index": expected}}])

            # Implicit check via number_overlay module in sys.modules.
            fake_overlay = types.ModuleType("number_overlay")
            fake_overlay.is_overlay_visible = lambda: True
            with patch.dict(sys.modules, {"mivi.ui.number_overlay": fake_overlay}):
                res = fast_router.route_fast("press 4")
                self.assertEqual(res["actions"], [{"tool": "click_number", "args": {"index": 4}}])

            # Safe non-number commands still aren't hijacked even when overlay is visible.
            self.assertEqual(
                fast_router.route_fast("press enter", number_overlay_visible=True)["actions"],
                [{"tool": "press_key", "args": {"key": "enter"}}],
            )
            self.assertEqual(
                fast_router.route_fast("select all", number_overlay_visible=True)["actions"],
                [{"tool": "press_key", "args": {"key": "ctrl+a"}}],
            )

    def test_show_numbers_disabled_by_default_matches_previous_behavior(self) -> None:
        self.assertFalse(config.DEFAULT_CONFIG["features"]["show_numbers"])
        with patch.dict(config.FEATURES, {"show_numbers": False}):
            for phrase in ("Show numbers.", "Hide numbers.", "Show number on the screen.", "Share numbers on screen."):
                with self.subTest(phrase=phrase):
                    self.assertIsNone(fast_router.route_fast(phrase, number_overlay_visible=True))

    def test_whisper_prompt_defaults_include_show_numbers_and_dictation_phrases(self) -> None:
        required = "show numbers, hide numbers, click 1, start dictation, stop dictation"
        self.assertIn(required, config.DEFAULT_CONFIG["audio"]["whisper_prompt"])
        example_cfg = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))
        self.assertFalse(example_cfg["features"]["show_numbers"])
        self.assertIn(required, " ".join(str(example_cfg["audio"]["whisper_prompt"]).split()))


if __name__ == "__main__":
    unittest.main()
