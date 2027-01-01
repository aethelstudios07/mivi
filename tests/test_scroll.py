"""Offline unit tests for Win32 WHEEL_DELTA scroll(), smart cursor positioning, UIPI guard, and Fast-Lane routes."""

from __future__ import annotations

import ctypes
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import win32api
import win32gui

import mivi.core.fast_router as fast_router
import mivi.tools.tools as tools


def _capture_send_input(events: list[tuple[int, int, int]]):
    """Build a fake SendInput capturing (type, dwFlags, signed mouseData)."""

    def fake_send_input(count: int, p_inputs, cb_size: int) -> int:
        assert count == 1
        assert cb_size == ctypes.sizeof(tools._INPUT)
        inp = ctypes.cast(p_inputs, ctypes.POINTER(tools._INPUT)).contents
        signed_delta = ctypes.c_int32(inp.union.mi.mouseData).value
        events.append((int(inp.type), int(inp.union.mi.dwFlags), signed_delta))
        return 1

    return fake_send_input


class ScrollWin32Tests(unittest.TestCase):
    def test_input_struct_size_on_64bit_windows(self) -> None:
        expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
        self.assertEqual(ctypes.sizeof(tools._INPUT), expected)

    def test_scroll_down_dispatches_five_wheel_events_minus_120(self) -> None:
        events: list[tuple[int, int, int]] = []
        with patch.object(tools, "get_active_window_context", return_value={"hwnd": 1001, "title": "Chrome", "process": "chrome.exe"}), \
             patch.object(tools, "_is_uipi_blocked", return_value=False), \
             patch.object(tools, "_is_cursor_over_mivi_window", return_value=False), \
             patch.object(win32gui, "GetWindowRect", return_value=(0, 0, 1000, 800)), \
             patch.object(win32api, "GetCursorPos", return_value=(500, 400)), \
             patch.object(win32api, "SetCursorPos") as set_pos, \
             patch.object(ctypes.windll.user32, "SendInput", side_effect=_capture_send_input(events)), \
             patch.object(tools.time, "sleep") as sleep_mock:
            res = tools.scroll("down", amount=5)

        self.assertTrue(res.ok)
        self.assertTrue(res.verified)
        self.assertEqual(len(events), 5)
        self.assertEqual(events, [(0, 0x0800, -120)] * 5)
        self.assertEqual(sum(d for _, _, d in events), -600)
        self.assertEqual(sleep_mock.call_count, 4)
        sleep_mock.assert_called_with(0.01)
        set_pos.assert_not_called()

    def test_scroll_up_dispatches_five_wheel_events_plus_120(self) -> None:
        events: list[tuple[int, int, int]] = []
        with patch.object(tools, "get_active_window_context", return_value={"hwnd": 1002, "title": "Antigravity", "process": "Antigravity.exe"}), \
             patch.object(tools, "_is_uipi_blocked", return_value=False), \
             patch.object(tools, "_is_cursor_over_mivi_window", return_value=False), \
             patch.object(win32gui, "GetWindowRect", return_value=(100, 100, 1100, 900)), \
             patch.object(win32api, "GetCursorPos", return_value=(600, 500)), \
             patch.object(win32api, "SetCursorPos") as set_pos, \
             patch.object(ctypes.windll.user32, "SendInput", side_effect=_capture_send_input(events)), \
             patch.object(tools.time, "sleep"):
            res = tools.scroll("up", amount=5)

        self.assertTrue(res.ok)
        self.assertEqual(events, [(0, 0x0800, 120)] * 5)
        self.assertEqual(sum(d for _, _, d in events), 600)
        set_pos.assert_not_called()

    def test_scroll_right_and_left_use_hwheel(self) -> None:
        events_right: list[tuple[int, int, int]] = []
        events_left: list[tuple[int, int, int]] = []
        with patch.object(tools, "get_active_window_context", return_value={"hwnd": 1003, "title": "Explorer", "process": "explorer.exe"}), \
             patch.object(tools, "_is_uipi_blocked", return_value=False), \
             patch.object(tools, "_is_cursor_over_mivi_window", return_value=False), \
             patch.object(win32gui, "GetWindowRect", return_value=(0, 0, 1000, 800)), \
             patch.object(win32api, "GetCursorPos", return_value=(500, 400)), \
             patch.object(win32api, "SetCursorPos"), \
             patch.object(ctypes.windll.user32, "SendInput", side_effect=_capture_send_input(events_right)), \
             patch.object(tools.time, "sleep"):
            res_r = tools.scroll("right", amount=3)

        with patch.object(tools, "get_active_window_context", return_value={"hwnd": 1003, "title": "Explorer", "process": "explorer.exe"}), \
             patch.object(tools, "_is_uipi_blocked", return_value=False), \
             patch.object(tools, "_is_cursor_over_mivi_window", return_value=False), \
             patch.object(win32gui, "GetWindowRect", return_value=(0, 0, 1000, 800)), \
             patch.object(win32api, "GetCursorPos", return_value=(500, 400)), \
             patch.object(win32api, "SetCursorPos"), \
             patch.object(ctypes.windll.user32, "SendInput", side_effect=_capture_send_input(events_left)), \
             patch.object(tools.time, "sleep"):
            res_l = tools.scroll("left", amount=2)

        self.assertTrue(res_r.ok and res_l.ok)
        self.assertEqual(events_right, [(0, 0x01000, 120)] * 3)
        self.assertEqual(events_left, [(0, 0x01000, -120)] * 2)

    def test_amount_is_clamped_to_1_through_25(self) -> None:
        events_hi: list[tuple[int, int, int]] = []
        events_lo: list[tuple[int, int, int]] = []
        with patch.object(tools, "get_active_window_context", return_value={"hwnd": 0, "title": "", "process": ""}), \
             patch.object(ctypes.windll.user32, "SendInput", side_effect=_capture_send_input(events_hi)), \
             patch.object(tools.time, "sleep"):
            tools.scroll("down", amount=99)
        with patch.object(tools, "get_active_window_context", return_value={"hwnd": 0, "title": "", "process": ""}), \
             patch.object(ctypes.windll.user32, "SendInput", side_effect=_capture_send_input(events_lo)), \
             patch.object(tools.time, "sleep"):
            tools.scroll("down", amount=0)

        self.assertEqual(len(events_hi), 25)
        self.assertEqual(len(events_lo), 1)

    def test_cursor_repositioning_outside_titlebar_mivi_and_inside(self) -> None:
        cases = [
            # (label, cursor, over_mivi, should_move)
            ("outside_taskbar", (960, 1060), False, True),
            ("inside_titlebar", (600, 120), False, True),
            ("over_mivi_pill", (700, 500), True, True),
            ("inside_content", (700, 500), False, False),
        ]
        # Window rect: (100, 100, 1100, 900) => w=1000, h=800 => target=(700, 500)
        for label, cursor, over_mivi, should_move in cases:
            with self.subTest(label=label):
                events: list[tuple[int, int, int]] = []
                with patch.object(tools, "get_active_window_context", return_value={"hwnd": 2001, "title": "Notepad", "process": "notepad.exe"}), \
                     patch.object(tools, "_is_uipi_blocked", return_value=False), \
                     patch.object(tools, "_is_cursor_over_mivi_window", return_value=over_mivi), \
                     patch.object(win32gui, "GetWindowRect", return_value=(100, 100, 1100, 900)), \
                     patch.object(win32api, "GetCursorPos", return_value=cursor), \
                     patch.object(win32api, "SetCursorPos") as set_pos, \
                     patch.object(ctypes.windll.user32, "SendInput", side_effect=_capture_send_input(events)), \
                     patch.object(tools.time, "sleep"):
                    res = tools.scroll("down", amount=1)

                self.assertTrue(res.ok)
                self.assertEqual(res.data["cursor_moved"], should_move)
                if should_move:
                    set_pos.assert_called_once_with((700, 500))
                else:
                    set_pos.assert_not_called()

    def test_uipi_blocked_elevated_window_returns_unverified_error(self) -> None:
        with patch.object(tools, "get_active_window_context", return_value={"hwnd": 3001, "title": "Admin PowerShell", "process": "powershell.exe"}), \
             patch.object(tools, "_is_uipi_blocked", return_value=True), \
             patch.object(win32api, "SetCursorPos") as set_pos, \
             patch.object(ctypes.windll.user32, "SendInput") as send_input:
            res = tools.scroll("down", amount=5)

        self.assertFalse(res["ok"])
        self.assertFalse(res["verified"])
        self.assertEqual(
            res["reason"],
            "Cannot scroll an Administrator window without running Mivi elevated.",
        )
        set_pos.assert_not_called()
        send_input.assert_not_called()

    def test_sendinput_zero_returns_failure(self) -> None:
        with patch.object(tools, "get_active_window_context", return_value={"hwnd": 0, "title": "", "process": ""}), \
             patch.object(ctypes.windll.user32, "SendInput", return_value=0):
            res = tools.scroll("down", amount=2)

        self.assertFalse(res["ok"])
        self.assertFalse(res["verified"])
        self.assertTrue(res["reason"])

    def test_fast_lane_scroll_routes_with_direction_and_amount(self) -> None:
        expected = [
            ("scroll down", {"direction": "down", "amount": 5}),
            ("scroll up", {"direction": "up", "amount": 5}),
            ("scroll down a bit", {"direction": "down", "amount": 2}),
            ("scroll down slightly", {"direction": "down", "amount": 2}),
            ("scroll up a bit", {"direction": "up", "amount": 2}),
            ("scroll down a lot", {"direction": "down", "amount": 10}),
            ("scroll down more", {"direction": "down", "amount": 10}),
            ("scroll up a lot", {"direction": "up", "amount": 10}),
            ("scroll up more", {"direction": "up", "amount": 10}),
            ("scroll left", {"direction": "left", "amount": 5}),
            ("scroll right", {"direction": "right", "amount": 5}),
            ("scroll to the bottom", {"direction": "bottom"}),
            ("scroll to the top", {"direction": "top"}),
            ("page down", {"direction": "page_down"}),
            ("page up", {"direction": "page_up"}),
        ]
        for phrase, args in expected:
            with self.subTest(phrase=phrase):
                plan = fast_router.route_fast(phrase)
                self.assertIsNotNone(plan)
                self.assertEqual(plan["actions"], [{"tool": "scroll", "args": args}])


if __name__ == "__main__":
    unittest.main()
