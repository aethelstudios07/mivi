"""Offline unit tests for Pass 3 speed, UX, overlay, tab-close, scroll, and PWA accuracy fixes."""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mivi.audio.audio_io as audio_io
import mivi.core.config as config
import mivi.core.fast_router as fast_router
import mivi.tools.auto_scroll as auto_scroll_mod
import mivi.tools.chrome_bridge as chrome_bridge
import mivi.tools.tools as tools


class Pass3TtsAndLatencyTests(unittest.TestCase):
    def test_short_routine_confirmations_bypass_network_edge_tts_and_timeout_is_1500ms(self) -> None:
        audio_io.clear_tts_cache()
        for phrase in (
            "Done",
            "Clicked 2",
            "Scrolled down",
            "Opened Chrome",
            "Closed tab",
            "Showing 5 numbers",
            "Numbers hidden",
            "Sleeping",
            "Listening",
        ):
            self.assertTrue(audio_io.is_routine_confirmation(phrase), phrase)

        self.assertFalse(audio_io.is_routine_confirmation("Here is a detailed summary of your quarterly revenue report."))

        player = audio_io.TTSPlayer()
        t0 = time.monotonic()
        with patch.object(config, "ROUTINE_CONFIRMATIONS_SILENT", True), \
             patch.object(player, "_synthesize_edge_tts") as edge_mock:
            player.speak("Showing 3 numbers.")
            player.speak("Opened Chrome.")
            player.speak("Clicked 2.")
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        edge_mock.assert_not_called()
        self.assertLess(elapsed_ms, 250.0)

        # Non-routine speech passes strict 1.5s timeout to _edge_tts_loop.run_coro and falls back cleanly.
        captured_timeouts: list[float] = []

        def fake_run_coro(coro, timeout=20.0):
            captured_timeouts.append(timeout)
            coro.close()
            raise TimeoutError("edge-tts timed out")

        with patch.object(config, "EDGE_TTS_TIMEOUT_MS", 1500), \
             patch.object(audio_io._edge_tts_loop, "run_coro", side_effect=fake_run_coro):
            out = player._synthesize_edge_tts("Longer dynamic reply text.", None)
        self.assertIsNone(out)
        self.assertEqual(captured_timeouts, [1.5])

    def test_default_silence_timeout_is_075_for_short_utterances(self) -> None:
        self.assertEqual(config.DEFAULT_CONFIG["audio"]["silence_timeout"], 0.75)
        self.assertEqual(config.DEFAULT_CONFIG["audio"]["edge_tts_timeout_ms"], 1500)
        self.assertTrue(config.DEFAULT_CONFIG["audio"]["routine_confirmations_silent"])


class Pass3OverlayPhoneticAndDomTests(unittest.TestCase):
    def test_active_overlay_phonetic_hide_and_click_homophones_and_no_google_search(self) -> None:
        with patch.dict(config.FEATURES, {"show_numbers": True}):
            for phrase in (
                "hide numbers",
                "height numbers",
                "high numbers",
                "hi numbers",
                "clear numbers",
                "remove numbers",
                "close numbers",
                "exit numbers",
            ):
                plan = fast_router.route_fast(phrase, number_overlay_visible=True)
                self.assertEqual(plan["actions"], [{"tool": "hide_numbers", "args": {}}], phrase)

            for phrase, expected in (
                ("click won", 1),
                ("press to", 2),
                ("tap too", 2),
                ("select for", 4),
                ("open ate", 8),
                ("click 3", 3),
            ):
                plan = fast_router.route_fast(phrase, number_overlay_visible=True)
                self.assertEqual(plan["actions"], [{"tool": "click_number", "args": {"index": expected}}], phrase)

            self.assertTrue(fast_router.is_likely_misheard_short_command("height numbers"))
            self.assertTrue(fast_router.is_likely_misheard_short_command("connect tab"))

    def test_content_js_high_contrast_yellow_badges_on_document_element(self) -> None:
        src = (ROOT / "chrome_extension" / "content.js").read_text(encoding="utf-8")
        self.assertIn("#FFE600", src)
        self.assertIn("#000000", src)
        self.assertIn("2px solid #000000", src)
        self.assertIn("z-index:2147483647", src)
        self.assertIn("position:fixed;top:0;left:0", src)
        self.assertIn("rootEl.appendChild(host)", src)

    def test_restricted_chrome_url_reports_unsupported_without_titlebar_fallback(self) -> None:
        import mivi.app as app_mod

        ctrl = object.__new__(app_mod.MiviController)
        ctrl._lock = threading.Lock()
        ctrl._shutting_down = False
        ctrl._session_id = 1
        ctrl._active_mode = False
        ctrl._active_deadline = 0.0
        ctrl._number_overlay = Mock()
        events: list[tuple] = []
        ctrl._pill = type("P", (), {
            "state_changed": type("S", (), {"emit": lambda _s, *a: events.append(a)})(),
            "emotion_requested": type("S", (), {"emit": lambda *_a: None})(),
            "collapse_requested": type("S", (), {"emit": lambda *_a: None})(),
        })()

        with patch.dict(config.FEATURES, {"show_numbers": True}), \
             patch.object(chrome_bridge, "is_connected", return_value=True), \
             patch.object(chrome_bridge, "show_dom_numbers", return_value=(False, "Active Chrome tab is not an http(s) webpage.")), \
             patch("mivi.tools.uia_tools.uia_list_elements") as uia_mock:
            ctrl._handle_number_overlay_command(
                "show_numbers", {}, transcript="show numbers",
                session_id=1, cancel_event=threading.Event(),
                active_window={"hwnd": 999, "process": "chrome.exe", "title": "New Tab - Google Chrome"},
                turn_saw_untrusted=False, from_text=True,
            )
        uia_mock.assert_not_called()
        self.assertTrue(any("not supported" in str(ev[2]).lower() or "aren't supported" in str(ev[2]).lower() for ev in events), events)


class Pass3TabCloseAndScrollTests(unittest.TestCase):
    def test_tab_close_commands_never_route_to_close_app(self) -> None:
        with patch.dict(config.PLUGINS, {"browser": True, "core_os": True}):
            for phrase in ("close all tabs", "close all open tabs", "close every tab"):
                plan = fast_router.route_fast(phrase)
                self.assertEqual(plan["actions"], [{"tool": "chrome_tab_action", "args": {"action": "close_all"}}], phrase)

            for phrase in (
                "close current tab",
                "close current open tab",
                "close this tab",
                "close the tab",
                "close the connect tab",
                "close tab",
            ):
                plan = fast_router.route_fast(phrase)
                self.assertEqual(plan["actions"], [{"tool": "chrome_tab_action", "args": {"action": "close_current"}}], phrase)

        # Verify background.js implements close_all_tabs and close_tab(current=true).
        node = shutil.which("node")
        self.assertIsNotNone(node)
        script = r"""
const fs = require('fs');
const src = fs.readFileSync('chrome_extension/background.js', 'utf8');
let removed = [];
const chrome = {
  storage: { local: { get: (_k, cb) => cb({}) } },
  alarms: { get: (_n, cb) => cb({}), create: () => {}, onAlarm: { addListener: () => {} } },
  runtime: { onInstalled: { addListener: () => {} }, onStartup: { addListener: () => {} }, onMessage: { addListener: () => {} } },
  windows: {
    getLastFocused: async () => ({ tabs: [{ id: 10, active: true }, { id: 11, active: false }] }),
  },
  tabs: {
    query: async () => [],
    remove: async (ids) => { removed.push(ids); },
  },
};
const wrapped = src + '\nglobalThis.__handleRpc = handleRpc;';
new Function('chrome', 'WebSocket', 'setInterval', 'clearInterval', 'setTimeout', 'clearTimeout', 'crypto', 'TextEncoder', wrapped)(
  chrome, class {}, () => 1, () => {}, () => 1, () => {}, {}, class {}
);
(async () => {
  const allRes = await globalThis.__handleRpc('close_all_tabs', {});
  if (!allRes.ok || allRes.closed !== 2) throw new Error('bad close_all_tabs: ' + JSON.stringify(allRes));
  const curRes = await globalThis.__handleRpc('close_tab', { current: true });
  if (!curRes.ok || curRes.id !== 10) throw new Error('bad close_tab current: ' + JSON.stringify(curRes));
  console.log('OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run([node, "-e", script], cwd=str(ROOT), capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("OK", proc.stdout)

    def test_keep_scrolling_routes_and_pause_or_stop_halts_worker(self) -> None:
        with patch.dict(config.FEATURES, {"auto_scroll": True}):
            for phrase, direction in (
                ("keep scrolling", "down"),
                ("keep scrolling down", "down"),
                ("keep scrolling up", "up"),
                ("scroll continuously", "down"),
                ("auto scroll", "down"),
            ):
                plan = fast_router.route_fast(phrase)
                self.assertEqual(
                    plan["actions"],
                    [{"tool": "auto_scroll", "args": {"action": "start", "direction": direction}}],
                    phrase,
                )
            self.assertEqual(
                fast_router.route_fast("pause", auto_scroll_active=True)["actions"],
                [{"tool": "auto_scroll", "args": {"action": "pause"}}],
            )
            self.assertEqual(
                fast_router.route_fast("stop", auto_scroll_active=True)["actions"],
                [{"tool": "auto_scroll", "args": {"action": "stop"}}],
            )

        self.assertEqual(auto_scroll_mod.SPEED_PROFILES[2]["native_interval"], 0.35)
        mgr = auto_scroll_mod.AutoScrollManager()
        with patch.dict(config.FEATURES, {"auto_scroll": True}), \
             patch.object(config, "FEATURE_AUTO_SCROLL", True), \
             patch.object(tools, "get_active_window_context", return_value={"hwnd": 4321, "process": "notepad.exe", "title": "Notes"}), \
             patch.object(tools, "_is_uipi_blocked", return_value=False), \
             patch.object(tools, "reposition_cursor_for_scroll", return_value=False), \
             patch.object(tools, "_send_wheel_event", return_value=1) as wheel_mock, \
             patch.object(auto_scroll_mod, "_get_foreground_hwnd", return_value=4321), \
             patch.object(auto_scroll_mod, "_is_escape_pressed", return_value=False), \
             patch.object(auto_scroll_mod, "_get_cursor_pos", return_value=None):
            res = mgr.start("down", speed=2)
            self.assertTrue(res["ok"])
            self.assertTrue(mgr.is_active())
            time.sleep(0.12)
            self.assertGreaterEqual(wheel_mock.call_count, 1)
            p_res = mgr.pause()
            self.assertTrue(p_res["ok"])
            self.assertTrue(mgr.get_state_data()["paused"])
            s_res = mgr.stop("user")
            self.assertTrue(s_res["ok"])
            self.assertFalse(mgr.is_active())


class Pass3GeminiPwaAndCloseChromeTests(unittest.TestCase):
    def test_type_text_gemini_pwa_keeps_focus_and_does_not_call_chrome_bridge(self) -> None:
        with patch.object(tools, "get_active_window_context", return_value={"hwnd": 500, "process": "gemini.exe", "title": "Gemini"}), \
             patch.object(chrome_bridge, "is_connected", return_value=True), \
             patch.object(chrome_bridge, "type_in_page") as bridge_type, \
             patch("mivi.tools.uia_tools.uia_fill_field", return_value=(True, "Filled 'Ask Gemini'.")) as uia_fill, \
             patch.object(tools, "focus_window") as focus_mock:
            ok, msg = tools.type_text("explain gravity", target="gemini")
        self.assertTrue(ok)
        self.assertIn("Typed:", msg)
        bridge_type.assert_not_called()
        focus_mock.assert_not_called()
        uia_fill.assert_called()

    def test_close_chrome_posts_wm_close_to_all_visible_windows_and_verifies_closure(self) -> None:
        import win32gui

        list_calls = [
            [(101, "YouTube - Google Chrome"), (102, "Docs - Google Chrome")],
            [],
        ]
        with patch("os.name", "nt"), \
             patch.object(tools, "_list_visible_chrome_windows", side_effect=list_calls), \
             patch.object(win32gui, "PostMessage") as post_mock, \
             patch.object(tools.time, "sleep"):
            ok, msg = tools.close_app("chrome")
        self.assertTrue(ok)
        self.assertIn("Closed 2 chrome window(s)", msg)
        self.assertEqual([c.args[:2] for c in post_mock.call_args_list], [(101, 0x0010), (102, 0x0010)])


if __name__ == "__main__":
    unittest.main()
