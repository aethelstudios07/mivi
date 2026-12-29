"""Offline tests for Phase 3: YAML config, plugin gating, macros, silent text input, and adaptive FPS."""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEvent, QPoint, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication

import config
import fast_router
import llm_router
import macros
import main
import tool_registry
import vision_tools
from ui_pill import ACTIVE_FPS_MS, IDLE_FPS_MS, IDLE_STILL_SECONDS, MiviPill


class ConfigAndPluginsTests(unittest.TestCase):
    def test_example_yaml_files_parse_and_stay_generic(self):
        cfg_text = config.CONFIG_EXAMPLE_FILE.read_text(encoding="utf-8")
        mac_text = macros.MACROS_EXAMPLE_FILE.read_text(encoding="utf-8")
        cfg = yaml.safe_load(cfg_text)
        mac = yaml.safe_load(mac_text)

        self.assertIsInstance(cfg, dict)
        self.assertIsInstance(mac, dict)
        self.assertNotIn("A:\\Workspace", cfg_text)
        self.assertNotIn("chakho", cfg_text.lower())
        self.assertNotIn("aethel", cfg_text.lower())
        self.assertIn("Terms-of-Service", cfg_text)
        self.assertFalse(cfg["plugins"]["whatsapp_experimental"])
        self.assertFalse(cfg["plugins"]["dev"])
        self.assertFalse(cfg["plugins"]["personal"])
        self.assertFalse(cfg["plugins"]["gmail_calendar"])
        self.assertFalse(cfg["plugins"]["slack_telegram"])
        self.assertTrue(cfg["audio"]["silent_text_replies"])
        self.assertEqual(cfg["paths"]["projects"], {})
        self.assertEqual(cfg["paths"]["app_overrides"], {})
        self.assertIn("focus_mode", mac["macros"])
        self.assertIn("work_setup", mac["macros"])

    def test_auto_copy_and_deep_merge_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "config.yaml"
            merged = config.load_yaml_config(config_path=target, template_path=config.CONFIG_EXAMPLE_FILE)
            self.assertTrue(target.is_file())
            self.assertEqual(merged["hotkeys"]["active_session_seconds"], 60)

            # Partial user YAML still receives missing defaults safely.
            target.write_text("hotkeys:\n  active_session_seconds: 90\n", encoding="utf-8")
            partial = config.load_yaml_config(config_path=target, template_path=config.CONFIG_EXAMPLE_FILE)
            self.assertEqual(partial["hotkeys"]["active_session_seconds"], 90)
            self.assertEqual(partial["hotkeys"]["ptt_toggle"], "f8")
            self.assertTrue(partial["plugins"]["core_os"])

    def test_disabled_plugins_excluded_from_registry_and_fast_router(self):
        defaults = dict(config.DEFAULT_CONFIG["plugins"])
        with patch.dict(config.PLUGINS, defaults, clear=True):
            llm_router.refresh_valid_tools()
            enabled = tool_registry.get_enabled_tools()
            for disabled_tool in (
                "wa_open_chat", "wa_read_messages", "wa_draft_message", "wa_send_confirmed_message",
                "gmail_list_unread", "gmail_send", "cal_list_events",
                "telegram_send", "slack_send",
                "log_journal", "log_workout", "morning_brief",
                "git_status", "kill_port",
            ):
                self.assertNotIn(disabled_tool, enabled)
                self.assertNotIn(disabled_tool, llm_router.VALID_TOOLS)

            # Disabled plugin phrases never match fast_router.
            self.assertIsNone(fast_router.route_fast("read last 5 messages from Vansh"))
            self.assertIsNone(fast_router.route_fast("check unread emails"))
            self.assertIsNone(fast_router.route_fast("log workout 5k run"))
            self.assertIsNone(fast_router.route_fast("morning brief"))

            # Enabled core tools remain present.
            self.assertIn("open_app", enabled)
            self.assertIn("run_macro", enabled)
            self.assertIn("list_macros", enabled)
            self.assertIn("listen_system_audio", enabled)
            self.assertIn("describe_screen", enabled)
        llm_router.refresh_valid_tools()

    def test_providers_built_from_yaml_order(self):
        self.assertEqual(
            [p[0] for p in llm_router.PROVIDERS],
            ["Groq", "OpenRouter", "NVIDIA NIM", "Gemini"],
        )
        self.assertEqual(
            [p[0] for p in vision_tools.VISION_PROVIDERS],
            ["Groq", "OpenRouter", "Gemini"],
        )


class MacrosTests(unittest.TestCase):
    def test_load_match_list_and_run_safe_actions_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "macros.yaml"
            target.write_text(
                "macros:\n"
                "  deep_work:\n"
                "    triggers:\n"
                "      - 'deep work'\n"
                "    reply: 'Deep work ready.'\n"
                "    steps:\n"
                "      - action: set_volume\n"
                "        level: 15\n"
                "      - action: open_app\n"
                "        name: notepad\n"
                "      - action: shell_exec\n"
                "        cmd: 'evil'\n",
                encoding="utf-8",
            )
            with patch.object(macros, "MACROS_FILE", target), \
                 patch.object(macros, "MACROS_EXAMPLE_FILE", root / "missing.yaml"):
                loaded = macros.load_macros(force=True)
                self.assertIn("deep_work", loaded)
                self.assertEqual(len(loaded["deep_work"]["steps"]), 2)
                self.assertEqual(macros.match_macro("Please deep work!")["name"], "deep_work")
                self.assertIn("deep_work", macros.list_macros()[1])

                with patch("tools.set_volume", return_value=(True, "Volume 15%")) as vol, \
                     patch("tools.open_app", return_value=(True, "Opened Notepad")) as open_app:
                    ok, msg = macros.run_macro("deep_work")
                self.assertTrue(ok)
                self.assertEqual(msg, "Deep work ready.")
                vol.assert_called_once_with(15)
                open_app.assert_called_once_with("notepad")

                # Fast router matches macro triggers with zero LLM call.
                plan = fast_router.route_fast("deep work")
                self.assertEqual(plan["actions"], [{"tool": "run_macro", "args": {"name": "deep_work"}}])
        macros.load_macros(force=True)


class SilentTextAndAdaptiveFPSTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_pill_text_input_submit_escape_and_reload(self):
        pill = MiviPill(settings=Mock())
        submitted = []
        reloaded = []
        pill.text_command_submitted.connect(submitted.append)
        pill.reload_config_requested.connect(lambda: reloaded.append(True))
        try:
            pill._open_command_bar()
            self.assertEqual(pill._state, "command_bar")
            self.assertFalse(bool(pill.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus))
            self.assertFalse(pill._drawer_open)

            pill._cmd_input.setText("  volume 25  ")
            pill._submit_text_command()
            self.assertEqual(submitted, ["volume 25"])
            self.assertEqual(pill._cmd_input.text(), "")
            self.assertEqual(pill._state, "idle")
            self.assertTrue(bool(pill.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus))

            # Esc closes command bar cleanly.
            pill._open_command_bar()
            esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
            pill.eventFilter(pill._cmd_input, esc)
            self.assertEqual(pill._state, "idle")

            # Reload signal wired cleanly.
            pill.reload_config_requested.emit()
            self.assertEqual(reloaded, [True])
        finally:
            pill.hide_tray()
            pill.close()

    def test_controller_typed_command_skips_tts_and_restores_focus(self):
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer") as tts_cls, \
             patch.object(main, "MiviPill"), patch.object(main, "WakeWordListener"), \
             patch.object(main, "BargeInListener"):
            tts_cls.return_value.muted = False
            ctrl = main.MiviController(Mock())

        with patch.object(config, "SILENT_TEXT_REPLIES", True), \
             patch.object(main, "execute_action", return_value=(True, "Typed: hello")) as exec_fn, \
             patch.object(main, "_unlock_and_focus_hwnd") as restore_fn, \
             patch.object(main, "route_command", return_value={"reply": "Typed.", "actions": [{"tool": "type_text", "args": {"text": "hello"}}]}), \
             patch.object(ctrl, "_speak_with_barge_in") as speak_fn:
            ctrl._process_text_command(
                "type hello",
                session_id=ctrl._session_id,
                cancel_event=ctrl._active_cancel,
                from_text=True,
                restore_hwnd=4242,
            )
            restore_fn.assert_called_once_with(4242)
            exec_fn.assert_called_once()
            speak_fn.assert_not_called()

        # Voice command still speaks normally even when SILENT_TEXT_REPLIES is True.
        with patch.object(config, "SILENT_TEXT_REPLIES", True), \
             patch.object(main, "execute_action", return_value=(True, "Volume set to 30%.")), \
             patch.object(ctrl, "_speak_with_barge_in") as speak_fn:
            ctrl._process_text_command(
                "volume 30",
                session_id=ctrl._session_id,
                cancel_event=ctrl._active_cancel,
                from_text=False,
            )
            speak_fn.assert_called_once()

    def test_controller_reload_config_and_macros(self):
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer"), \
             patch.object(main, "MiviPill") as pill_cls, patch.object(main, "WakeWordListener"), \
             patch.object(main, "BargeInListener"):
            ctrl = main.MiviController(Mock())
        with patch.object(config, "reload_config") as reload_cfg, \
             patch.object(macros, "load_macros") as reload_mac, \
             patch.object(main, "rebuild_providers") as rebuild_llm, \
             patch("vision_tools.rebuild_vision_providers") as rebuild_vis:
            ctrl.reload_config_and_macros()
        reload_cfg.assert_called_once()
        reload_mac.assert_called_once_with(force=True)
        rebuild_llm.assert_called_once()
        rebuild_vis.assert_called_once()
        pill_cls.return_value.state_changed.emit.assert_called_with(
            "action", "", "Config & macros reloaded."
        )

    def test_adaptive_idle_fps_drops_and_ramps(self):
        pill = MiviPill(settings=Mock())
        pill._center_x = 120
        pill._top_y = 60
        pill._apply_geometry()
        try:
            far_cursor = QPoint(999, 999)
            now = time.monotonic()
            pill._last_cursor = far_cursor
            pill._cursor_still_since = now - 5.0
            pill._idle_glance_until = 0.0
            pill._idle_glance_next = now + 60.0
            pill._gaze = pill._gaze * 0.0
            pill._spring = [0.0, 0.0, 0.0, 0.0]
            pill._velocity = [0.0, 0.0, 0.0, 0.0]
            pill._blink_started = None
            pill._emotion = ""
            pill._emotion_blend = 0.0
            pill._boop_started = now - 10.0
            pill._flash_started = now - 10.0
            pill._last_activity_ts = now - (IDLE_STILL_SECONDS + 1.0)
            # Converge gaze onto far_cursor first so visual state is truly steady.
            with patch("ui_pill.QCursor.pos", return_value=far_cursor):
                for _ in range(40):
                    pill._last_tick = time.monotonic() - 0.04
                    pill._on_fx_tick()
                pill._last_activity_ts = time.monotonic() - (IDLE_STILL_SECONDS + 1.0)
                pill._last_breath_step = int((time.monotonic() - pill._epoch) * 1.8 / 0.35)
                with patch.object(pill, "update") as upd:
                    pill._last_tick = time.monotonic() - 0.016
                    pill._on_fx_tick()
                    self.assertEqual(pill._fx_timer.interval(), IDLE_FPS_MS)
                    upd.assert_not_called()

            # Cursor movement or emotion wakes FPS straight back to 16ms.
            pill.set_emotion("happy", 500)
            self.assertEqual(pill._fx_timer.interval(), ACTIVE_FPS_MS)
        finally:
            pill.hide_tray()
            pill.close()


if __name__ == "__main__":
    unittest.main()
