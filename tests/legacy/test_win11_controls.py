"""Offline tests for standby fix, Start search, Win11 focus, tiling, and daily controls."""
from __future__ import annotations

import time
import types
import unittest
from unittest.mock import Mock, patch

import fast_router
import llm_router
import main
import native_apps
import tools


class StandbyAndPowerTests(unittest.TestCase):
    def test_standby_phrases_never_sleep_pc(self):
        for phrase in ("sleep", "go to sleep", "standby", "rest", "stop listening", "sleep mivi"):
            with self.subTest(phrase):
                res = fast_router.route_fast(phrase)
                self.assertTrue(res.get("sleep"))
                self.assertEqual(res["actions"], [])

        for phrase, action in (
            ("put my PC to sleep", "sleep"),
            ("sleep my laptop", "sleep"),
            ("restart computer", "restart"),
            ("shutdown PC", "shutdown"),
        ):
            with self.subTest(phrase):
                self.assertEqual(
                    fast_router.route_fast(phrase)["actions"],
                    [{"tool": "windows_setting", "args": {"action": action}}],
                )

    def test_power_actions_require_confirmation(self):
        with patch.object(tools, "_sleep_windows") as sleep_pc, \
             patch.object(tools.subprocess, "Popen") as popen:
            for act in ("sleep", "restart", "shutdown"):
                self.assertFalse(tools.windows_setting(act, confirm=None, confirmed=False)[0])
                self.assertFalse(
                    tools.execute_action(
                        "windows_setting",
                        {"action": act, "confirmed": True},
                        confirm_action=Mock(return_value=False),
                    )[0]
                )
            sleep_pc.assert_not_called()
            popen.assert_not_called()

            self.assertTrue(tools.windows_setting("shutdown", confirmed=True)[0])
            popen.assert_called_once_with(["shutdown", "/s", "/t", "5"], shell=False)

    def test_main_standby_calls_end_active_session_and_sleepy(self):
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer") as tts, \
             patch.object(main, "MiviPill") as pill_cls, patch.object(main, "WakeWordListener"), \
             patch.object(main, "BargeInListener"):
            tts.return_value.muted = True
            ctrl = main.MiviController(Mock())
        ctrl._active_mode = True
        ctrl._active_deadline = time.monotonic() + 60
        with patch.object(main, "transcribe_audio", return_value="standby"):
            ctrl._process_audio(b"wav", 0, ctrl._active_cancel)
        self.assertFalse(ctrl._active_mode)
        self.assertEqual(ctrl._active_deadline, 0.0)
        pill_cls.return_value.emotion_requested.emit.assert_any_call("sleepy", 2400)


class StartSearchFocusAndTilingTests(unittest.TestCase):
    def test_open_via_start_search_and_fallback(self):
        with patch("pyautogui.press") as press, \
             patch("pyautogui.hotkey") as hotkey, \
             patch("pyperclip.paste", return_value="orig"), \
             patch("pyperclip.copy") as copy, \
             patch.object(native_apps.time, "sleep"):
            ok, msg = native_apps.open_via_start_search("Blender")
        self.assertTrue(ok)
        press.assert_any_call("win")
        hotkey.assert_called_once_with("ctrl", "v")
        press.assert_any_call("enter")
        self.assertEqual([c.args[0] for c in copy.call_args_list], ["Blender", "orig"])

        with patch.object(native_apps, "find_start_app", return_value=None), \
             patch.object(tools.shutil, "which", return_value=None), \
             patch.object(native_apps, "find_shortcut", return_value=None), \
             patch.object(native_apps, "open_via_start_search", return_value=(True, "searched")) as start_fn:
            self.assertEqual(tools.open_app("Blender"), (True, "searched"))
            start_fn.assert_called_once_with("Blender")

    def test_focus_window_restores_and_verifies_hwnd(self):
        win32gui = types.SimpleNamespace(
            GetForegroundWindow=Mock(return_value=101),
            GetWindowText=Mock(return_value="Visual Studio Code"),
        )
        with patch.dict("sys.modules", {"win32gui": win32gui}), \
             patch.object(tools, "_find_best_hwnd", return_value=(101, "Visual Studio Code")), \
             patch.object(tools, "_unlock_and_focus_hwnd") as unlock, \
             patch.object(tools.time, "sleep") as sleep:
            ok, msg = tools.focus_window("vscode")
        self.assertTrue(ok)
        unlock.assert_called_once_with(101)
        sleep.assert_called_once_with(0.4)
        self.assertIn("Visual Studio Code", msg)

    def test_arrange_windows_split_three_pane_and_grid(self):
        win32api = types.SimpleNamespace(
            MonitorFromPoint=Mock(return_value=1),
            GetMonitorInfo=Mock(return_value={"Work": (0, 0, 1000, 800)}),
        )
        win32con = types.SimpleNamespace(MONITOR_DEFAULTTOPRIMARY=1, SW_RESTORE=9)
        moves = []
        win32gui = types.SimpleNamespace(
            ShowWindow=Mock(),
            MoveWindow=Mock(side_effect=lambda *args: moves.append(args[:5])),
        )
        with patch.dict("sys.modules", {"win32api": win32api, "win32con": win32con, "win32gui": win32gui}):
            with patch.object(tools, "_list_tileable_windows", return_value=[(1, "A"), (2, "B")]):
                moves.clear()
                self.assertTrue(tools.arrange_windows("auto")[0])
                self.assertEqual(moves, [(1, 0, 0, 500, 800), (2, 500, 0, 500, 800)])
            with patch.object(tools, "_list_tileable_windows", return_value=[(1, "A"), (2, "B"), (3, "C")]):
                moves.clear()
                self.assertTrue(tools.arrange_windows("auto")[0])
                self.assertEqual(
                    moves,
                    [(1, 0, 0, 500, 800), (2, 500, 0, 500, 400), (3, 500, 400, 500, 400)],
                )
            with patch.object(
                tools, "_list_tileable_windows", return_value=[(1, "A"), (2, "B"), (3, "C"), (4, "D"), (5, "E")]
            ):
                moves.clear()
                self.assertTrue(tools.arrange_windows("auto")[0])
                self.assertEqual(len(moves), 4)
                self.assertEqual(moves[3], (4, 500, 400, 500, 400))


class DailyWin11ControlsTests(unittest.TestCase):
    def test_hotkeys_pin_and_force_kill(self):
        with patch.object(tools.pyautogui, "hotkey") as hk:
            self.assertTrue(tools.task_view()[0])
            self.assertTrue(tools.snap_layout()[0])
            self.assertTrue(tools.virtual_desktop("new")[0])
            self.assertTrue(tools.virtual_desktop("close")[0])
            self.assertTrue(tools.show_desktop()[0])
            self.assertTrue(tools.minimize_all()[0])
            self.assertTrue(tools.zoom("in")[0])
            self.assertTrue(tools.zoom("out")[0])
            self.assertTrue(tools.zoom("reset")[0])
            self.assertTrue(tools.previous_window()[0])
            self.assertTrue(tools.open_windows_panel("quick_settings")[0])
            self.assertTrue(tools.open_windows_panel("clipboard")[0])
        self.assertIn(("win", "tab"), [c.args for c in hk.call_args_list])
        self.assertIn(("win", "ctrl", "d"), [c.args for c in hk.call_args_list])
        self.assertIn(("win", "a"), [c.args for c in hk.call_args_list])

        win32con = types.SimpleNamespace(HWND_TOPMOST=-1, HWND_NOTOPMOST=-2, SWP_NOMOVE=2, SWP_NOSIZE=1)
        win32gui = types.SimpleNamespace(
            GetForegroundWindow=Mock(return_value=77),
            GetWindowText=Mock(return_value="Notepad"),
            SetWindowPos=Mock(),
        )
        with patch.dict("sys.modules", {"win32con": win32con, "win32gui": win32gui}):
            self.assertTrue(tools.pin_window(None, pin=True)[0])
            win32gui.SetWindowPos.assert_called_once_with(77, -1, 0, 0, 0, 0, 3)

        proc = Mock(pid=4444)
        proc.info = {"pid": 4444, "name": "FrozenApp.exe"}
        with patch.object(tools.psutil, "process_iter", return_value=[proc]):
            self.assertFalse(tools.force_kill_app("FrozenApp", confirmed=False)[0])
            proc.kill.assert_not_called()
            self.assertFalse(
                tools.execute_action(
                    "force_kill_app",
                    {"name": "FrozenApp", "confirmed": True},
                    confirm_action=Mock(return_value=False),
                )[0]
            )
            proc.kill.assert_not_called()
            self.assertTrue(tools.force_kill_app("FrozenApp", confirmed=True)[0])
            proc.kill.assert_called_once()

    def test_fast_router_and_llm_tools(self):
        cases = {
            "search Start for Blender": ("open_via_start_search", {"app_name": "Blender"}),
            "open OBS from Start": ("open_via_start_search", {"app_name": "OBS"}),
            "arrange windows": ("arrange_windows", {"mode": "auto"}),
            "split screen": ("arrange_windows", {"mode": "split"}),
            "grid layout": ("arrange_windows", {"mode": "grid"}),
            "task view": ("task_view", {}),
            "snap layout": ("snap_layout", {}),
            "new virtual desktop": ("virtual_desktop", {"action": "new"}),
            "previous desktop": ("virtual_desktop", {"action": "prev"}),
            "show desktop": ("show_desktop", {}),
            "minimize all windows": ("minimize_all", {}),
            "pin this window": ("pin_window", {"name": None, "pin": True}),
            "unpin Notepad": ("pin_window", {"name": "notepad", "pin": False}),
            "find invoice on page": ("find_on_page", {"query": "invoice"}),
            "zoom in": ("zoom", {"action": "in"}),
            "previous window": ("previous_window", {}),
            "open quick settings": ("open_windows_panel", {"panel": "quick_settings"}),
            "open clipboard": ("open_windows_panel", {"panel": "clipboard"}),
            "force kill Notepad": ("force_kill_app", {"name": "notepad"}),
        }
        for phrase, (tool, args) in cases.items():
            with self.subTest(phrase):
                self.assertEqual(fast_router.route_fast(phrase)["actions"], [{"tool": tool, "args": args}])
        for name in (
            "standby", "open_via_start_search", "focus_window", "arrange_windows",
            "task_view", "snap_layout", "virtual_desktop", "show_desktop",
            "minimize_all", "pin_window", "find_on_page", "zoom",
            "previous_window", "open_windows_panel", "force_kill_app",
        ):
            self.assertIn(name, llm_router.VALID_TOOLS)


if __name__ == "__main__":
    unittest.main()
