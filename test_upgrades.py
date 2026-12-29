"""Offline tests for active mode, barge-in, vision tools, Chrome debug, quick settings, and verification."""
from __future__ import annotations

import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

import audio_io
import chrome_control
import config
import fast_router
import llm_router
import main
import tools
import vision_tools


class ActiveModeAndBargeInTests(unittest.TestCase):
    def _make_controller(self):
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer"), \
             patch.object(main, "MiviPill"), patch.object(main, "WakeWordListener"), \
             patch.object(main, "BargeInListener"):
            ctrl = main.MiviController(Mock())
        ctrl._tts.muted = True
        return ctrl

    def test_f8_toggle_enters_and_exits_active_mode(self):
        ctrl = self._make_controller()
        self.assertEqual(config.ACTIVE_SESSION_SECONDS, 60)
        with patch.object(ctrl, "_begin_listening") as begin:
            ctrl.toggle_active_mode()
            self.assertTrue(ctrl._active_mode)
            self.assertGreater(ctrl._active_deadline, time.monotonic() + 55)
            # Simulate second tap after the F8 debounce window.
            ctrl._last_f8_press_at = time.monotonic() - 1.0
            ctrl.toggle_active_mode()
            self.assertFalse(ctrl._active_mode)
            self.assertEqual(ctrl._active_deadline, 0.0)
            ctrl._wake.resume.assert_called()
            begin.assert_called()

    def test_sleep_phrase_exits_active_mode_without_llm(self):
        ctrl = self._make_controller()
        ctrl._active_mode = True
        ctrl._active_deadline = time.monotonic() + 60
        with patch.object(main, "transcribe_audio", return_value="Go to sleep"), \
             patch.object(main, "route_command") as route:
            ctrl._process_audio(b"wav", 0, ctrl._active_cancel)
        route.assert_not_called()
        self.assertFalse(ctrl._active_mode)
        self.assertEqual(ctrl._active_deadline, 0.0)

    def test_reply_resets_60s_timer_and_barge_in_stops_tts(self):
        ctrl = self._make_controller()
        ctrl._active_mode = True
        ctrl._active_deadline = time.monotonic() + 5
        with patch.object(main, "transcribe_audio", return_value="hello"), \
             patch.object(main, "route_command", return_value={"reply": "Hi!", "actions": []}):
            ctrl._process_audio(b"wav", 0, ctrl._active_cancel)
        self.assertGreater(ctrl._active_deadline, time.monotonic() + 55)

        # Barge-in during speech stops TTS and starts a new active listen session.
        old_cancel = ctrl._active_cancel
        old_sid = ctrl._session_id
        ctrl._is_speaking = True
        with patch.object(ctrl, "_begin_listening"):
            ctrl.toggle_active_mode()
        self.assertTrue(old_cancel.is_set())
        ctrl._tts.stop.assert_called()
        self.assertTrue(ctrl._active_mode)
        self.assertGreater(ctrl._session_id, old_sid)

    def test_active_wait_drops_silence_and_keeps_speech(self):
        class FakeGate:
            def reset(self):
                pass

            def is_speech(self, chunk):
                rms = float(np.sqrt(np.mean(np.square(chunk.astype(np.float32) / 32768.0))))
                return rms >= 0.05, min(1.0, rms * 10.0)

        rec = audio_io.AudioRecorder(speech_gate=FakeGate())
        rec.start(active_wait=True)
        silence = np.zeros((1600, 1), dtype=np.int16)
        speech = np.full((1600, 1), 3000, dtype=np.int16)
        rec._callback(silence, 1600, None, None)
        rec._callback(silence, 1600, None, None)
        self.assertEqual(rec._chunks, [])
        self.assertEqual(len(rec._preroll), 2)
        rec._callback(speech, 1600, None, None)
        self.assertTrue(rec._speech_started)
        self.assertGreaterEqual(len(rec._chunks), 3)
        rec._speech_start_time = time.monotonic() - 1.0
        with patch.object(audio_io.time, "sleep"):
            wav = rec.stop()
        self.assertIsNotNone(wav)
        self.assertTrue(wav.startswith(b"RIFF"))

    def test_barge_in_listener_closes_stream_before_callback(self):
        loud = np.full((1280, 1), 4000, dtype=np.int16)
        stream = Mock()
        stream.read.side_effect = [(loud, False), (loud, False), (loud, False)]
        fired = threading.Event()
        closed_before_fire = []

        def on_barge_in():
            closed_before_fire.append(stream.close.called)
            fired.set()

        listener = audio_io.BargeInListener(threshold=0.04, consecutive_frames=3, grace_seconds=0.0)
        cancel = threading.Event()
        with patch.object(audio_io.sd, "InputStream", return_value=stream):
            listener.start(cancel, on_barge_in)
            try:
                self.assertTrue(fired.wait(3))
            finally:
                listener.stop()
        self.assertEqual(closed_before_fire, [True])


class VisionToolsTests(unittest.TestCase):
    def test_provider_failover_order(self):
        self.assertEqual([p[0] for p in vision_tools.VISION_PROVIDERS], ["Groq", "OpenRouter", "Gemini"])
        self.assertEqual(vision_tools.VISION_PROVIDERS[0][1], "qwen/qwen3.8-27b")
        calls = []

        def fail(name):
            def fn(*_a):
                calls.append(name)
                raise RuntimeError("HTTP 429")
            return fn

        def ok_gemini(*_a):
            calls.append("Gemini")
            return {"answer": "Desktop is visible.", "manual_action": None}

        providers = (
            ("Groq", "", fail("Groq")),
            ("OpenRouter", "", fail("OpenRouter")),
            ("Gemini", "", ok_gemini),
        )
        with patch.object(vision_tools, "VISION_PROVIDERS", providers), \
             patch.object(vision_tools, "capture_screen_jpeg", return_value=(b"jpg", {"left": 0, "top": 0, "width": 1000, "height": 500})):
            ok, msg = vision_tools.describe_screen()
        self.assertTrue(ok)
        self.assertEqual(msg, "Desktop is visible.")
        self.assertEqual(calls, ["Groq", "OpenRouter", "Gemini"])

    def test_look_and_click_coordinates_and_risky_guardrail(self):
        bounds = {"left": -1920, "top": 0, "width": 1920, "height": 1080}
        self.assertEqual(vision_tools.normalized_to_pixels([500, 500], bounds), (-960, 540))
        self.assertIsNone(vision_tools.normalized_to_pixels([1200, 100], bounds))

        with patch.object(vision_tools, "capture_screen_jpeg") as cap:
            ok, msg = vision_tools.look_and_click("Delete project", confirmed=False)
            self.assertFalse(ok)
            self.assertIn("Confirmation required", msg)
            cap.assert_not_called()

        with patch.object(vision_tools, "capture_screen_jpeg", return_value=(b"jpg", bounds)), \
             patch.object(vision_tools, "_query_vision", return_value=({"found": True, "coords": [500, 500], "label": "Download", "risky": False, "manual_action": None}, "")), \
             patch.object(vision_tools.pyautogui, "moveTo") as move, \
             patch.object(vision_tools.pyautogui, "click") as click:
            ok, msg = vision_tools.look_and_click("Download button")
        self.assertTrue(ok)
        self.assertIn("Download", msg)
        move.assert_called_once_with(-960, 540, duration=0.25)
        click.assert_called_once_with(-960, 540)

    def test_execute_action_never_trusts_llm_confirmed_for_risky_click(self):
        confirm = Mock(return_value=False)
        with patch.object(vision_tools, "capture_screen_jpeg") as cap:
            ok, msg = tools.execute_action(
                "look_and_click",
                {"target": "Pay now", "confirmed": True},
                confirm_action=confirm,
            )
        self.assertFalse(ok)
        confirm.assert_called_once()
        cap.assert_not_called()
        self.assertIn("Confirmation required", msg)

    def test_captcha_login_and_sensitive_fields_pause_manually(self):
        bounds = {"left": 0, "top": 0, "width": 1000, "height": 1000}
        with patch.object(vision_tools, "capture_screen_jpeg", return_value=(b"jpg", bounds)), \
             patch.object(vision_tools, "_query_vision", return_value=({"found": True, "coords": [500, 500], "manual_action": "captcha"}, "")), \
             patch.object(vision_tools.pyautogui, "click") as click:
            ok, msg = vision_tools.look_and_click("verify checkbox")
        self.assertFalse(ok)
        self.assertIn("CAPTCHA", msg)
        self.assertIn("manually", msg.lower())
        click.assert_not_called()

        with patch.object(vision_tools, "capture_screen_jpeg") as cap:
            ok, msg = vision_tools.fill_form_visually({"Email": "a@b.com", "Password": "secret"})
        self.assertFalse(ok)
        self.assertIn("Password", msg)
        cap.assert_not_called()

    def test_drag_and_drop_and_fill_form(self):
        bounds = {"left": 0, "top": 0, "width": 1001, "height": 1001}
        with patch.object(vision_tools, "capture_screen_jpeg", return_value=(b"jpg", bounds)), \
             patch.object(vision_tools, "_query_vision", return_value=({"from_coords": [100, 200], "to_coords": [800, 600], "manual_action": None}, "")), \
             patch.object(vision_tools.pyautogui, "moveTo") as move, \
             patch.object(vision_tools.pyautogui, "dragTo") as drag:
            ok, msg = vision_tools.drag_and_drop("File A", "Trash")
        self.assertTrue(ok)
        move.assert_called_once_with(100, 200, duration=0.25)
        drag.assert_called_once_with(800, 600, duration=0.45, button="left")

        pasted = []
        with patch.object(vision_tools, "capture_screen_jpeg", return_value=(b"jpg", bounds)), \
             patch.object(vision_tools, "_query_vision", return_value=({"fields": {"Name": [200, 300], "City": None}, "manual_action": None}, "")), \
             patch.object(vision_tools.pyperclip, "paste", return_value="orig"), \
             patch.object(vision_tools.pyperclip, "copy", side_effect=pasted.append), \
             patch.object(vision_tools.pyautogui, "moveTo"), \
             patch.object(vision_tools.pyautogui, "click"), \
             patch.object(vision_tools.pyautogui, "hotkey"), \
             patch.object(vision_tools.time, "sleep"):
            ok, msg = vision_tools.fill_form_visually({"Name": "Asha", "City": "Pune"})
        self.assertTrue(ok)
        self.assertIn("Filled Name", msg)
        self.assertIn("couldn't find City", msg)
        self.assertEqual(pasted, ["Asha", "orig"])


class ChromeQuickSettingsAndVerifyTests(unittest.TestCase):
    def test_chrome_debug_defaults_and_attach(self):
        self.assertTrue(config.CHROME_DEBUG_ENABLED)
        self.assertEqual(config.CHROME_DEBUG_PORT, 9222)
        self.assertEqual(config.CHROME_DEBUG_PROFILE.name, "MiviChromeProfile")

        with patch.object(chrome_control, "CHROME_DEBUG_ENABLED", True), \
             patch.object(chrome_control, "is_debug_port_open", return_value=True), \
             patch.object(chrome_control.subprocess, "Popen") as popen:
            ok, msg = chrome_control.launch_debug_chrome()
        self.assertTrue(ok)
        self.assertIn("Attached", msg)
        popen.assert_not_called()

        with patch.object(chrome_control, "CHROME_DEBUG_ENABLED", True), \
             patch.object(config, "USE_SEPARATE_CDP_PROFILE", True), \
             patch.object(chrome_control, "is_debug_port_open", side_effect=[False, True]), \
             patch.object(chrome_control, "find_chrome_exe", return_value=__file__), \
             patch.object(chrome_control.subprocess, "Popen") as popen, \
             patch.object(Path, "mkdir"):
            ok, msg = chrome_control.launch_debug_chrome()
        self.assertTrue(ok)
        cmd = popen.call_args.args[0]
        self.assertIn("--remote-debugging-port=9222", cmd)
        self.assertTrue(any(arg.startswith("--user-data-dir=") and "MiviChromeProfile" in arg for arg in cmd))

    def test_windows_setting_allowlist_and_restart_confirmation(self):
        with patch.object(tools.subprocess, "Popen") as popen:
            ok, msg = tools.windows_setting("lock_screen")
            self.assertTrue(ok)
            popen.assert_called_once_with(["rundll32.exe", "user32.dll,LockWorkStation"], shell=False)

        with patch.object(tools.subprocess, "Popen") as popen:
            ok, msg = tools.windows_setting("restart", confirm=lambda *_a: False)
            self.assertFalse(ok)
            popen.assert_not_called()

        with patch.object(tools.subprocess, "Popen") as popen:
            ok, msg = tools.windows_setting("restart", confirm=lambda *_a: True)
            self.assertTrue(ok)
            popen.assert_called_once_with(["shutdown", "/r", "/t", "5"], shell=False)

        with patch.object(tools, "_set_windows_radio", return_value=(True, "Wi-Fi turned off.")) as radio:
            self.assertEqual(tools.windows_setting("wifi_off"), (True, "Wi-Fi turned off."))
            radio.assert_called_once_with("WiFi", "Off")

        self.assertFalse(tools.windows_setting("format_disk")[0])

    def test_confirm_after_action_reports_honestly(self):
        win = Mock()
        with patch.object(tools, "_find_best_hwnd", return_value=None), \
             patch.object(tools, "_find_matching_windows", return_value=[win]), \
             patch.object(tools, "_force_foreground"), \
             patch.object(tools.time, "sleep") as sleep, \
             patch.object(tools, "_foreground_window_title", return_value="Notepad"):
            ok, msg = tools.switch_app("chrome")
        sleep.assert_called_once_with(0.4)
        self.assertFalse(ok)
        self.assertIn("Notepad", msg)

        with patch.object(tools, "CHROME_DEBUG_ENABLED", True), \
             patch("chrome_control.launch_debug_chrome", return_value=(True, "ok")), \
             patch.object(tools.time, "sleep") as sleep, \
             patch.object(tools, "_foreground_window_title", return_value="Terminal"):
            ok, msg = tools.open_app("chrome")
        sleep.assert_called_once_with(0.4)
        self.assertTrue(ok)
        self.assertEqual(msg, "Chrome opened, but it isn't focused yet.")

    def test_fast_router_and_llm_tools(self):
        cases = {
            "go to sleep": {"sleep": True},
            "stop listening": {"sleep": True},
            "turn off wifi": ("windows_setting", {"action": "wifi_off"}),
            "turn on bluetooth": ("windows_setting", {"action": "bluetooth_on"}),
            "lock screen": ("windows_setting", {"action": "lock_screen"}),
            "restart computer": ("windows_setting", {"action": "restart"}),
            "look at my screen": ("describe_screen", {"question": "What is on my screen?"}),
            "click the Download button": (
                "look_and_click", {"target": "Download button", "double_click": False, "right_click": False}
            ),
            "switch to my previous Gemini chat": (
                "switch_app_chat", {"app": "gemini", "target": "previous chat"}
            ),
            "open Downloads folder": ("open_folder", {"folder": "downloads"}),
        }
        for phrase, expected in cases.items():
            with self.subTest(phrase):
                res = fast_router.route_fast(phrase)
                if isinstance(expected, dict):
                    self.assertTrue(res.get("sleep"))
                else:
                    self.assertEqual(res["actions"], [{"tool": expected[0], "args": expected[1]}])
        for name in (
            "describe_screen", "look_and_click", "drag_and_drop",
            "fill_form_visually", "switch_app_chat", "windows_setting", "open_folder",
        ):
            self.assertIn(name, llm_router.VALID_TOOLS)


if __name__ == "__main__":
    unittest.main()
