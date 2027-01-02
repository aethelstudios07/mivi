"""Offline unit tests for Pass 4 STT prompt biasing, Groq RPM guard, WebView2 UIA, routing, and TTS disk cache."""

from __future__ import annotations

import ctypes
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mivi.audio.audio_io as audio_io
import mivi.core.config as config
import mivi.core.fast_router as fast_router
import mivi.tools.tools as tools
import mivi.tools.uia_tools as uia_tools


class Pass4SttPromptAndRpmTests(unittest.TestCase):
    def setUp(self) -> None:
        audio_io.reset_stt_cooldowns()

    def tearDown(self) -> None:
        audio_io.reset_stt_cooldowns()

    def test_groq_stt_multipart_payload_includes_configured_stt_prompt(self) -> None:
        fake_resp = Mock(status_code=200, text='{"text":"Open YouTube."}')
        fake_resp.json.return_value = {"text": "Open YouTube."}
        sample_prompt = (
            "Open YouTube, open Chrome, focus Gemini, Chakho, Aethel Studios, "
            "show numbers, hide numbers, keep scrolling, pause scroll."
        )
        self.assertLessEqual(len(config.DEFAULT_CONFIG["audio"]["stt_prompt"].split()), 180)
        with patch.object(audio_io, "GROQ_API_KEY", "gsk_fake_key_123456"), \
             patch.object(config, "STT_PROMPT", sample_prompt), \
             patch.object(audio_io.requests, "post", return_value=fake_resp) as post_mock:
            out = audio_io._transcribe_groq_provider(b"RIFF\x00\x00\x00\x00WAVE", "groq_turbo", "whisper-large-v3-turbo")
        self.assertEqual(out, "Open YouTube.")
        self.assertEqual(post_mock.call_args.kwargs["data"]["prompt"], sample_prompt)

    def test_groq_sliding_window_routes_turbo_to_large_at_8_rpm_without_429(self) -> None:
        calls: list[tuple[str, str]] = []

        def fake_groq(_wav, provider_key, model_name):
            calls.append((provider_key, model_name))
            audio_io._record_groq_request(provider_key)
            return "ok"

        wav = b"RIFF" + b"\x00" * 400
        with patch.object(config, "STT_ORDER", ["groq_turbo", "groq_large", "gemini_transcribe"]), \
             patch.object(audio_io, "_transcribe_groq_provider", side_effect=fake_groq), \
             self.assertLogs("mivi.audio", level="INFO") as cm:
            for _ in range(9):
                res = audio_io.transcribe_audio(wav, max_rms=0.02, speech_started=True)
                self.assertEqual(res, "ok")

        turbo_calls = [c for c in calls if c[0] == "groq_turbo"]
        large_calls = [c for c in calls if c[0] == "groq_large"]
        self.assertEqual(len(turbo_calls), 8)
        self.assertEqual(len(large_calls), 1)
        self.assertTrue(
            any("proactively routing to groq_large" in line for line in cm.output),
            cm.output,
        )


class Pass4WebView2UiaAndRoutingTests(unittest.TestCase):
    def test_uia_list_elements_walks_child_renderer_and_rejects_titlebar_only_fallback(self) -> None:
        class _Rect:
            def __init__(self, l, t, r, b):
                self.left, self.top, self.right, self.bottom = l, t, r, b

        class _Node:
            def __init__(self, name, ctype, rect, children=None, auto_id=""):
                self.Name = name
                self.ControlTypeName = ctype
                self.BoundingRectangle = _Rect(*rect)
                self._children = list(children or [])
                self.AutomationId = auto_id
                self.IsOffscreen = False
                self.IsEnabled = True

            def GetChildren(self):
                return self._children

        # Case 1: Renderer child HWND exposes real client controls; host frame exposes only caption buttons.
        host_only_tb = _Node("Gemini", "WindowControl", (0, 0, 1200, 800), [
            _Node("TitleBar", "TitleBarControl", (0, 0, 1200, 36), [
                _Node("Minimize", "ButtonControl", (1050, 4, 1090, 32), auto_id="Minimize"),
                _Node("Maximize", "ButtonControl", (1095, 4, 1135, 32), auto_id="Maximize"),
                _Node("Close", "ButtonControl", (1140, 4, 1180, 32), auto_id="Close"),
            ]),
        ])
        renderer_root = _Node("WebContent", "DocumentControl", (0, 36, 1200, 800), [
            _Node("Ask Gemini", "EditControl", (200, 650, 900, 720)),
        ])

        fake_auto = Mock()
        fake_auto.ControlFromHandle.side_effect = lambda h: renderer_root if h == 300 else host_only_tb
        cm = Mock()
        cm.__enter__ = Mock(return_value=None)
        cm.__exit__ = Mock(return_value=False)
        fake_auto.UIAutomationInitializerInThread.return_value = cm

        # Hierarchy: 100 (host Chrome_WidgetWin_1) -> 200 (Chrome_WidgetWin_1) -> 300 (Chrome_RenderWidgetHostHWND)
        classes = {100: "Chrome_WidgetWin_1", 200: "Chrome_WidgetWin_1", 300: "Chrome_RenderWidgetHostHWND"}
        parents = {300: 200, 200: 100, 100: 0}
        fake_win32gui = Mock()
        fake_win32gui.GetClassName.side_effect = lambda h: classes.get(h, "")
        fake_win32gui.GetParent.side_effect = lambda h: parents.get(h, 0)
        fake_win32gui.EnumChildWindows.side_effect = lambda _h, cb, _p: (cb(200, None), cb(300, None))

        with patch("os.name", "nt"), \
             patch.dict(sys.modules, {"uiautomation": fake_auto, "win32gui": fake_win32gui}), \
             patch.object(ctypes.windll.user32, "SendMessageTimeoutW", return_value=1) as sm_mock:
            items = uia_tools.uia_list_elements(hwnd=100, limit=10, timeout_seconds=1.5)

        self.assertEqual([i["name"] for i in items], ["Ask Gemini"])
        # Renderer child 300 was woken and walked directly FIRST.
        self.assertEqual(sm_mock.call_args_list[0].args[0], 300)
        self.assertEqual(fake_auto.ControlFromHandle.call_args_list[0].args[0], 300)

        # Case 2: After waking renderer child, zero real client controls -> return [] (never 3 titlebar badges).
        empty_renderer = _Node("WebContent", "DocumentControl", (0, 36, 1200, 800), [])
        fake_auto.ControlFromHandle.side_effect = lambda h: empty_renderer if h == 300 else host_only_tb
        with patch("os.name", "nt"), \
             patch.dict(sys.modules, {"uiautomation": fake_auto, "win32gui": fake_win32gui}), \
             patch.object(ctypes.windll.user32, "SendMessageTimeoutW", return_value=1), \
             self.assertLogs("mivi.uia", level="INFO") as cm_uia:
            items_empty = uia_tools.uia_list_elements(hwnd=100, limit=10, timeout_seconds=1.5)
        self.assertEqual(items_empty, [])
        self.assertTrue(uia_tools.last_walk_was_chromium_blocked())
        self.assertTrue(any("child_classes=" in line for line in cm_uia.output), cm_uia.output)

    def test_fast_router_switch_tab_switch_app_and_pause_scroll(self) -> None:
        with patch.dict(config.PLUGINS, {"browser": True, "core_os": True}), \
             patch.dict(config.FEATURES, {"auto_scroll": True}):
            self.assertEqual(
                fast_router.route_fast("switch tab")["actions"],
                [{"tool": "chrome_tab_action", "args": {"action": "next"}}],
            )
            self.assertEqual(
                fast_router.route_fast("next tab")["actions"],
                [{"tool": "chrome_tab_action", "args": {"action": "next"}}],
            )
            self.assertEqual(
                fast_router.route_fast("previous tab")["actions"],
                [{"tool": "chrome_tab_action", "args": {"action": "prev"}}],
            )
            self.assertEqual(
                fast_router.route_fast("switch chrome")["actions"],
                [{"tool": "switch_app", "args": {"name": "chrome"}}],
            )
            self.assertEqual(
                fast_router.route_fast("switch gemini")["actions"],
                [{"tool": "switch_app", "args": {"name": "gemini"}}],
            )
            self.assertEqual(
                fast_router.route_fast("switch to gemini")["actions"],
                [{"tool": "switch_app", "args": {"name": "gemini"}}],
            )
            for phrase in ("pause scroll", "stop scroll", "stop scrolling", "pause scrolling"):
                self.assertEqual(
                    fast_router.route_fast(phrase)["actions"],
                    [{"tool": "auto_scroll", "args": {"action": "stop"}}],
                    phrase,
                )
            for phrase in ("pause", "stop"):
                self.assertEqual(
                    fast_router.route_fast(phrase, auto_scroll_active=True)["actions"],
                    [{"tool": "auto_scroll", "args": {"action": "stop"}}],
                    phrase,
                )

    def test_open_app_focuses_existing_window_and_retries_before_unverified(self) -> None:
        fake_win32 = Mock()
        fake_win32.GetForegroundWindow.return_value = 999  # stays on wrong window
        fake_win32.GetWindowText.return_value = "Notepad"
        with patch("os.name", "nt"), \
             patch.dict(sys.modules, {"win32gui": fake_win32}), \
             patch.object(tools, "_find_best_hwnd", return_value=(777, "Gemini")), \
             patch.object(tools, "_unlock_and_focus_hwnd") as focus_mock, \
             patch.object(tools.time, "sleep"):
            res = tools.open_app("gemini")
        self.assertFalse(res.ok)
        self.assertFalse(res.verified)
        self.assertGreaterEqual(focus_mock.call_count, 2)  # initial + retry

        # When existing window gains focus, open_app returns verified True immediately.
        fake_win32.GetForegroundWindow.return_value = 777
        fake_win32.GetWindowText.return_value = "Gemini"
        with patch("os.name", "nt"), \
             patch.dict(sys.modules, {"win32gui": fake_win32}), \
             patch.object(tools, "_find_best_hwnd", return_value=(777, "Gemini")), \
             patch.object(tools, "_unlock_and_focus_hwnd") as focus_ok:
            res_ok = tools.open_app("gemini")
        self.assertTrue(res_ok.ok)
        self.assertTrue(res_ok.verified)
        focus_ok.assert_called_once_with(777)


class Pass4TtsPersistentCacheTests(unittest.TestCase):
    def test_prewarm_skips_network_synthesis_when_cached_files_exist_on_data_tts_cache(self) -> None:
        self.assertTrue(str(config.DEFAULT_CONFIG["audio"]["tts_cache_dir"]).replace("\\", "/").endswith("data/tts_cache"))
        audio_io.clear_tts_cache()
        with tempfile.TemporaryDirectory() as tmp:
            cdir = Path(tmp) / "data" / "tts_cache"
            cdir.mkdir(parents=True)
            player = audio_io.TTSPlayer()
            voice = player._voice_for_provider("edge_tts")
            k1 = audio_io.tts_cache_key("edge_tts", voice, "default", "Done.")
            (cdir / f"{k1}.mp3").write_bytes(b"CACHED_DONE")

            with patch.object(config, "TTS_CACHE_ENABLED", True), \
                 patch.object(player, "_synthesize_edge_tts", return_value=b"NEW_AUDIO") as edge_mock, \
                 self.assertLogs("mivi.audio", level="INFO") as cm:
                warmed = player.prewarm_cache(
                    phrases=("Done.", "Numbers hidden."),
                    cache_dir=cdir,
                )
            self.assertEqual(warmed, 1)
            edge_mock.assert_called_once()
            self.assertEqual(edge_mock.call_args.args[0], "Numbers hidden.")
            self.assertTrue(any("loaded 1 phrase(s) from disk; pre-warmed 1 missing phrase(s)" in l for l in cm.output), cm.output)

            # Second restart with empty RAM cache skips network edge-tts completely.
            audio_io.clear_tts_cache()
            with patch.object(config, "TTS_CACHE_ENABLED", True), \
                 patch.object(player, "_synthesize_edge_tts") as edge_mock2:
                warmed2 = player.prewarm_cache(
                    phrases=("Done.", "Numbers hidden."),
                    cache_dir=cdir,
                )
            self.assertEqual(warmed2, 0)
            edge_mock2.assert_not_called()


if __name__ == "__main__":
    unittest.main()
