"""Offline unit tests for browser-aware type_text (bridge -> UIA -> Vision -> Ctrl+V)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mivi.tools.chrome_bridge as chrome_bridge
import mivi.tools.chrome_control as chrome_control
import mivi.core.fast_router as fast_router
import mivi.tools.tools as tools
import mivi.tools.uia_tools as uia_tools
import mivi.tools.vision_tools as vision_tools


class TypeInBrowserTests(unittest.TestCase):
    def test_fast_router_matches_type_in_gemini(self):
        res = fast_router.route_fast("type in gemini, explain quantum computing")
        self.assertEqual(
            res["actions"],
            [{"tool": "type_text", "args": {"text": "explain quantum computing", "target": "gemini"}}],
        )

    def test_chrome_bridge_type_in_page_and_focus_input_rpc(self):
        with patch.object(chrome_bridge._bridge_instance, "call", return_value=(True, {"ok": True, "label": "prompt"})) as call_fn:
            ok, _ = chrome_bridge.focus_input(target="gemini")
            self.assertTrue(ok)
            call_fn.assert_called_with("focus_input", {"target": "gemini"}, timeout=3.0)

            ok, _ = chrome_bridge.type_in_page("hello", press_enter=True, target="gemini")
            self.assertTrue(ok)
            call_fn.assert_called_with(
                "type_in_page",
                {"text": "hello", "press_enter": True, "target": "gemini"},
                timeout=4.0,
            )

        with patch.object(chrome_bridge, "is_connected", return_value=True), \
             patch.object(chrome_bridge, "type_in_page", return_value=(True, {"ok": True})):
            ok, msg = chrome_control.type_in_page("hello", target="gemini")
            self.assertTrue(ok)
            self.assertEqual(msg, "Typed: hello")

    def test_type_text_prefers_bridge_first(self):
        with patch.object(tools, "get_active_window_context", return_value={"process": "chrome.exe", "title": "Gemini - Google Chrome", "hwnd": 1}), \
             patch.object(chrome_bridge, "is_connected", return_value=True), \
             patch.object(chrome_bridge, "type_in_page", return_value=(True, {"ok": True})) as bridge_fn, \
             patch.object(uia_tools, "uia_fill_field") as uia_fn, \
             patch.object(vision_tools, "look_and_click") as vis_fn, \
             patch.object(tools.pyautogui, "hotkey") as hotkey_fn:
            ok, msg = tools.type_text("hello world", target="gemini")
        self.assertTrue(ok)
        self.assertEqual(msg, "Typed: hello world")
        bridge_fn.assert_called_once_with("hello world", press_enter=False, foreground_title="Gemini - Google Chrome")
        uia_fn.assert_not_called()
        vis_fn.assert_not_called()
        hotkey_fn.assert_not_called()

    def test_type_text_falls_back_to_uia_when_bridge_misses(self):
        with patch.object(tools, "get_active_window_context", return_value={"process": "chrome.exe", "title": "Google Chrome", "hwnd": 1}), \
             patch.object(chrome_bridge, "is_connected", return_value=False), \
             patch.object(uia_tools, "uia_fill_field", return_value=(True, "Filled 'Ask Gemini'.")) as uia_fn, \
             patch.object(vision_tools, "look_and_click") as vis_fn, \
             patch.object(tools.pyautogui, "hotkey") as hotkey_fn:
            ok, msg = tools.type_text("hello", target="gemini")
        self.assertTrue(ok)
        self.assertEqual(msg, "Typed: hello")
        uia_fn.assert_called()
        vis_fn.assert_not_called()
        hotkey_fn.assert_not_called()

    def test_type_text_vision_focus_delay_and_clipboard_log_before_ctrl_v(self):
        sleeps = []
        with patch.object(tools, "get_active_window_context", return_value={"process": "chrome.exe", "title": "Gemini", "hwnd": 1}), \
             patch.object(tools, "_verify_foreground_for_input", return_value=(True, "", {"process": "chrome.exe", "title": "Gemini", "hwnd": 1})), \
             patch.object(chrome_bridge, "is_connected", return_value=False), \
             patch.object(uia_tools, "uia_fill_field", return_value=(False, "No match")), \
             patch.object(vision_tools, "look_and_click", return_value=(True, "Clicked")) as vis_fn, \
             patch.object(tools, "clipboard_has_non_text", return_value=False), \
             patch.object(tools.pyperclip, "paste", side_effect=["orig", "hello gemini"]), \
             patch.object(tools.pyperclip, "copy"), \
             patch.object(tools.time, "sleep", side_effect=sleeps.append), \
             patch.object(tools.pyautogui, "hotkey") as hotkey_fn, \
             self.assertLogs("mivi.tools", level="INFO") as cm:
            ok, msg = tools.type_text("hello gemini", target="gemini")
        self.assertTrue(ok)
        self.assertEqual(msg, "Typed: hello gemini")
        vis_fn.assert_called_once()
        self.assertIn(0.15, sleeps)
        hotkey_fn.assert_called_once_with("ctrl", "v")
        joined = "\n".join(cm.output)
        self.assertIn("clip_ok=True", joined)
        self.assertIn("fg_proc='chrome.exe'", joined)


if __name__ == "__main__":
    unittest.main()
