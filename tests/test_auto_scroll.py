"""Offline unit and contract tests for hands-free continuous auto-scrolling."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import win32api
import win32gui

import mivi.core.config as config
import mivi.core.fast_router as fast_router
import mivi.core.tool_registry as tool_registry
import mivi.tools.auto_scroll as auto_scroll_mod
import mivi.tools.chrome_bridge as chrome_bridge
import mivi.tools.tools as tools


class AutoScrollTests(unittest.TestCase):
    def setUp(self) -> None:
        self._old_features = dict(config.FEATURES)
        self._old_auto_scroll = config.FEATURE_AUTO_SCROLL
        self._old_default_spd = config.FEATURE_AUTO_SCROLL_DEFAULT_SPEED
        self._old_silent = config.FEATURE_AUTO_SCROLL_SILENT_ADJUSTMENTS
        self._mgr = auto_scroll_mod.AutoScrollManager()

    def tearDown(self) -> None:
        self._mgr.stop("teardown")
        config.FEATURES.clear()
        config.FEATURES.update(self._old_features)
        config.FEATURE_AUTO_SCROLL = self._old_auto_scroll
        config.FEATURE_AUTO_SCROLL_DEFAULT_SPEED = self._old_default_spd
        config.FEATURE_AUTO_SCROLL_SILENT_ADJUSTMENTS = self._old_silent

    def _enable_feature(self, *, default_speed: int = 2, silent: bool = True) -> None:
        config.FEATURES["auto_scroll"] = True
        config.FEATURES["auto_scroll_default_speed"] = default_speed
        config.FEATURES["auto_scroll_silent_adjustments"] = silent
        config.FEATURE_AUTO_SCROLL = True
        config.FEATURE_AUTO_SCROLL_DEFAULT_SPEED = default_speed
        config.FEATURE_AUTO_SCROLL_SILENT_ADJUSTMENTS = silent

    def test_a_feature_disabled_preserves_existing_behavior(self) -> None:
        config.FEATURES["auto_scroll"] = False
        config.FEATURE_AUTO_SCROLL = False
        config.FEATURES["voice_stop"] = False
        config.FEATURES["dictation"] = True

        self.assertIsNone(fast_router.route_fast("auto scroll"))
        self.assertIsNone(fast_router.route_fast("stop scrolling"))
        self.assertEqual(
            fast_router.route_fast("faster")["actions"],
            [{"tool": "youtube_control", "args": {"action": "speed", "value": "faster"}}],
        )
        self.assertIsNone(fast_router.route_fast("stop", auto_scroll_active=True))
        self.assertNotIn("auto_scroll", tool_registry.get_enabled_tools())

        res = self._mgr.start("down")
        self.assertFalse(res["ok"])
        self.assertFalse(res["verified"])
        self.assertFalse(res["untrusted"])

    def test_b_chrome_https_tab_uses_dom_rpc_backend(self) -> None:
        self._enable_feature(default_speed=2)
        states: list[tuple[bool, str, int, bool]] = []
        self._mgr.set_state_callback(lambda a, d, s, p: states.append((a, d, s, p)))

        with patch.object(tools, "get_active_window_context", return_value={"hwnd": 4001, "process": "chrome.exe", "title": "Docs - Google Chrome"}), \
             patch.object(tools, "_is_uipi_blocked", return_value=False), \
             patch.object(chrome_bridge, "is_connected", return_value=True), \
             patch.object(chrome_bridge, "list_tabs", return_value=(True, [{"id": 77, "active": True, "title": "Docs", "url": "https://example.com/docs"}])), \
             patch.object(chrome_bridge, "auto_scroll_start", return_value=(True, {"ok": True, "verified": True, "container": "div#main", "px_per_sec": 55, "tabId": 77})) as dom_start, \
             patch.object(chrome_bridge, "auto_scroll_update", return_value=(True, {"ok": True, "verified": True})) as dom_upd, \
             patch.object(chrome_bridge, "auto_scroll_stop", return_value=(True, {"ok": True, "verified": True})) as dom_stop, \
             patch.object(auto_scroll_mod, "_get_foreground_hwnd", return_value=4001), \
             patch.object(auto_scroll_mod, "_is_escape_pressed", return_value=False):
            res = self._mgr.start("down")
            self.assertTrue(res["ok"])
            self.assertTrue(res["verified"])
            self.assertFalse(res["untrusted"])
            self.assertEqual(res["data"]["backend"], "chrome_dom")
            self.assertEqual(res["data"]["speed"], 2)
            self.assertTrue(res["data"]["active"])
            dom_start.assert_called_once_with(direction="down", px_per_sec=55.0, tab_id=77)

            res_fast = self._mgr.faster()
            self.assertTrue(res_fast["ok"])
            self.assertEqual(res_fast["data"]["speed"], 3)
            dom_upd.assert_called_with(direction=None, px_per_sec=95.0, paused=None, tab_id=77)

            res_rev = self._mgr.reverse()
            self.assertTrue(res_rev["ok"])
            self.assertEqual(res_rev["data"]["direction"], "up")
            dom_upd.assert_called_with(direction="up", px_per_sec=None, paused=None, tab_id=77)

            res_pause = self._mgr.pause()
            self.assertTrue(res_pause["data"]["paused"])
            dom_upd.assert_called_with(direction=None, px_per_sec=None, paused=True, tab_id=77)

            res_resume = self._mgr.resume()
            self.assertFalse(res_resume["data"]["paused"])
            dom_upd.assert_called_with(direction=None, px_per_sec=None, paused=False, tab_id=77)

            res_stop = self._mgr.stop("test")
            self.assertTrue(res_stop["ok"])
            self.assertFalse(res_stop["data"]["active"])
            dom_stop.assert_called_once_with(tab_id=77)

        self.assertTrue(states[0][0])
        self.assertFalse(states[-1][0])

    def test_b_native_window_uses_win32_sendinput_wheel_delta(self) -> None:
        self._enable_feature(default_speed=5)
        fired = threading.Event()
        events: list[tuple[int, int]] = []

        def fake_wheel(flags: int, delta: int) -> int:
            events.append((flags, delta))
            if len(events) >= 2:
                fired.set()
            return 1

        with patch.object(tools, "get_active_window_context", return_value={"hwnd": 5001, "process": "notepad.exe", "title": "notes.txt - Notepad"}), \
             patch.object(tools, "_is_uipi_blocked", return_value=False), \
             patch.object(tools, "reposition_cursor_for_scroll", return_value=True) as repos, \
             patch.object(tools, "_send_wheel_event", side_effect=fake_wheel), \
             patch.object(auto_scroll_mod, "_get_foreground_hwnd", return_value=5001), \
             patch.object(auto_scroll_mod, "_get_cursor_pos", return_value=(500, 400)), \
             patch.object(auto_scroll_mod, "_cursor_far_outside_window", return_value=False), \
             patch.object(auto_scroll_mod, "_is_escape_pressed", return_value=False):
            res = self._mgr.start("down")
            self.assertTrue(res["ok"])
            self.assertEqual(res["data"]["backend"], "win32_wheel")
            repos.assert_called_once_with(5001)
            self.assertTrue(fired.wait(timeout=1.5))
            self._mgr.stop("done")

        self.assertGreaterEqual(len(events), 2)
        self.assertEqual(events[0], (0x0800, -120))
        self.assertEqual(events[1], (0x0800, -120))

    def test_c_speed_clamp_direction_reverse_and_pause_keep_session_alive(self) -> None:
        self._enable_feature(default_speed=4)
        with patch.object(tools, "get_active_window_context", return_value={"hwnd": 6001, "process": "explorer.exe", "title": "Downloads"}), \
             patch.object(tools, "_is_uipi_blocked", return_value=False), \
             patch.object(tools, "reposition_cursor_for_scroll", return_value=False), \
             patch.object(tools, "_send_wheel_event", return_value=1), \
             patch.object(auto_scroll_mod, "_get_foreground_hwnd", return_value=6001), \
             patch.object(auto_scroll_mod, "_get_cursor_pos", return_value=(500, 400)), \
             patch.object(auto_scroll_mod, "_cursor_far_outside_window", return_value=False), \
             patch.object(auto_scroll_mod, "_is_escape_pressed", return_value=False):
            self._mgr.start("down", speed=4)
            self.assertEqual(self._mgr.faster()["data"]["speed"], 5)
            self.assertEqual(self._mgr.faster()["data"]["speed"], 5)  # clamped max 5
            self.assertEqual(self._mgr.set_speed(1)["data"]["speed"], 1)
            self.assertEqual(self._mgr.slower()["data"]["speed"], 1)  # clamped min 1
            self.assertEqual(self._mgr.set_speed(99)["data"]["speed"], 5)

            rev = self._mgr.reverse()
            self.assertTrue(rev["data"]["active"])
            self.assertEqual(rev["data"]["direction"], "up")

            p = self._mgr.pause()
            self.assertTrue(p["data"]["active"])
            self.assertTrue(p["data"]["paused"])

            r = self._mgr.resume()
            self.assertTrue(r["data"]["active"])
            self.assertFalse(r["data"]["paused"])

            self._mgr.stop("done")

    def test_d_focus_loss_and_stop_all_stop_auto_scroll_immediately(self) -> None:
        self._enable_feature(default_speed=2)
        fg_state = {"hwnd": 7001}

        with patch.object(tools, "get_active_window_context", return_value={"hwnd": 7001, "process": "chrome.exe", "title": "Tab"}), \
             patch.object(tools, "_is_uipi_blocked", return_value=False), \
             patch.object(chrome_bridge, "is_connected", return_value=True), \
             patch.object(chrome_bridge, "list_tabs", return_value=(True, [{"id": 9, "active": True, "title": "Tab", "url": "https://example.com"}])), \
             patch.object(chrome_bridge, "auto_scroll_start", return_value=(True, {"ok": True, "verified": True, "container": "html", "tabId": 9})), \
             patch.object(chrome_bridge, "auto_scroll_stop", return_value=(True, {"ok": True, "verified": True})) as dom_stop, \
             patch.object(auto_scroll_mod, "_get_foreground_hwnd", side_effect=lambda: fg_state["hwnd"]), \
             patch.object(auto_scroll_mod, "_is_mivi_hwnd", return_value=False), \
             patch.object(auto_scroll_mod, "_is_escape_pressed", return_value=False):
            self._mgr.start("down")
            self.assertTrue(self._mgr.is_active())
            fg_state["hwnd"] = 9999  # switched away from target_hwnd
            deadline = time.monotonic() + 2.0
            while self._mgr.is_active() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertFalse(self._mgr.is_active())
            dom_stop.assert_called_once_with(tab_id=9)

        # Verify MiviController.stop_all() stops global auto_scroll manager.
        import mivi.app as app_mod

        ctrl = object.__new__(app_mod.MiviController)
        ctrl._audio_manager = None
        ctrl._lock = threading.Lock()
        ctrl._sleep_after_this_turn = False
        ctrl._committed_session_id = None
        ctrl._journal_pending = None
        ctrl._active_mode = False
        ctrl._active_deadline = 0.0
        ctrl._is_speaking = False
        ctrl._live_active = False
        ctrl._live = None
        ctrl._busy = False
        ctrl._action_loop_active = False
        ctrl._voice_stop_cancel = threading.Event()
        ctrl._wake = type("W", (), {"pause": lambda self: None})()
        ctrl._active_cancel = threading.Event()
        ctrl._session_id = 0
        ctrl._recorder = type("R", (), {"cancel": lambda self: None})()
        ctrl._dictation = None
        ctrl._barge_in = type("B", (), {"stop": lambda self: None})()
        ctrl._memory = type("M", (), {"clear": lambda self: None})()
        ctrl._pending = type("P", (), {"clear": lambda self, *_: None})()
        ctrl._number_overlay = type("O", (), {"request_hide": lambda self: None})()
        ctrl._tts = type("T", (), {"stop": lambda self: None})()

        class _Sig:
            def emit(self, *_a):
                pass

        ctrl._pill = type(
            "Pill",
            (),
            {
                "dictating_indicator_requested": _Sig(),
                "live_status_changed": _Sig(),
                "pending_confirm_cleared": _Sig(),
                "state_changed": _Sig(),
                "collapse_requested": _Sig(),
                "auto_scroll_indicator_requested": _Sig(),
            },
        )()
        ctrl._finish_session = lambda _sid: None
        with patch.object(auto_scroll_mod, "stop") as global_stop:
            ctrl.stop_all()
        global_stop.assert_called_once_with("stop_all")

    def test_e_bare_words_only_intercept_when_active_never_collide(self) -> None:
        self._enable_feature()
        config.FEATURES["dictation"] = True
        config.FEATURES["voice_stop"] = True

        # Explicit start/stop/control routes work regardless of active state.
        self.assertEqual(
            fast_router.route_fast("auto scroll", auto_scroll_active=False)["actions"],
            [{"tool": "auto_scroll", "args": {"action": "start", "direction": "down"}}],
        )
        self.assertEqual(
            fast_router.route_fast("auto scroll at speed 4", auto_scroll_active=False)["actions"],
            [{"tool": "auto_scroll", "args": {"action": "start", "direction": "down", "speed": 4}}],
        )
        self.assertEqual(
            fast_router.route_fast("auto scroll up", auto_scroll_active=False)["actions"],
            [{"tool": "auto_scroll", "args": {"action": "start", "direction": "up"}}],
        )
        self.assertEqual(
            fast_router.route_fast("auto scroll slow", auto_scroll_active=False)["actions"],
            [{"tool": "auto_scroll", "args": {"action": "start", "direction": "down", "speed": 1}}],
        )
        self.assertEqual(
            fast_router.route_fast("auto scroll fast", auto_scroll_active=False)["actions"],
            [{"tool": "auto_scroll", "args": {"action": "start", "direction": "down", "speed": 4}}],
        )
        self.assertEqual(
            fast_router.route_fast("scroll faster", auto_scroll_active=False)["actions"],
            [{"tool": "auto_scroll", "args": {"action": "faster"}}],
        )
        self.assertEqual(
            fast_router.route_fast("scroll slower", auto_scroll_active=False)["actions"],
            [{"tool": "auto_scroll", "args": {"action": "slower"}}],
        )
        self.assertEqual(
            fast_router.route_fast("scroll speed 3", auto_scroll_active=False)["actions"],
            [{"tool": "auto_scroll", "args": {"action": "set_speed", "speed": 3}}],
        )
        self.assertEqual(
            fast_router.route_fast("pause scrolling", auto_scroll_active=True)["actions"],
            [{"tool": "auto_scroll", "args": {"action": "pause"}}],
        )
        self.assertEqual(
            fast_router.route_fast("resume scrolling", auto_scroll_active=True)["actions"],
            [{"tool": "auto_scroll", "args": {"action": "resume"}}],
        )
        self.assertEqual(
            fast_router.route_fast("reverse scroll", auto_scroll_active=True)["actions"],
            [{"tool": "auto_scroll", "args": {"action": "reverse"}}],
        )
        self.assertEqual(
            fast_router.route_fast("stop scrolling", auto_scroll_active=True)["actions"],
            [{"tool": "auto_scroll", "args": {"action": "stop"}}],
        )

        # Bare words DO NOT intercept when auto_scroll_active is False.
        self.assertEqual(
            fast_router.route_fast("faster", auto_scroll_active=False)["actions"],
            [{"tool": "youtube_control", "args": {"action": "speed", "value": "faster"}}],
        )
        self.assertEqual(
            fast_router.route_fast("slower", auto_scroll_active=False)["actions"],
            [{"tool": "youtube_control", "args": {"action": "speed", "value": "slower"}}],
        )
        self.assertTrue(fast_router.route_fast("stop", auto_scroll_active=False).get("voice_stop"))

        # Bare words DO intercept when auto_scroll_active is True.
        for phrase in ("faster", "speed up"):
            self.assertEqual(
                fast_router.route_fast(phrase, auto_scroll_active=True)["actions"],
                [{"tool": "auto_scroll", "args": {"action": "faster"}}],
            )
        for phrase in ("slower", "slow down"):
            self.assertEqual(
                fast_router.route_fast(phrase, auto_scroll_active=True)["actions"],
                [{"tool": "auto_scroll", "args": {"action": "slower"}}],
            )
        for phrase in ("stop", "cancel"):
            self.assertEqual(
                fast_router.route_fast(phrase, auto_scroll_active=True)["actions"],
                [{"tool": "auto_scroll", "args": {"action": "stop"}}],
            )

        # Never hijack stop recording / stop voice memo / stop dictation.
        self.assertEqual(
            fast_router.route_fast("stop recording", auto_scroll_active=True)["actions"],
            [{"tool": "screen_recorder", "args": {"action": "stop"}}],
        )
        self.assertEqual(
            fast_router.route_fast("stop voice memo", auto_scroll_active=True)["actions"],
            [{"tool": "voice_memo", "args": {"action": "stop"}}],
        )
        self.assertEqual(
            fast_router.route_fast("stop dictation", auto_scroll_active=True)["actions"],
            [{"tool": "stop_dictation", "args": {}}],
        )

    def test_f_tool_domains_stay_within_16_schema_cap(self) -> None:
        self._enable_feature()
        utterances = [
            "auto scroll down",
            "scroll faster",
            "pause scrolling",
            "reverse scroll",
            "open chrome and scroll down",
            "take a screenshot and scroll",
            "look at my screen and scroll",
        ]
        for u in utterances:
            with self.subTest(utterance=u):
                domains = tool_registry.select_tool_domains(u)
                tool_map = tool_registry.get_tool_map_for_domains(domains, transcript=u)
                self.assertLessEqual(len(tool_map), 16)

    def test_uipi_elevated_window_refuses_start(self) -> None:
        self._enable_feature()
        with patch.object(tools, "get_active_window_context", return_value={"hwnd": 8001, "process": "powershell.exe", "title": "Admin"}), \
             patch.object(tools, "_is_uipi_blocked", return_value=True):
            res = self._mgr.start("down")
        self.assertFalse(res["ok"])
        self.assertFalse(res["verified"])
        self.assertEqual(
            res["reason"],
            "Cannot scroll an Administrator window without running Mivi elevated.",
        )

    def test_config_reload_defaults_and_whisper_prompt(self) -> None:
        self.assertIn("auto_scroll", config.DEFAULT_CONFIG["features"])
        self.assertFalse(config.DEFAULT_CONFIG["features"]["auto_scroll"])
        self.assertEqual(config.DEFAULT_CONFIG["features"]["auto_scroll_default_speed"], 2)
        self.assertTrue(config.DEFAULT_CONFIG["features"]["auto_scroll_silent_adjustments"])
        for phrase in (
            "auto scroll",
            "stop scrolling",
            "scroll faster",
            "scroll slower",
            "pause scrolling",
            "resume scrolling",
        ):
            self.assertIn(phrase, config.DEFAULT_CONFIG["audio"]["whisper_prompt"])


if __name__ == "__main__":
    unittest.main()
