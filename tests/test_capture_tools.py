"""Offline unit tests for screen recorder, voice memo frame tap, screen utilities, windows_setting, pill indicator, and routing."""
from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

import mivi.audio.audio_io as audio_io
import mivi.tools.capture_tools as capture_tools
import mivi.core.config as config
import mivi.core.fast_router as fast_router
import mivi.core.tool_registry as tool_registry
import mivi.tools.tools as tools
from mivi.ui.ui_pill import MiviPill


class _FakeProc:
    def __init__(self, alive: bool = True, returncode: int = 0) -> None:
        self._alive = alive
        self.returncode = None if alive else returncode
        self.stdin = Mock()
        self.stderr = io.BytesIO(b"")
        self.terminated = False
        self.killed = False
        self.waited = False

    def poll(self):
        return None if self._alive else (self.returncode if self.returncode is not None else 0)

    def wait(self, timeout=None):
        del timeout
        self.waited = True
        self._alive = False
        self.returncode = 0
        return 0

    def terminate(self):
        self.terminated = True
        self._alive = False

    def kill(self):
        self.killed = True
        self._alive = False


class CaptureToolsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def tearDown(self) -> None:
        capture_tools.set_audio_manager(None)
        capture_tools.set_recording_indicator_callback(None)
        capture_tools._cached_caps = None

    def test_a_and_b_screen_recorder_start_refuses_duplicate_and_stop_sends_q(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rec_dir = Path(tmp)
            proc = _FakeProc(alive=True)
            indicators: list[tuple[bool, str]] = []
            capture_tools.set_recording_indicator_callback(lambda a, k: indicators.append((a, k)))

            def fake_popen(cmd, **_kwargs):
                # Create non-empty fake MP4 output path at end of cmd.
                Path(cmd[-1]).write_bytes(b"\x00\x00\x00\x18ftypmp42fakevideo")
                return proc

            rec = capture_tools.ScreenRecorder()
            with patch.object(config, "RECORDINGS_DIR", rec_dir), \
                 patch.object(capture_tools.shutil, "which", return_value="C:/ffmpeg/ffmpeg.exe"), \
                 patch.object(capture_tools, "_probe_ffmpeg", return_value=(True, True)), \
                 patch.object(capture_tools.subprocess, "Popen", side_effect=fake_popen), \
                 patch.object(capture_tools.time, "sleep"):
                started = rec.start(mode="full", fps=30, with_audio=False)
                self.assertTrue(started["ok"])
                self.assertTrue(started["verified"])
                self.assertEqual(indicators[-1], (True, "screen"))

                # Duplicate concurrent start MUST be refused.
                dup = rec.start(mode="full")
                self.assertFalse(dup["ok"])
                self.assertFalse(dup["verified"])
                self.assertIn("already", dup["reason"].lower())

                stopped = rec.stop()
                self.assertTrue(stopped["ok"])
                self.assertTrue(stopped["verified"])
                proc.stdin.write.assert_called_once_with(b"q\n")
                proc.stdin.flush.assert_called_once()
                self.assertTrue(proc.waited)
                self.assertFalse(proc.terminated)
                self.assertFalse(proc.killed)
                self.assertGreater(Path(stopped["data"]["path"]).stat().st_size, 0)
                self.assertEqual(indicators[-1], (False, "screen"))

    def test_c_screen_recorder_missing_ffmpeg_returns_ok_false(self) -> None:
        rec = capture_tools.ScreenRecorder()
        with patch.object(capture_tools.shutil, "which", return_value=None):
            res = rec.start(mode="full")
        self.assertFalse(res["ok"])
        self.assertFalse(res["verified"])
        self.assertIn("FFmpeg not found", res["reason"])
        self.assertIn("Win+Shift+R", res["reason"])

    def test_screen_recorder_retries_with_safe_fallback_if_hw_exits_early(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rec_dir = Path(tmp)
            dead_proc = _FakeProc(alive=False, returncode=1)
            dead_proc.stderr = io.BytesIO(b"h264_qsv init failed\n")
            good_proc = _FakeProc(alive=True)
            cmds: list[list[str]] = []

            def fake_popen(cmd, **_kwargs):
                cmds.append(cmd)
                if len(cmds) == 1:
                    return dead_proc
                Path(cmd[-1]).write_bytes(b"mp4data")
                return good_proc

            rec = capture_tools.ScreenRecorder()
            with patch.object(config, "RECORDINGS_DIR", rec_dir), \
                 patch.object(capture_tools.shutil, "which", return_value="ffmpeg.exe"), \
                 patch.object(capture_tools, "_probe_ffmpeg", return_value=(True, True)), \
                 patch.object(capture_tools.subprocess, "Popen", side_effect=fake_popen), \
                 patch.object(capture_tools.time, "sleep"):
                res = rec.start(mode="full")
            self.assertTrue(res["ok"])
            self.assertEqual(len(cmds), 2)
            self.assertIn("h264_qsv", cmds[0])
            self.assertIn("gdigrab", cmds[1])
            self.assertIn("libx264", cmds[1])
            rec.stop()

    def test_d_voice_memo_uses_shared_audio_manager_tap_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rec_dir = Path(tmp)
            am = audio_io.AudioManager()
            am.set_mode(audio_io.AudioMode.IDLE_WAKE)
            capture_tools.set_audio_manager(am)
            memo = capture_tools.VoiceMemoRecorder()

            with patch.object(config, "RECORDINGS_DIR", rec_dir), \
                 patch.object(audio_io.sd, "InputStream") as stream_cls:
                s = memo.start()
                self.assertTrue(s["ok"])
                self.assertIn("voice_memo", am._frame_taps)
                stream_cls.assert_not_called()

                chunk = np.full((512, 1), 800, dtype=np.int16)
                for _ in range(5):
                    am._on_audio(chunk, 512, None, None)

                self.assertEqual(am.mode, audio_io.AudioMode.IDLE_WAKE)
                done = memo.stop()
                self.assertTrue(done["ok"])
                self.assertTrue(done["verified"])
                self.assertNotIn("voice_memo", am._frame_taps)
                saved = Path(done["data"]["path"])
                self.assertTrue(saved.name.startswith("memo_") and saved.suffix == ".wav")
                self.assertGreater(saved.stat().st_size, 0)

    def test_e_screen_utility_pick_color_formats_hex_and_rgb(self) -> None:
        fake_shot = Mock()
        fake_shot.pixel.return_value = (18, 52, 255)
        fake_sct = Mock()
        fake_sct.__enter__ = Mock(return_value=fake_sct)
        fake_sct.__exit__ = Mock(return_value=False)
        fake_sct.grab.return_value = fake_shot

        with patch("win32api.GetCursorPos", return_value=(100, 200)), \
             patch("mss.mss", return_value=fake_sct), \
             patch("pyperclip.copy") as copy_fn:
            res = capture_tools.screen_utility("pick_color")

        self.assertTrue(res["ok"])
        self.assertTrue(res["verified"])
        self.assertEqual(res["data"]["hex"], "#1234FF")
        self.assertEqual(res["data"]["rgb"], "rgb(18, 52, 255)")
        copy_fn.assert_called_once_with("#1234FF")

    def test_screen_utility_copy_text_marks_untrusted(self) -> None:
        with patch("mivi.tools.vision_tools.describe_screen", return_value=(True, "Hello Screen")), \
             patch("pyperclip.copy") as copy_fn:
            res = tools.execute_action("screen_utility", {"action": "copy_text"})
        self.assertTrue(res.ok)
        self.assertTrue(res.untrusted)
        copy_fn.assert_called_once_with("Hello Screen")

    def test_f_windows_setting_keep_awake_flags_and_display_off(self) -> None:
        fake_k32 = Mock()
        fake_k32.SetThreadExecutionState.return_value = 0x80000000
        fake_u32 = Mock()
        fake_windll = Mock(kernel32=fake_k32, user32=fake_u32)

        with patch.object(tools.ctypes, "windll", fake_windll):
            r_on = tools.windows_setting("keep_awake_on")
            r_off = tools.windows_setting("keep_awake_off")
            r_disp = tools.windows_setting("display_off")

        self.assertTrue(r_on["ok"] and r_on["verified"])
        self.assertTrue(r_off["ok"] and r_off["verified"])
        self.assertTrue(r_disp["ok"] and r_disp["verified"])
        self.assertEqual(fake_k32.SetThreadExecutionState.call_args_list[0].args, (0x80000003,))
        self.assertEqual(fake_k32.SetThreadExecutionState.call_args_list[1].args, (0x80000000,))
        fake_u32.SendMessageW.assert_called_once_with(0xFFFF, 0x0112, 0xF170, 2)

    def test_pill_recording_indicator_toggles_and_paints(self) -> None:
        pill = MiviPill(settings=Mock())
        try:
            pill.set_recording_indicator(True, "screen")
            self.assertTrue(pill._rec_active)
            self.assertTrue(pill._record_btn.is_active())
            self.assertEqual(pill._record_btn.text(), "00:00")
            self.assertEqual(pill._record_btn._icon_name, "stop_square")
            self.assertFalse(pill.grab().isNull())

            pill._rec_started_at -= 14.2
            pill._update_rec_timer()
            self.assertEqual(pill._record_btn.text(), "00:14")

            pill.set_recording_indicator(True, "memo")
            self.assertTrue(pill._rec_active)
            self.assertEqual(pill._record_btn._icon_name, "stop_square")

            pill.set_recording_indicator(False, "memo")
            self.assertFalse(pill._rec_active)
            self.assertFalse(pill._record_btn.is_active())
            self.assertEqual(pill._record_btn.text(), "Record")
            self.assertEqual(pill._record_btn._icon_name, "record_dot")
        finally:
            pill.hide_tray()
            pill.close()

    def test_g_fast_lane_routes_and_tool_cap_at_most_16(self) -> None:
        cases = {
            "start screen recording": [{"tool": "screen_recorder", "args": {"action": "start", "mode": "full", "with_audio": False}}],
            "record my screen": [{"tool": "screen_recorder", "args": {"action": "start", "mode": "full", "with_audio": False}}],
            "record this window": [{"tool": "screen_recorder", "args": {"action": "start", "mode": "active", "with_audio": False}}],
            "start recording with audio": [{"tool": "screen_recorder", "args": {"action": "start", "mode": "full", "with_audio": True}}],
            "stop screen recording": [{"tool": "screen_recorder", "args": {"action": "stop"}}],
            "stop recording": [{"tool": "screen_recorder", "args": {"action": "stop"}}],
            "turn off screen recording": [{"tool": "screen_recorder", "args": {"action": "stop"}}],
            "record a region": [{"tool": "screen_recorder", "args": {"action": "region"}}],
            "open latest recording": [{"tool": "screen_recorder", "args": {"action": "open_latest"}}],
            "start voice memo": [{"tool": "voice_memo", "args": {"action": "start"}}],
            "stop voice memo": [{"tool": "voice_memo", "args": {"action": "stop"}}],
            "transcribe last voice memo": [{"tool": "voice_memo", "args": {"action": "transcribe_last"}}],
            "region screenshot": [{"tool": "screen_utility", "args": {"action": "region_snip"}}],
            "snipping tool": [{"tool": "screen_utility", "args": {"action": "region_snip"}}],
            "pick color": [{"tool": "screen_utility", "args": {"action": "pick_color"}}],
            "what color is this": [{"tool": "screen_utility", "args": {"action": "pick_color"}}],
            "copy text from screen": [{"tool": "screen_utility", "args": {"action": "copy_text"}}],
            "keep screen awake": [{"tool": "windows_setting", "args": {"action": "keep_awake_on"}}],
            "caffeine mode off": [{"tool": "windows_setting", "args": {"action": "keep_awake_off"}}],
            "turn off display": [{"tool": "windows_setting", "args": {"action": "display_off"}}],
            "do not disturb on": [{"tool": "windows_setting", "args": {"action": "dnd_on"}}],
            "do not disturb off": [{"tool": "windows_setting", "args": {"action": "dnd_off"}}],
            "mute mic": [{"tool": "windows_setting", "args": {"action": "mic_mute"}}],
            "unmute mic": [{"tool": "windows_setting", "args": {"action": "mic_unmute"}}],
        }
        for phrase, expected in cases.items():
            with self.subTest(phrase=phrase):
                plan = fast_router.route_fast(phrase)
                self.assertIsNotNone(plan, f"No fast route for {phrase!r}")
                self.assertEqual(plan["actions"], expected)
                doms = tool_registry.select_tool_domains(phrase)
                tmap = tool_registry.get_tool_map_for_domains(doms, transcript=phrase)
                self.assertLessEqual(len(tmap), 16, f"{phrase!r} exceeded 16 tools: {len(tmap)}")


if __name__ == "__main__":
    unittest.main()
