"""Offline regression checks for screen capture and clipboard-only routing."""
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PIL import Image

import llm_router
import tools


@contextmanager
def fake_mss(image):
    monitor = {"left": -10, "top": -5, "width": image.width, "height": image.height}
    shot = SimpleNamespace(size=image.size, bgra=image.tobytes("raw", "BGRX"))
    capture = MagicMock()
    capture.__enter__.return_value = capture
    capture.monitors = [monitor, monitor]
    capture.grab.return_value = shot
    with patch("mss.mss", return_value=capture):
        yield capture


class CaptureTests(unittest.TestCase):
    def test_full_bgra_conversion(self):
        image = Image.new("RGB", (20, 10), (20, 80, 140))
        with fake_mss(image) as capture:
            result = tools._capture_screen_image("full")
        self.assertEqual(result.mode, "RGB")
        self.assertEqual(result.getpixel((0, 0)), (20, 80, 140))
        capture.grab.assert_called_once_with(capture.monitors[0])

    def test_active_crop_clamps_negative_monitor_coordinates(self):
        image = Image.new("RGB", (20, 10), (40, 70, 100))
        with fake_mss(image), patch("win32gui.GetForegroundWindow", return_value=123), patch("win32gui.IsIconic", return_value=False), patch("win32gui.GetWindowRect", return_value=(-12, -3, -4, 1)):
            result = tools._capture_screen_image("active")
        self.assertEqual(result.size, (6, 4))
        self.assertEqual(result.getpixel((0, 0)), (40, 70, 100))

    def test_black_active_window_uses_printwindow(self):
        black = Image.new("RGB", (20, 10), "black")
        rendered = Image.new("RGB", (8, 5), "white")
        with fake_mss(black), patch("win32gui.GetForegroundWindow", return_value=123), patch("win32gui.IsIconic", return_value=False), patch("win32gui.GetWindowRect", return_value=(-5, -3, 3, 2)), patch.object(tools, "_print_window_image", return_value=rendered) as render:
            result = tools._capture_screen_image("active")
            self.assertEqual(result.size, rendered.size)
            self.assertEqual(result.getpixel((0, 0)), rendered.getpixel((0, 0)))
        render.assert_called_once_with(123)

    def test_still_black_reports_failure(self):
        black = Image.new("RGB", (20, 10), "black")
        with fake_mss(black), patch("win32gui.GetForegroundWindow", return_value=123), patch("win32gui.IsIconic", return_value=False), patch("win32gui.GetWindowRect", return_value=(-5, -3, 3, 2)), patch.object(tools, "_print_window_image", return_value=black):
            with self.assertRaisesRegex(RuntimeError, "near-black"):
                tools._capture_screen_image("active")

    def test_existing_image_paste_never_captures(self):
        image = Image.new("RGB", (8, 8), "white")
        with patch("pyperclipimg.paste", return_value=image), patch.object(tools, "take_screenshot") as capture, patch.object(tools.pyautogui, "hotkey") as hotkey:
            self.assertTrue(tools.execute_action("paste_last_screenshot", {})[0])
            capture.assert_not_called()
            hotkey.assert_called_once_with("ctrl", "v")

    def test_no_image_does_not_paste(self):
        with patch("pyperclipimg.paste", return_value=None), patch.object(tools.pyautogui, "hotkey") as hotkey:
            self.assertFalse(tools.paste_last_screenshot()[0])
            hotkey.assert_not_called()

    def test_named_tab_closes_only_matching_title(self):
        class Window:
            index = 0
            @property
            def title(self):
                return ["News - Google Chrome", "Colab - Google Chrome"][self.index]
        win = Window()
        keys = []
        def hotkey(*key):
            keys.append(key)
            if key == ("ctrl", "tab"):
                win.index = 1
        with patch.object(tools, "_force_foreground"), patch.object(tools.time, "sleep"), patch.object(tools.pyautogui, "hotkey", side_effect=hotkey):
            self.assertTrue(tools._close_named_chrome_tab([win], "Google Colab")[0])
        self.assertEqual(keys, [("ctrl", "tab"), ("ctrl", "w")])

    def test_router_accepts_clipboard_paste(self):
        result = llm_router._normalize_result({"reply": "Done", "actions": [
            {"tool": "paste_last_screenshot", "args": {}}]})
        self.assertEqual(result["actions"][0]["tool"], "paste_last_screenshot")


if __name__ == "__main__":
    unittest.main()

