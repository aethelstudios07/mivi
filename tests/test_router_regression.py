"""Offline 50+ case regression suite for routing, safety, plugins, PendingAction, UIA, and Chrome bridge."""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import mivi.tools.chrome_control as chrome_control
import mivi.core.config as config
import mivi.core.fast_router as fast_router
import mivi.core.llm_router as llm_router
import mivi.core.macros as macros
import mivi.app as main
import mivi.core.state_manager as state_manager
import mivi.core.tool_registry as tool_registry
import mivi.tools.tools as tools
import mivi.tools.uia_tools as uia_tools
import mivi.tools.vision_tools as vision_tools


class FuzzyAliasesAndDisambiguationTests(unittest.TestCase):
    def _route(self, text: str):
        return fast_router.route_fast(text)

    def test_alias_open_krum(self):
        self.assertEqual(self._route("open krum")["actions"], [{"tool": "open_app", "args": {"name": "chrome"}}])

    def test_alias_switch_anti_gravity(self):
        self.assertEqual(self._route("switch to anti gravity")["actions"], [{"tool": "switch_app", "args": {"name": "antigravity"}}])

    def test_alias_open_code_ex(self):
        self.assertEqual(self._route("open code ex")["actions"], [{"tool": "open_app", "args": {"name": "codex"}}])

    def test_alias_close_grow(self):
        self.assertEqual(self._route("close grow")["actions"], [{"tool": "close_app", "args": {"name": "chrome"}}])

    def test_alias_open_vs_code(self):
        self.assertEqual(self._route("open vs code")["actions"], [{"tool": "open_app", "args": {"name": "vscode"}}])

    def test_alias_open_file_explorer(self):
        self.assertEqual(self._route("open file explorer")["actions"], [{"tool": "open_app", "args": {"name": "explorer"}}])

    def test_alias_open_note_pad(self):
        self.assertEqual(self._route("open note pad")["actions"], [{"tool": "open_app", "args": {"name": "notepad"}}])

    def test_alias_open_chat_gpt(self):
        self.assertEqual(self._route("open chat gpt")["actions"], [{"tool": "open_app", "args": {"name": "chatgpt"}}])

    def test_alias_snap_right_code_ex(self):
        self.assertEqual(self._route("snap right code ex")["actions"], [{"tool": "snap_window", "args": {"name": "codex", "side": "right"}}])

    def test_alias_minimize_notepad(self):
        self.assertEqual(self._route("minimize notepad")["actions"], [{"tool": "window_action", "args": {"name": "notepad", "action": "minimize"}}])

    def test_standby_sleep(self):
        res = self._route("sleep")
        self.assertTrue(res.get("sleep"))
        self.assertEqual(res.get("actions"), [])

    def test_standby_go_to_sleep(self):
        res = self._route("go to sleep")
        self.assertTrue(res.get("sleep"))
        self.assertEqual(res.get("actions"), [])

    def test_standby_standby(self):
        self.assertTrue(self._route("standby").get("sleep"))

    def test_standby_stand_by(self):
        self.assertTrue(self._route("stand by").get("sleep"))

    def test_standby_rest(self):
        self.assertTrue(self._route("rest").get("sleep"))

    def test_standby_stop_listening(self):
        self.assertTrue(self._route("stop listening").get("sleep"))

    def test_standby_sleep_mivi(self):
        self.assertTrue(self._route("please sleep mivi!").get("sleep"))

    def test_pc_sleep_routes_to_windows_setting(self):
        self.assertEqual(self._route("put my pc to sleep")["actions"], [{"tool": "windows_setting", "args": {"action": "sleep"}}])

    def test_laptop_sleep_routes_to_windows_setting(self):
        self.assertEqual(self._route("sleep my laptop")["actions"], [{"tool": "windows_setting", "args": {"action": "sleep"}}])

    def test_restart_laptop_routes_to_windows_setting(self):
        self.assertEqual(self._route("restart laptop")["actions"], [{"tool": "windows_setting", "args": {"action": "restart"}}])

    def test_shutdown_pc_routes_to_windows_setting(self):
        self.assertEqual(self._route("shut down my pc")["actions"], [{"tool": "windows_setting", "args": {"action": "shutdown"}}])

    def test_close_youtube_closes_tab_not_app(self):
        self.assertEqual(self._route("close youtube")["actions"], [{"tool": "chrome_tab_action", "args": {"action": "close", "target": "youtube"}}])

    def test_close_github_tab_closes_tab_not_app(self):
        self.assertEqual(self._route("close github tab")["actions"], [{"tool": "chrome_tab_action", "args": {"action": "close", "target": "github"}}])

    def test_close_this_tab_closes_tab(self):
        self.assertEqual(self._route("close this tab")["actions"], [{"tool": "chrome_tab_action", "args": {"action": "close_current"}}])

    def test_close_domain_closes_tab(self):
        self.assertEqual(self._route("close github.com")["actions"], [{"tool": "chrome_tab_action", "args": {"action": "close", "target": "github.com"}}])


class FastLaneHitsTests(unittest.TestCase):
    def test_open_settings(self):
        self.assertEqual(fast_router.route_fast("open settings")["actions"], [{"tool": "open_app", "args": {"name": "settings"}}])

    def test_open_wifi_settings(self):
        self.assertEqual(fast_router.route_fast("open wifi settings")["actions"], [{"tool": "open_app", "args": {"name": "wifi settings"}}])

    def test_volume_40(self):
        self.assertEqual(fast_router.route_fast("volume 40")["actions"], [{"tool": "set_volume", "args": {"level": 40}}])

    def test_volume_out_of_range_rejected(self):
        self.assertIsNone(fast_router.route_fast("volume 150"))

    def test_mute(self):
        self.assertEqual(fast_router.route_fast("mute")["actions"], [{"tool": "toggle_mute", "args": {}}])

    def test_scroll_down(self):
        self.assertEqual(fast_router.route_fast("scroll down")["actions"], [{"tool": "scroll", "args": {"direction": "down", "amount": 5}}])

    def test_scroll_up(self):
        self.assertEqual(fast_router.route_fast("scroll up")["actions"], [{"tool": "scroll", "args": {"direction": "up", "amount": 5}}])

    def test_arrange_windows(self):
        self.assertEqual(fast_router.route_fast("arrange windows")["actions"], [{"tool": "arrange_windows", "args": {"mode": "auto"}}])

    def test_split_screen(self):
        self.assertEqual(fast_router.route_fast("split screen")["actions"], [{"tool": "arrange_windows", "args": {"mode": "split"}}])

    def test_grid_windows(self):
        self.assertEqual(fast_router.route_fast("grid windows")["actions"], [{"tool": "arrange_windows", "args": {"mode": "grid"}}])

    def test_undo_last_move(self):
        self.assertEqual(fast_router.route_fast("undo last move")["actions"], [{"tool": "undo_last_file_action", "args": {}}])

    def test_undo_organize(self):
        self.assertEqual(fast_router.route_fast("undo organize")["actions"], [{"tool": "undo_last_file_action", "args": {}}])

    def test_new_virtual_desktop(self):
        self.assertEqual(fast_router.route_fast("new virtual desktop")["actions"], [{"tool": "virtual_desktop", "args": {"action": "new"}}])

    def test_next_virtual_desktop(self):
        self.assertEqual(fast_router.route_fast("next virtual desktop")["actions"], [{"tool": "virtual_desktop", "args": {"action": "next"}}])

    def test_prev_virtual_desktop(self):
        self.assertEqual(fast_router.route_fast("previous desktop")["actions"], [{"tool": "virtual_desktop", "args": {"action": "prev"}}])

    def test_close_virtual_desktop(self):
        self.assertEqual(fast_router.route_fast("close virtual desktop")["actions"], [{"tool": "virtual_desktop", "args": {"action": "close"}}])

    def test_task_view(self):
        self.assertEqual(fast_router.route_fast("task view")["actions"], [{"tool": "task_view", "args": {}}])

    def test_snap_layouts(self):
        self.assertEqual(fast_router.route_fast("snap layouts")["actions"], [{"tool": "snap_layout", "args": {}}])

    def test_show_desktop(self):
        self.assertEqual(fast_router.route_fast("show desktop")["actions"], [{"tool": "show_desktop", "args": {}}])

    def test_minimize_all(self):
        self.assertEqual(fast_router.route_fast("minimize all")["actions"], [{"tool": "minimize_all", "args": {}}])

    def test_lock_screen(self):
        self.assertEqual(fast_router.route_fast("lock screen")["actions"], [{"tool": "windows_setting", "args": {"action": "lock_screen"}}])

    def test_play_video_3(self):
        self.assertEqual(fast_router.route_fast("play video 3")["actions"], [{"tool": "play_youtube_index", "args": {"index": 3}}])

    def test_custom_yaml_macro_trigger(self):
        with tempfile.TemporaryDirectory() as tmp:
            mfile = Path(tmp) / "macros.yaml"
            mfile.write_text(
                "macros:\n  study_mode:\n    triggers:\n      - 'start study mode'\n    reply: 'Ready.'\n    steps:\n      - action: set_volume\n        level: 20\n",
                encoding="utf-8",
            )
            with patch.object(macros, "MACROS_FILE", mfile), patch.object(macros, "MACROS_EXAMPLE_FILE", Path(tmp) / "none.yaml"):
                macros.load_macros(force=True)
                self.assertEqual(
                    fast_router.route_fast("start study mode")["actions"],
                    [{"tool": "run_macro", "args": {"name": "study_mode"}}],
                )
        macros.load_macros(force=True)


class DomainFilteringAndPluginIsolationTests(unittest.TestCase):
    def test_files_domain_selected_and_compact(self):
        domains = tool_registry.select_tool_domains("summarize the latest download pdf")
        self.assertIn("files", domains)
        tmap = tool_registry.get_tool_map_for_domains(domains)
        self.assertLessEqual(len(tmap), 18)

    def test_browser_domain_hint_from_chrome_window(self):
        domains = tool_registry.select_tool_domains("find pricing", active_window={"process": "chrome.exe", "title": "Docs"})
        self.assertIn("browser", domains)
        tmap = tool_registry.get_tool_map_for_domains(domains)
        self.assertLessEqual(len(tmap), 18)

    def test_dev_domain_selected_when_enabled(self):
        with patch.dict(config.PLUGINS, {"dev": True}, clear=False):
            domains = tool_registry.select_tool_domains("check git status and kill port 3000")
            self.assertIn("dev", domains)
            tmap = tool_registry.get_tool_map_for_domains(domains)
            self.assertLessEqual(len(tmap), 18)

    def test_disabled_plugins_expose_zero_tools(self):
        defaults = dict(config.DEFAULT_CONFIG["plugins"])
        with patch.dict(config.PLUGINS, defaults, clear=True):
            llm_router.refresh_valid_tools()
            enabled = tool_registry.get_enabled_tools()
            self.assertFalse(any(t.startswith("wa_") for t in enabled))
            self.assertFalse(any(t.startswith("gmail_") for t in enabled))
            self.assertFalse(any(t.startswith("cal_") for t in enabled))
            self.assertNotIn("telegram_send", enabled)
            self.assertNotIn("slack_send", enabled)
            self.assertNotIn("git_status", enabled)
            self.assertNotIn("log_journal", enabled)
        llm_router.refresh_valid_tools()

    def test_vision_domain_with_uia_stays_compact(self):
        domains = tool_registry.select_tool_domains("click the download button")
        self.assertIn("vision", domains)
        tmap = tool_registry.get_tool_map_for_domains(domains)
        self.assertLessEqual(len(tmap), 18)
        self.assertIn("uia_click", tmap)


class PendingActionAndGuardrailTests(unittest.TestCase):
    def _make_ctrl(self):
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer") as tts, \
             patch.object(main, "MiviPill"), patch.object(main, "WakeWordListener"), \
             patch.object(main, "BargeInListener"):
            tts.return_value.muted = True
            return main.MiviController(Mock())

    def test_affirmative_executes_with_confirmed_true(self):
        ctrl = self._make_ctrl()
        ctrl._pending.set("trash_file", {"path": "C:/temp.txt"}, "move temp.txt to Recycle Bin")
        with patch.object(main, "execute_action", return_value=(True, "Moved.")) as exec_fn, \
             patch.object(main, "route_command") as llm:
            ctrl._process_text_command("confirm", ctrl._session_id, ctrl._active_cancel, from_text=True)
        llm.assert_not_called()
        self.assertTrue(exec_fn.call_args.args[1]["confirmed"])

    def test_negative_aborts_pending_action(self):
        ctrl = self._make_ctrl()
        ctrl._pending.set("trash_file", {"path": "C:/temp.txt"}, "move temp.txt to Recycle Bin")
        with patch.object(main, "execute_action") as exec_fn:
            ctrl._process_text_command("no", ctrl._session_id, ctrl._active_cancel, from_text=True)
        exec_fn.assert_not_called()
        self.assertIsNone(ctrl._pending.get())

    def test_expired_pending_action_does_not_fire(self):
        store = state_manager.PendingActionStore(expiry_seconds=15)
        store.set("empty_recycle_bin", {}, "empty Recycle Bin")
        store.get().expires_at = time.monotonic() - 16
        self.assertIsNone(store.pop_if_valid())

    def test_unrelated_command_clears_pending_action(self):
        ctrl = self._make_ctrl()
        ctrl._pending.set("empty_recycle_bin", {}, "empty Recycle Bin")
        with patch.object(main, "execute_action", return_value=(True, "Volume set to 40%.")) as exec_fn:
            ctrl._process_text_command("volume 40", ctrl._session_id, ctrl._active_cancel, from_text=True)
        self.assertIsNone(ctrl._pending.get())
        self.assertEqual(exec_fn.call_args.args[0], "set_volume")

    def test_untrusted_blocks_trash_file_and_gmail_send(self):
        ctrl = self._make_ctrl()
        self.assertEqual(ctrl._requires_pending_confirmation("trash_file", {"path": "a"}, True), (True, "untrusted_content"))
        self.assertEqual(ctrl._requires_pending_confirmation("gmail_send", {"to": "a@b.com"}, True), (True, "untrusted_content"))
        self.assertEqual(ctrl._requires_pending_confirmation("uia_click", {"target": "OK"}, True), (True, "untrusted_content"))
        self.assertIn("list_chrome_tabs", tools.UNTRUSTED_TOOLS)
        self.assertIn("get_page_summary_text", tools.UNTRUSTED_TOOLS)


class UiaAndChromeBridgeLadderTests(unittest.TestCase):
    def test_look_and_click_prefers_uia_before_vision(self):
        with patch.object(uia_tools, "uia_click", return_value=(True, "Clicked 'Save'.")) as uia_fn, \
             patch.object(vision_tools, "capture_screen_jpeg") as cap_fn:
            ok, msg = vision_tools.look_and_click("Save button")
        self.assertTrue(ok)
        self.assertEqual(msg, "Clicked 'Save'.")
        uia_fn.assert_called_once()
        cap_fn.assert_not_called()

    def test_fill_form_prefers_uia_and_only_escalates_missing(self):
        def fake_uia_fill(name, _val):
            return (True, "Filled") if name == "Name" else (False, "No match")

        with patch.object(uia_tools, "uia_fill_field", side_effect=fake_uia_fill) as uia_fn, \
             patch.object(vision_tools, "capture_screen_jpeg", return_value=(b"jpg", {"left": 0, "top": 0, "width": 1000, "height": 1000})) as cap_fn, \
             patch.object(vision_tools, "_query_vision", return_value=({"fields": {"City": [500, 500]}, "manual_action": None}, "")), \
             patch.object(vision_tools.pyperclip, "paste", return_value=""), \
             patch.object(vision_tools.pyperclip, "copy"), \
             patch.object(vision_tools.pyautogui, "moveTo"), \
             patch.object(vision_tools.pyautogui, "click"), \
             patch.object(vision_tools.pyautogui, "hotkey"), \
             patch.object(vision_tools.time, "sleep"):
            ok, msg = vision_tools.fill_form_visually({"Name": "Asha", "City": "Pune"})
        self.assertTrue(ok)
        self.assertEqual(uia_fn.call_count, 2)
        cap_fn.assert_called_once()
        self.assertIn("Name", msg)
        self.assertIn("City", msg)

    def test_uia_click_risky_target_requires_confirmation(self):
        with patch.object(uia_tools, "_find_element_with_control") as find_fn:
            ok, msg = uia_tools.uia_click("Delete account", confirmed=False)
        self.assertFalse(ok)
        self.assertIn("Confirmation required", msg)
        find_fn.assert_not_called()

    def test_chrome_control_prefers_bridge_and_skips_blank_profile_by_default(self):
        fake_bridge = Mock()
        fake_bridge.is_connected.return_value = True
        fake_bridge.list_tabs.return_value = (True, [{"id": 1, "title": "GitHub", "url": "https://github.com"}])
        fake_bridge.close_tab.return_value = (True, {"id": 1})
        with patch.object(chrome_control, "_bridge", return_value=fake_bridge):
            self.assertEqual(chrome_control.tabs()[0]["title"], "GitHub")
            ok, _ = chrome_control.tab_action("close", "GitHub")
            self.assertTrue(ok)
        fake_bridge.close_tab.assert_called_once_with("GitHub")

        # Default config does NOT launch a separate blank MiviChromeProfile.
        fake_bridge.is_connected.return_value = False
        with patch.object(chrome_control, "_bridge", return_value=fake_bridge), \
             patch.object(config, "USE_SEPARATE_CDP_PROFILE", False), \
             patch.object(chrome_control, "is_debug_port_open", return_value=False), \
             patch.object(chrome_control, "find_chrome_exe", return_value=__file__), \
             patch.object(chrome_control.subprocess, "Popen") as popen:
            ok, _ = chrome_control.launch_debug_chrome()
        self.assertTrue(ok)
        self.assertNotIn("--user-data-dir=", " ".join(popen.call_args.args[0]))


if __name__ == "__main__":
    unittest.main()
