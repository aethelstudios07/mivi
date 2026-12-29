"""Offline tests for universal Windows 11 app discovery, launch, close, and routing."""
from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import fast_router
import native_apps
import tools


class UniversalAppsTests(unittest.TestCase):
    def test_refresh_apps_and_fuzzy_match(self):
        fake_out = json.dumps([
            {"Name": "Microsoft Photos", "AppID": "Microsoft.Windows.Photos_8wekyb3d8bbwe!App"},
            {"Name": "WhatsApp", "AppID": "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"},
            {"Name": "Bad\nEntry", "AppID": "bad\nid"},
        ])
        res = SimpleNamespace(returncode=0, stdout=fake_out)
        with patch.object(native_apps.os, "name", "nt"), \
             patch.object(native_apps.subprocess, "run", return_value=res):
            idx = native_apps.refresh_apps()
        self.assertIn("whatsapp", idx)
        self.assertIn("microsoft photos", idx)
        self.assertNotIn("bad\nentry", idx)
        self.assertEqual(native_apps.find_start_app("photos", lazy_load=False)[0], "microsoft photos")
        self.assertEqual(native_apps.find_start_app("whatsap", lazy_load=False)[0], "whatsapp")

    def test_open_app_resolution_order(self):
        # 1. SETTINGS_URI_MAP
        with patch.object(tools.os, "startfile") as start, \
             patch.object(tools, "_confirm_app_foreground", return_value=(True, "ok")):
            self.assertTrue(tools.open_app("wifi settings")[0])
            start.assert_called_once_with("ms-settings:network-wifisettings")

        # 2. SYSTEM_TOOLS_MAP
        with patch.object(tools.os, "startfile") as start, \
             patch.object(tools, "_confirm_app_foreground", return_value=(True, "ok")):
            self.assertTrue(tools.open_app("task manager")[0])
            start.assert_called_once_with("taskmgr")

        # 3. Cached Get-StartApps index
        with patch.object(native_apps, "find_start_app", return_value=("discord", "Discord.App!ID")), \
             patch.object(tools.subprocess, "Popen") as popen, \
             patch.object(tools, "_confirm_app_foreground", return_value=(True, "ok")):
            self.assertTrue(tools.open_app("discord")[0])
            popen.assert_called_once_with(
                ["explorer.exe", "shell:AppsFolder\\Discord.App!ID"],
                shell=False,
            )

        # 4. Fallback to shutil.which / .lnk scan
        with patch.object(native_apps, "find_start_app", return_value=None), \
             patch.object(tools.shutil, "which", return_value=None), \
             patch.object(native_apps, "find_shortcut", return_value="C:\\Some\\App.lnk"), \
             patch.object(tools.os, "startfile") as start, \
             patch.object(tools, "_confirm_app_foreground", return_value=(True, "ok")):
            self.assertTrue(tools.open_app("customtool")[0])
            start.assert_called_once_with("C:\\Some\\App.lnk")

    def test_close_app_wm_close_process_alias_and_access_denied(self):
        win = Mock(title="Calculator", _hWnd=12345)
        fake_win32 = SimpleNamespace(PostMessage=Mock())
        with patch.object(tools.gw, "getAllWindows", return_value=[win]), \
             patch.object(tools, "_find_matching_windows", return_value=[win]), \
             patch.dict("sys.modules", {"win32gui": fake_win32}):
            ok, msg = tools.close_app("calculator")
        self.assertTrue(ok)
        fake_win32.PostMessage.assert_called_once_with(12345, 0x0010, 0, 0)

        # Process alias fallback for UWP Settings
        proc = Mock(pid=9999)
        proc.info = {"pid": 9999, "name": "SystemSettings.exe"}
        with patch.object(tools, "_match_windows_fuzzy", return_value=[]), \
             patch.object(tools.psutil, "process_iter", return_value=[proc]):
            ok, msg = tools.close_app("settings")
        self.assertTrue(ok)
        proc.terminate.assert_called_once()

        # AccessDenied gives clear admin-privileges message
        elevated = Mock(pid=8888)
        elevated.info = {"pid": 8888, "name": "Taskmgr.exe"}
        elevated.terminate.side_effect = tools.psutil.AccessDenied(8888)
        with patch.object(tools, "_match_windows_fuzzy", return_value=[]), \
             patch.object(tools.psutil, "process_iter", return_value=[elevated]):
            ok, msg = tools.close_app("task manager")
        self.assertFalse(ok)
        self.assertIn("admin privileges", msg.lower())

    def test_fast_router_universal_open_close_and_tab_guard(self):
        self.assertEqual(
            fast_router.route_fast("open Discord")["actions"],
            [{"tool": "open_app", "args": {"name": "discord"}}],
        )
        self.assertEqual(
            fast_router.route_fast("open wifi settings")["actions"],
            [{"tool": "open_app", "args": {"name": "wifi settings"}}],
        )
        self.assertEqual(
            fast_router.route_fast("close Settings")["actions"],
            [{"tool": "close_app", "args": {"name": "settings"}}],
        )
        self.assertEqual(
            fast_router.route_fast("close youtube tab")["actions"],
            [{"tool": "chrome_tab_action", "args": {"action": "close", "target": "youtube"}}],
        )
        self.assertEqual(
            fast_router.route_fast("close github.com")["actions"],
            [{"tool": "chrome_tab_action", "args": {"action": "close", "target": "github.com"}}],
        )
        self.assertIsNone(fast_router.route_fast("open Chrome and write an email"))
        self.assertIsNone(fast_router.route_fast("open google.com"))


if __name__ == "__main__":
    unittest.main()
