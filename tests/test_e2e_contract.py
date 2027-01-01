"""End-to-end contract tests: VAD floor, barge-in grace, TTS gating, strict tool contracts, Chrome bridge parity, and router caps."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

_BOOTSTRAP_ROOT = Path(__file__).resolve().parent.parent
if str(_BOOTSTRAP_ROOT) not in sys.path:
    sys.path.insert(0, str(_BOOTSTRAP_ROOT))

from mivi.core.paths import PROJECT_ROOT as ROOT

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

import mivi.audio.audio_io as audio_io
import mivi.tools.chrome_bridge as chrome_bridge
import mivi.tools.chrome_control as chrome_control
import mivi.core.config as config
import mivi.core.fast_router as fast_router
import mivi.core.llm_router as llm_router
import mivi.app as main
import mivi.tools.native_apps as native_apps
import mivi.core.tool_registry as tool_registry
import mivi.tools.tools as tools
from mivi.ui.ui_pill import MiviPill


class AudioVadAndRecoveryContractTests(unittest.TestCase):
    def test_low_rms_speech_runs_silero_vad_and_logs_max_vad_prob(self) -> None:
        old_ambient = audio_io.get_ambient_rms()
        old_min = config.MIN_VOICE_RMS
        old_mult = config.AMBIENT_MULTIPLIER
        try:
            config.MIN_VOICE_RMS = 0.002
            config.AMBIENT_MULTIPLIER = 1.5
            audio_io.set_ambient_rms(0.0008)  # max(0.002, 0.0012) == 0.002
            self.assertAlmostEqual(audio_io.get_proximity_floor(), 0.002, places=4)

            fake_vad = Mock()
            fake_vad.probability.return_value = 0.87
            gate = audio_io.SpeechGate(vad=fake_vad, threshold=0.55)
            am = audio_io.AudioManager(speech_gate=gate)
            am.set_mode(audio_io.AudioMode.CAPTURING, active_wait=True)

            # RMS ~0.0030 (80..100 int16 amplitude) — previously skipped by 0.015 floor!
            low_voice = np.full((512, 1), 100, dtype=np.int16)
            am._on_audio(low_voice, 512, None, None)

            fake_vad.probability.assert_called_once()
            self.assertTrue(am.has_speech)
            diag = am.capture_diagnostics()
            self.assertAlmostEqual(diag["max_vad_prob"], 0.87, places=2)

            # Silence auto-submit after 1.1s non-speech logs max_vad_prob.
            am._cap_last_voice = time.monotonic() - 1.2
            with self.assertLogs("mivi.audio", level="INFO") as cm:
                submitted = am.wait_for_silence(threading.Event())
            self.assertTrue(submitted)
            self.assertIn("max_vad_prob=0.870", "\n".join(cm.output))
        finally:
            config.MIN_VOICE_RMS = old_min
            config.AMBIENT_MULTIPLIER = old_mult
            audio_io.set_ambient_rms(old_ambient)

    def test_ambient_adapts_from_speech_and_low_prob_noise(self) -> None:
        old_ambient = audio_io.get_ambient_rms()
        try:
            audio_io.set_ambient_rms(0.01)
            audio_io._speech_rms_ema = 0.0
            # Quiet speech at RMS 0.006 should cap ambient downward so floor never blocks speech.
            audio_io.update_ambient_from_speech(0.006, is_speech=True, vad_prob=0.92)
            self.assertLessEqual(audio_io.get_ambient_rms(), 0.006 * 0.45 + 1e-6)
        finally:
            audio_io.set_ambient_rms(old_ambient)

    def test_barge_in_ignores_first_400ms_after_tts_start(self) -> None:
        self.assertGreaterEqual(config.BARGE_IN_GRACE_SECONDS, 0.40)
        am = audio_io.AudioManager()
        fired = threading.Event()
        am.set_mode(audio_io.AudioMode.BARGE_IN, barge_cb=fired.set)
        am.notify_tts_started()

        loud = np.full((512, 1), 6000, dtype=np.int16)
        # Immediately after TTS start (within 400ms): must be ignored.
        for _ in range(5):
            am._on_audio(loud, 512, None, None)
        self.assertFalse(fired.wait(0.05))

        # After 400ms grace elapses: 3 loud frames trigger barge-in.
        am._barge_started_at = time.monotonic() - 0.45
        for _ in range(3):
            am._on_audio(loud, 512, None, None)
        self.assertTrue(fired.wait(1.0))

    def test_stream_recovery_cooldown_and_overflow_tolerance(self) -> None:
        am = audio_io.AudioManager()
        am._last_recovery_at = time.monotonic()
        am._recovery_cooldown_s = 4.0
        with patch.object(am, "_open_stream", return_value=True) as open_fn:
            # Inside cooldown -> must NOT reopen!
            self.assertFalse(am._recover_stream_if_needed("transient"))
            open_fn.assert_not_called()

            # Past cooldown -> reopens cleanly under _stream_lock.
            am._last_recovery_at = time.monotonic() - 5.0
            self.assertTrue(am._recover_stream_if_needed("stalled"))
            open_fn.assert_called_once()

        # Isolated input_overflow status does NOT trip _stream_error.
        quiet = np.zeros((512, 1), dtype=np.int16)
        overflow = SimpleNamespace(input_overflow=True, input_underflow=False)
        am._on_audio(quiet, 512, None, overflow)
        self.assertFalse(am._stream_error.is_set())


class PillAndTtsPolicyContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_pill_listening_has_no_f8_to_send_and_optional_rec_badge(self) -> None:
        pill = MiviPill(settings=Mock())
        try:
            with patch.object(config, "SHOW_REC_BADGE", False):
                pill._apply_state("listening", "", "")
                self.assertEqual(pill._status_text, "")
                self.assertEqual(pill._to_header, (136.0, 48.0))
                self.assertFalse(pill.grab().isNull())
            with patch.object(config, "SHOW_REC_BADGE", True):
                pill._apply_state("listening", "", "")
                self.assertEqual(pill._to_header, (158.0, 48.0))
                self.assertFalse(pill.grab().isNull())
        finally:
            pill.hide_tray()
            pill.close()

    def test_tts_policy_allows_voice_untrusted_and_blocks_silent_text(self) -> None:
        with patch.object(config, "SILENT_TEXT_REPLIES", True):
            self.assertFalse(main.should_speak_reply(from_text=True, untrusted=False))
            self.assertFalse(main.should_speak_reply(from_text=True, untrusted=True))
            self.assertTrue(main.should_speak_reply(from_text=False, untrusted=True))
            self.assertTrue(main.should_speak_reply(from_text=False, untrusted=False))
            self.assertTrue(main.should_speak_reply(from_text=False, untrusted=True, is_confirmation=True))


class StrictToolContractAndFocusTests(unittest.TestCase):
    def test_tool_result_contract_and_failed_or_unverified_never_ok(self) -> None:
        # Unverified dict result MUST coerce ok=False.
        unverified = tools.normalize_tool_result(
            "play_youtube_index",
            {"ok": True, "verified": False, "reason": "Video paused.", "data": {"paused": True}},
        )
        self.assertFalse(unverified.ok)
        self.assertFalse(unverified.verified)
        self.assertEqual(unverified["ok"], False)
        self.assertEqual(unverified["verified"], False)
        self.assertEqual(unverified["reason"], "Video paused.")
        self.assertEqual(unverified["data"], {"paused": True})
        self.assertEqual(set(unverified.to_dict().keys()), {"ok", "verified", "reason", "data", "untrusted"})

        # Failed dispatch never returns ok=True.
        res = tools.execute_action("nonexistent_tool_xyz", {})
        self.assertFalse(res.ok)
        self.assertFalse(res.verified)
        self.assertTrue(res.reason)
        self.assertEqual(set(res.to_dict().keys()), {"ok", "verified", "reason", "data", "untrusted"})

    def test_anti_hallucination_guard_retries_and_never_speaks_fake_success(self) -> None:
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer") as tts, \
             patch.object(main, "MiviPill"), patch.object(main, "WakeWordListener"), \
             patch.object(main, "BargeInListener"):
            tts.return_value.muted = False
            ctrl = main.MiviController(Mock())

        for utterance in (
            "Look at my screen and play the second video.",
            "Open Chrome",
            "Switch profile",
        ):
            with self.subTest(utterance=utterance):
                with patch.object(main, "route_fast", return_value=None), \
                     patch.object(
                         main,
                         "route_command",
                         return_value={"reply": "Playing the second video now!", "actions": []},
                     ) as route_fn, \
                     patch.object(ctrl, "_speak_with_barge_in") as speak_fn, \
                     self.assertLogs("mivi", level="ERROR") as cm:
                    ctrl._process_text_command(utterance, ctrl._session_id, ctrl._active_cancel, from_text=False)
                # Initial call + exactly 1 retry with retry_hint.
                self.assertEqual(route_fn.call_count, 2)
                self.assertTrue(route_fn.call_args.kwargs.get("retry_hint"))
                self.assertIn("LLM returned zero actions for imperative command", "\n".join(cm.output))
                spoken = speak_fn.call_args.args[0]
                self.assertEqual(spoken, "I couldn't execute that action.")
                self.assertNotIn("Playing the second video now", spoken)

    def test_main_never_logs_ok_or_speaks_done_when_unverified_or_failed(self) -> None:
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer") as tts, \
             patch.object(main, "MiviPill"), patch.object(main, "WakeWordListener"), \
             patch.object(main, "BargeInListener"):
            tts.return_value.muted = False
            ctrl = main.MiviController(Mock())

        unverified = tools.ToolResult(
            True,
            "Chrome opened, but it isn't focused yet.",
            verified=False,
            reason="Chrome opened, but it isn't focused yet.",
        )
        with patch.object(main, "execute_action", return_value=unverified), \
             patch.object(ctrl, "_speak_with_barge_in") as speak_fn, \
             self.assertLogs("mivi", level="INFO") as cm:
            ctrl._process_text_command("open chrome", ctrl._session_id, ctrl._active_cancel, from_text=False)

        joined = "\n".join(cm.output)
        self.assertNotIn("open_app -> OK", joined)
        self.assertIn("UNVERIFIED", joined)
        spoken = speak_fn.call_args.args[0]
        self.assertNotEqual(spoken, "Done.")
        self.assertIn("isn't focused yet", spoken)

    def test_foreground_check_blocks_ctrl_v_on_mivi_or_wrong_process(self) -> None:
        with patch.object(tools, "os") as fake_os, \
             patch.object(tools, "get_active_window_context", return_value={"title": "Mivi", "process": "python.exe", "hwnd": 123}):
            fake_os.name = "posix"
            fake_os.getpid.return_value = 999
            # Non-nt path skips win32 check; verify target_hint mismatch blocks wrong process!
            ok, reason, _ = tools._verify_foreground_for_input(target_hint="gemini")
            self.assertFalse(ok)
            self.assertIn("Refused to send input", reason)

            ok2, reason2, _ = tools._verify_foreground_for_input(expected_hwnd=456)
            self.assertFalse(ok2)
            self.assertIn("expected target window", reason2)


class ChromeBridgeParityAndProfileTests(unittest.TestCase):
    def test_bridge_method_parity_with_background_and_content_js(self) -> None:
        bg_src = (ROOT / "chrome_extension" / "background.js").read_text(encoding="utf-8")
        content_src = (ROOT / "chrome_extension" / "content.js").read_text(encoding="utf-8")
        bridge_src = (ROOT / "mivi" / "tools" / "chrome_bridge.py").read_text(encoding="utf-8")

        bg_methods = set(re.findall(r'method\s*===\s*"([a-z_]+)"', bg_src))
        content_actions = set(re.findall(r'message\.action\s*===\s*"([a-z_]+)"', content_src))
        bridge_calls = set(re.findall(r'\.call\(\s*"([a-z_]+)"', bridge_src))

        required = {
            "list_tabs",
            "switch_tab",
            "close_tab",
            "new_tab",
            "click_dom_target",
            "focus_input",
            "type_in_page",
            "get_page_summary_text",
            "list_profiles",
            "switch_chrome_profile",
            "play_youtube_index",
            "youtube_control",
            "show_dom_numbers",
            "click_dom_number",
            "hide_dom_numbers",
            "auto_scroll_start",
            "auto_scroll_update",
            "auto_scroll_stop",
        }
        self.assertTrue(required.issubset(bg_methods), f"Missing in background.js: {required - bg_methods}")
        self.assertTrue(required.issubset(bridge_calls), f"Missing in chrome_bridge.py: {required - bridge_calls}")
        self.assertTrue(
            {
                "focus_input",
                "type_in_page",
                "click_dom_target",
                "get_page_summary_text",
                "play_youtube_index",
                "youtube_control",
                "show_dom_numbers",
                "click_dom_number",
                "hide_dom_numbers",
                "auto_scroll_start",
                "auto_scroll_update",
                "auto_scroll_stop",
            }.issubset(content_actions)
        )
        # Ensure manifest has broad http/https host_permissions + declarative content_scripts.
        manifest = json.loads((ROOT / "chrome_extension" / "manifest.json").read_text(encoding="utf-8"))
        self.assertTrue(
            {"http://*/*", "https://*/*"}.issubset(set(manifest.get("host_permissions") or [])),
            f"Missing host_permissions in manifest.json: {manifest.get('host_permissions')}",
        )
        cs_matches = {m for entry in (manifest.get("content_scripts") or []) for m in (entry.get("matches") or [])}
        self.assertTrue({"http://*/*", "https://*/*"}.issubset(cs_matches))
        # Ensure ad/Shorts filtering, visual row-bucket sorting, and playback verification exist in content.js.
        self.assertIn("ytd-ad-slot-renderer", content_src)
        self.assertIn("ytd-reel-shelf-renderer", content_src)
        self.assertIn("yt-lockup-view-model", content_src)
        self.assertIn("ytm-shorts-lockup-view-model", content_src)
        self.assertIn("anchorTop", content_src)
        self.assertIn("currentTime > 0 || !paused", content_src)

    def test_list_and_switch_chrome_profile_and_youtube_verification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            local_state = data_dir / "Local State"
            local_state.write_text(
                json.dumps({
                    "profile": {
                        "last_used": "Default",
                        "info_cache": {
                            "Default": {"name": "Personal", "user_name": "me@example.com"},
                            "Profile 1": {"name": "Work", "user_name": "work@example.com"},
                        },
                    }
                }),
                encoding="utf-8",
            )
            with patch.object(chrome_control, "_chrome_user_data_dir", return_value=data_dir):
                listed = chrome_control.list_profiles()
                self.assertTrue(listed["ok"])
                self.assertEqual(len(listed["data"]["profiles"]), 2)

                missing = chrome_control.switch_chrome_profile("Nonexistent")
                self.assertFalse(missing["ok"])
                self.assertFalse(missing["verified"])
                self.assertIn("not found", missing["reason"])

        fake_bridge = Mock()
        fake_bridge.is_connected.return_value = True
        fake_bridge.play_youtube_index.return_value = (True, {"ok": True, "verified": True, "label": "Demo", "currentTime": 1.5})
        with patch.object(chrome_control, "_bridge", return_value=fake_bridge):
            yt = chrome_control.play_youtube_index(2)
        self.assertTrue(yt["ok"])
        self.assertTrue(yt["verified"])

        # Unverified bridge result falls back and returns ok=False with explicit reason if fallback fails.
        fake_bridge.play_youtube_index.return_value = (False, "Video paused.")
        fake_bridge.list_tabs.return_value = (True, [])
        with patch.object(chrome_control, "_bridge", return_value=fake_bridge), \
             patch("mivi.tools.uia_tools.uia_click", return_value=(False, "No UIA match")), \
             patch("mivi.tools.vision_tools.look_and_click", return_value=(False, "No vision match")):
            yt_fail = chrome_control.play_youtube_index(2)
        self.assertFalse(yt_fail["ok"])
        self.assertFalse(yt_fail["verified"])
        self.assertTrue(yt_fail["reason"])


class RouterCapAndOverridesTests(unittest.TestCase):
    def test_every_domain_and_combo_capped_at_16_schemas(self) -> None:
        all_plugins = {k: True for k in config.DEFAULT_CONFIG["plugins"]}
        utterances = [
            "Focus Chrome.",
            "Switch profile.",
            "Look at my screen and play the second video.",
            "Type in Gemini it worked.",
            "Check my unread emails",
            "Move latest PDF",
            "Open VS Code",
            "Close anti-gravity.",
            "Arrange windows",
            "Set volume to 40",
            "Take a screenshot",
            "Git status",
            "Read WhatsApp from Alex",
            "Log workout 5k",
            "Zoom in and find pricing",
            "Mute",
            "Undo last move",
        ]
        with patch.dict(config.PLUGINS, all_plugins, clear=True):
            llm_router.refresh_valid_tools()
            for domain in (
                "apps_windows", "input_clipboard", "system_media",
                "browser", "files", "comms", "dev", "personal", "vision",
            ):
                tmap = tool_registry.get_tool_map_for_domains([domain], transcript=domain)
                self.assertLessEqual(len(tmap), 16, f"Domain {domain} exceeded 16 tools: {len(tmap)}")
            for utterance in utterances:
                with self.subTest(utterance=utterance):
                    doms = tool_registry.select_tool_domains(utterance)
                    tmap = tool_registry.get_tool_map_for_domains(doms, transcript=utterance)
                    self.assertLessEqual(len(tmap), 16, f"{utterance!r} -> {doms} had {len(tmap)} tools")
            combo = tool_registry.get_tool_map_for_domains(
                ["apps_windows", "browser"],
                transcript="arrange windows switch chrome profile",
            )
            self.assertLessEqual(len(combo), 16)
            self.assertIn("switch_chrome_profile", combo)
            self.assertIn("arrange_windows", combo)
        llm_router.refresh_valid_tools()

    def test_app_normalization_and_profile_fast_routing(self) -> None:
        self.assertEqual(native_apps.normalize_app_key("anti-gravity"), "antigravity")
        self.assertEqual(native_apps.normalize_app_key("vs-code"), "vscode")
        self.assertEqual(native_apps.normalize_app_key("chat-gpt"), "chatgpt")
        self.assertEqual(tools._canonical_app_name("anti-gravity"), "antigravity")

        fake_win = Mock()
        fake_win.title = "Mivi - Antigravity IDE - audio_io.py"
        fake_win._hWnd = 101
        with patch.object(tools.gw, "getAllWindows", return_value=[fake_win]):
            matched = tools._find_matching_windows("anti-gravity")
            self.assertEqual(matched, [fake_win])

        # Fast-lane: close anti-gravity -> close_app(antigravity)
        self.assertEqual(
            fast_router.route_fast("Close anti-gravity.")["actions"],
            [{"tool": "close_app", "args": {"name": "antigravity"}}],
        )
        # Fast-lane: Focus Chrome -> focus_window(chrome)
        self.assertEqual(
            fast_router.route_fast("Focus Chrome.")["actions"],
            [{"tool": "focus_window", "args": {"name": "chrome"}}],
        )
        # Fast-lane: Switch profile -> switch_chrome_profile (never open_app or type_text)
        prof_plan = fast_router.route_fast("Switch profile.")
        self.assertEqual(prof_plan["actions"], [{"tool": "switch_chrome_profile", "args": {"profile": None}}])
        self.assertEqual(
            fast_router.route_fast("Switch to work profile")["actions"],
            [{"tool": "switch_chrome_profile", "args": {"profile": "work"}}],
        )
        self.assertEqual(
            fast_router.route_fast("List chrome profiles")["actions"],
            [{"tool": "list_chrome_profiles", "args": {}}],
        )

        # Verify switch_chrome_profile without profile_name launches picker.
        with patch.object(chrome_control, "list_profiles", return_value={"ok": True, "data": {"profiles": [{"id": "Default", "name": "Personal"}, {"id": "Profile 1", "name": "Work"}]}}), \
             patch.object(chrome_control, "find_chrome_exe", return_value=__file__), \
             patch.object(chrome_control.subprocess, "Popen") as popen:
            picker = chrome_control.switch_chrome_profile(None)
        self.assertTrue(picker["ok"])
        self.assertTrue(picker["verified"])
        self.assertIn("--show-profile-picker", popen.call_args.args[0])
        self.assertIn("Personal", picker["status"])
        self.assertIn("Work", picker["status"])

    def test_llm_router_deterministic_overrides(self) -> None:
        with patch.object(llm_router, "_call_groq") as groq_fn:
            # Profile switch
            res_prof = llm_router.route_command("switch to work chrome profile")
            self.assertEqual(res_prof["actions"], [{"tool": "switch_chrome_profile", "args": {"profile": "work"}}])
            # Tab close
            res_tab = llm_router.route_command("close github tab")
            self.assertEqual(res_tab["actions"], [{"tool": "chrome_tab_action", "args": {"action": "close", "target": "github"}}])
            # Mivi standby vs PC sleep
            res_sleep = llm_router.route_command("go to sleep")
            self.assertTrue(res_sleep.get("sleep"))
            self.assertEqual(res_sleep["actions"], [])
            res_pc = llm_router.route_command("put my pc to sleep")
            self.assertEqual(res_pc["actions"], [{"tool": "windows_setting", "args": {"action": "sleep"}}])
            groq_fn.assert_not_called()


if __name__ == "__main__":
    unittest.main()
