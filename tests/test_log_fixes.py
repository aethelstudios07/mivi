"""Offline regression tests for the 9 live runtime bug fixes from logs/mivi.log."""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mivi.audio.audio_io as audio_io
import mivi.tools.chrome_bridge as chrome_bridge
import mivi.core.config as config
import mivi.core.fast_router as fast_router
import mivi.core.llm_router as llm_router
import mivi.app as main
import mivi.tools.tools as tools


class LogFixesRegressionTests(unittest.TestCase):
    def tearDown(self) -> None:
        audio_io.reset_tts_circuit_breaker()

    def test_a_elevenlabs_402_trips_session_circuit_breaker(self) -> None:
        audio_io.reset_tts_circuit_breaker()
        player = audio_io.TTSPlayer()
        player.use_elevenlabs = True
        resp_402 = Mock(status_code=402, content=b"")

        with patch.object(audio_io, "ELEVENLABS_API_KEY", "test-el-key"), \
             patch.object(audio_io.requests, "post", return_value=resp_402) as post_fn, \
             patch.object(player, "_synthesize_edge_tts", return_value=b"mp3") as edge_fn, \
             patch.object(player, "_play_mp3") as play_fn, \
             self.assertLogs("mivi.audio", level="WARNING") as cm:
            player.speak("First reply")
            player.speak("Second reply")

        # HTTP 402 trips breaker on first call; 2nd call skips ElevenLabs completely.
        post_fn.assert_called_once()
        self.assertEqual(edge_fn.call_count, 2)
        self.assertEqual(play_fn.call_count, 2)
        self.assertIn("ElevenLabs disabled for session (HTTP 402 quota/billing)", "\n".join(cm.output))

    def test_b_voice_untrusted_list_tabs_speaks_and_still_guards_writes(self) -> None:
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer") as tts, \
             patch.object(main, "MiviPill"), patch.object(main, "WakeWordListener"), \
             patch.object(main, "BargeInListener"):
            tts.return_value.muted = False
            ctrl = main.MiviController(Mock())

        with patch.object(config, "SILENT_TEXT_REPLIES", True), \
             patch.object(
                 main,
                 "execute_action",
                 return_value=tools.ToolResult(True, "GitHub\nYouTube", untrusted=True),
             ), \
             patch.object(ctrl, "_speak_with_barge_in") as speak_fn:
            ctrl._process_text_command(
                "what tabs are open",
                ctrl._session_id,
                ctrl._active_cancel,
                from_text=False,
            )
        speak_fn.assert_called_once()

        # Typed command remains silent when SILENT_TEXT_REPLIES is True.
        with patch.object(config, "SILENT_TEXT_REPLIES", True), \
             patch.object(main, "execute_action", return_value=tools.ToolResult(True, "GitHub", untrusted=True)), \
             patch.object(ctrl, "_speak_with_barge_in") as speak_fn2:
            ctrl._process_text_command(
                "what tabs are open",
                ctrl._session_id,
                ctrl._active_cancel,
                from_text=True,
            )
        speak_fn2.assert_not_called()

        # Guardrail still blocks sensitive write actions after untrusted content.
        self.assertEqual(
            ctrl._requires_pending_confirmation("trash_file", {"path": "C:/x.txt"}, True),
            (True, "untrusted_content"),
        )

    def test_c_f8_during_quiet_room_air_returns_false_and_skips_stt(self) -> None:
        gate = Mock()
        gate.reset = Mock()
        gate.is_speech.return_value = (False, 0.02)
        gate.last_vad_prob = None
        gate.last_skipped_below_floor = True
        am = audio_io.AudioManager(speech_gate=gate)
        am.set_mode(audio_io.AudioMode.CAPTURING, active_wait=True)

        # Simulate quiet room air: max_rms=0.0013 (< min_voice_rms=0.0015), vad_chunks=0, speech_started=False.
        quiet_air = np.full((512, 1), 42, dtype=np.int16)  # ~0.00128 RMS
        with patch.object(config, "MIN_VOICE_RMS", 0.0015), \
             patch.object(config, "STT_MIN_RMS", 0.0012):
            for _ in range(20):
                am._on_audio(quiet_air, 512, None, None)
            self.assertFalse(am.has_captured_audio())
            self.assertIsNone(am.commit_capture())

            # Direct transcribe_audio call with vad_chunks=0 and max_rms=0.0013 skips STT.
            with patch.object(audio_io, "GROQ_API_KEY", "test-key"), \
                 patch.object(audio_io.requests, "post") as post_fn, \
                 self.assertLogs("mivi.audio", level="INFO") as cm:
                out = audio_io.transcribe_audio(b"RIFFwav", max_rms=0.0013, speech_started=False, vad_chunks=0)
            self.assertEqual(out, "")
            post_fn.assert_not_called()
            self.assertIn("Skipped STT (no speech detected)", "\n".join(cm.output))

    def test_d_scroll_bottom_and_top_via_fast_lane_and_tool(self) -> None:
        self.assertEqual(
            fast_router.route_fast("scroll to the bottom")["actions"],
            [{"tool": "scroll", "args": {"direction": "bottom"}}],
        )
        self.assertEqual(
            fast_router.route_fast("scroll to top")["actions"],
            [{"tool": "scroll", "args": {"direction": "top"}}],
        )
        self.assertEqual(
            fast_router.route_fast("page down")["actions"],
            [{"tool": "scroll", "args": {"direction": "page_down"}}],
        )
        with patch.object(tools.pyautogui, "hotkey") as hk, \
             patch.object(tools.pyautogui, "press") as pr:
            ok1, _ = tools.scroll("to the bottom")
            ok2, _ = tools.scroll("top")
            ok3, _ = tools.scroll("page_up")
        self.assertTrue(ok1 and ok2 and ok3)
        hk.assert_any_call("ctrl", "end")
        hk.assert_any_call("ctrl", "home")
        pr.assert_called_once_with("pageup")

    def test_e_word_tabs_are_open_routes_to_list_chrome_tabs_never_close(self) -> None:
        for phrase in ("Word tabs are open.", "What tabs are open?", "Which tabs are open"):
            with self.subTest(phrase=phrase):
                plan = fast_router.route_fast(phrase)
                self.assertEqual(plan["actions"], [{"tool": "list_chrome_tabs", "args": {}}])
        # Safety check blocks destructive tools on interrogative phrases without destructive verb.
        self.assertTrue(main.is_interrogative_without_destructive_verb("Word tabs are open."))
        self.assertFalse(main.is_interrogative_without_destructive_verb("Close Chrome"))

    def test_f_switch_window_routes_previous_window_and_focus_window_rejects_generic(self) -> None:
        self.assertEqual(
            fast_router.route_fast("Switch window.")["actions"],
            [{"tool": "previous_window", "args": {}}],
        )
        self.assertEqual(
            fast_router.route_fast("Next window")["actions"],
            [{"tool": "previous_window", "args": {}}],
        )
        focus_generic = fast_router.route_fast("Focus window.")
        self.assertEqual(focus_generic["actions"], [])
        self.assertIn("Which app", focus_generic["reply"])

        ok, msg = tools.focus_window("window")
        self.assertFalse(ok)
        self.assertIn("Which app", msg)

    def test_g_paste_screenshot_gemini_reuses_clipboard_and_focuses_composer(self) -> None:
        call_order: list[str] = []

        def fake_focus_input(target=None):
            call_order.append(f"focus_input:{target}")
            return True, {"ok": True}

        def fake_hotkey(*keys):
            call_order.append(f"hotkey:{'+'.join(keys)}")

        with patch.object(tools, "_clipboard_has_image", return_value=True), \
             patch.object(tools, "take_screenshot") as take_fn, \
             patch.object(tools, "switch_app", return_value=(True, "Switched to Chrome")), \
             patch.object(chrome_bridge, "is_connected", return_value=True), \
             patch.object(chrome_bridge, "focus_input", side_effect=fake_focus_input), \
             patch.object(tools, "_verify_foreground_for_input", return_value=(True, "", {"process": "chrome.exe", "title": "Gemini", "hwnd": 7})), \
             patch.object(tools.pyautogui, "hotkey", side_effect=fake_hotkey), \
             patch.object(tools.time, "sleep"):
            ok, msg = tools.paste_screenshot(target="gemini")

        self.assertTrue(ok)
        self.assertEqual(msg, "Pasted")
        take_fn.assert_not_called()
        self.assertEqual(call_order, ["focus_input:gemini", "hotkey:ctrl+v"])

    def test_h_chrome_extension_parity_includes_focus_input(self) -> None:
        bg_src = (ROOT / "chrome_extension" / "background.js").read_text(encoding="utf-8")
        content_src = (ROOT / "chrome_extension" / "content.js").read_text(encoding="utf-8")
        bridge_src = (ROOT / "mivi" / "tools" / "chrome_bridge.py").read_text(encoding="utf-8")
        self.assertIn('"focus_input"', bg_src)
        self.assertIn('message.action === "focus_input"', content_src)
        self.assertIn('self._bridge_instance.call' if 'self._bridge_instance' in bridge_src else '"focus_input"', bridge_src)
        self.assertIn("claude.ai", content_src)
        self.assertIn("web.whatsapp.com", content_src)
        self.assertTrue(
            {"what tabs are open", "which tabs are open", "switch window", "scroll to the bottom", "paste screenshot"}.issubset(
                {s.strip().lower() for s in config.WHISPER_PROMPT.split(",")}
            )
        )

    def test_llm_400_model_cooldown(self) -> None:
        llm_router._model_400_streaks.clear()
        llm_router._model_cooldowns.clear()
        calls: list[str] = []

        class BadRequestError(Exception):
            status_code = 400

        def fake_call(model: str):
            calls.append(model)
            if model == "m1":
                raise BadRequestError("tool_use_failed bad json")
            return {"reply": "ok", "actions": []}

        # First 2 calls hit m1 twice (placing m1 on 180s cooldown) and succeed via m2.
        llm_router._try_models("Groq", ("m1", "m2"), fake_call)
        llm_router._try_models("Groq", ("m1", "m2"), fake_call)
        calls.clear()
        llm_router._try_models("Groq", ("m1", "m2"), fake_call)
        self.assertEqual(calls, ["m2"])
        llm_router._model_400_streaks.clear()
        llm_router._model_cooldowns.clear()

    def test_start_menu_hijack_prevented_and_site_tab_precedence(self) -> None:
        self.assertEqual(
            fast_router.route_fast("Open Yotube.")["actions"],
            [{"tool": "open_url", "args": {"url": "https://www.youtube.com/"}}],
        )
        self.assertEqual(
            fast_router.route_fast("Open Yotube in Chrome.")["actions"],
            [{"tool": "open_url", "args": {"url": "https://www.youtube.com/"}}],
        )
        self.assertEqual(
            fast_router.route_fast("Open new tab in Chrome.")["actions"],
            [{"tool": "chrome_tab_action", "args": {"action": "new"}}],
        )
        self.assertEqual(
            fast_router.route_fast("Type youtube.com and send.")["actions"],
            [{"tool": "open_url", "args": {"url": "https://youtube.com"}}],
        )
        self.assertEqual(tools._sanitize_target_hint("[active_window]"), "")
        self.assertEqual(tools._sanitize_target_hint("active window"), "")

        # Unknown app MUST fail cleanly without calling open_via_start_search.
        import mivi.tools.native_apps as native_apps
        with patch.object(native_apps, "find_start_app", return_value=None), \
             patch.object(native_apps, "find_shortcut", return_value=None), \
             patch.object(native_apps, "open_via_start_search") as start_fn, \
             patch.object(tools.shutil, "which", return_value=None):
            res = tools.open_app("xyzzy non existent")
        self.assertFalse(res["ok"])
        self.assertFalse(res["verified"])
        self.assertIn("not found", res["reason"].lower())
        start_fn.assert_not_called()

    def test_youtube_player_controls_routing_and_schema_cap(self) -> None:
        import mivi.core.tool_registry as tool_registry

        cases = {
            "minimize this video": [{"tool": "youtube_control", "args": {"action": "miniplayer"}}],
            "theater mode": [{"tool": "youtube_control", "args": {"action": "theater"}}],
            "skip ad": [{"tool": "youtube_control", "args": {"action": "skip_ad"}}],
            "forward 15 seconds": [{"tool": "youtube_control", "args": {"action": "seek_relative", "value": 15}}],
            "speed 1.5x": [{"tool": "youtube_control", "args": {"action": "speed", "value": 1.5}}],
            "play the second video": [{"tool": "play_youtube_index", "args": {"index": 2}}],
        }
        for phrase, expected in cases.items():
            with self.subTest(phrase=phrase):
                plan = fast_router.route_fast(phrase)
                self.assertIsNotNone(plan)
                self.assertEqual(plan["actions"], expected)
                doms = tool_registry.select_tool_domains(phrase)
                tmap = tool_registry.get_tool_map_for_domains(doms, transcript=phrase)
                self.assertLessEqual(len(tmap), 16)

    def test_session_continue_source_tag_logged(self) -> None:
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer") as tts, \
             patch.object(main, "MiviPill"), patch.object(main, "WakeWordListener"), \
             patch.object(main, "BargeInListener"):
            tts.return_value.muted = True
            ctrl = main.MiviController(Mock())
        with patch.object(ctrl, "start_active_listen", return_value=True) as start_fn:
            ctrl._start_active_listen(reset_timer=False)
            ctrl._start_active_listen(reset_timer=True)
        self.assertEqual(start_fn.call_args_list[0].kwargs, {"source": "session_continue", "reset_timer": False})
        self.assertEqual(start_fn.call_args_list[1].kwargs, {"source": "f8", "reset_timer": True})


if __name__ == "__main__":
    unittest.main()
