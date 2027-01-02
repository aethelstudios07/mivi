"""Offline ON/OFF regression tests for the hands-free feature pack."""
from __future__ import annotations

import os
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import mivi.core.config as config# noqa: E402
import mivi.core.fast_router as fast_router# noqa: E402
import mivi.core.macros as macros# noqa: E402
import mivi.app as main# noqa: E402


def _make_controller():
    with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer") as tts, \
         patch.object(main, "MiviPill"), patch.object(main, "WakeWordListener"), \
         patch.object(main, "BargeInListener"):
        tts.return_value.muted = False
        ctrl = main.MiviController(Mock())
    return ctrl


class VoiceStopTests(unittest.TestCase):
    def test_defaults_off_in_config_and_example(self) -> None:
        self.assertFalse(config.DEFAULT_CONFIG["features"]["voice_stop"])
        example = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))
        self.assertFalse(example["features"]["voice_stop"])

    def test_off_state_does_not_match_stop_or_cancel(self) -> None:
        with patch.dict(config.FEATURES, {"voice_stop": False}):
            self.assertIsNone(fast_router.route_fast("stop"))
            self.assertIsNone(fast_router.route_fast("cancel"))
            self.assertIsNone(fast_router.route_fast("Stop."))
            self.assertIsNone(fast_router.route_fast("Cancel!"))

    def test_on_state_matches_strictly_bare_stop_and_cancel_only(self) -> None:
        with patch.dict(config.FEATURES, {"voice_stop": True}):
            for phrase in ("stop", "Stop.", "cancel", "Cancel!", "please stop"):
                with self.subTest(match=phrase):
                    plan = fast_router.route_fast(phrase)
                    self.assertEqual(plan, {"reply": "Stopped.", "actions": [], "voice_stop": True})

            # Must NEVER intercept compound commands.
            self.assertEqual(
                fast_router.route_fast("stop recording")["actions"][0]["tool"],
                "screen_recorder",
            )
            self.assertEqual(
                fast_router.route_fast("stop voice memo")["actions"][0]["tool"],
                "voice_memo",
            )
            self.assertIsNone(fast_router.route_fast("stop dictation"))

    def test_cancel_during_pending_action_cancels_pending_instead_of_stop_all(self) -> None:
        ctrl = _make_controller()
        ctrl._pending.set("trash_file", {"path": "a.txt"}, "Trash a.txt", reason="sensitive_action")
        with patch.dict(config.FEATURES, {"voice_stop": True}), \
             patch.object(ctrl, "stop_all") as stop_all, \
             patch.object(ctrl, "_speak_with_barge_in"):
            ctrl._process_text_command(
                "cancel",
                session_id=ctrl._session_id,
                cancel_event=ctrl._active_cancel,
                from_text=True,
            )
        stop_all.assert_not_called()
        self.assertIsNone(ctrl._pending.get())

    def test_voice_stop_command_calls_stop_all_and_halts_macro_between_steps(self) -> None:
        ctrl = _make_controller()
        with patch.dict(config.FEATURES, {"voice_stop": True}), \
             patch.object(ctrl, "stop_all") as stop_all:
            ctrl._process_text_command(
                "stop",
                session_id=ctrl._session_id,
                cancel_event=ctrl._active_cancel,
                from_text=True,
            )
        stop_all.assert_called_once()

        # Macro stops cleanly between steps when cancel_event is set during step 1.
        cancel_ev = threading.Event()
        calls: list[str] = []

        def fake_open_app(name: str):
            calls.append(name)
            cancel_ev.set()
            return True, f"Opened {name}"

        fake_macros = {
            "demo": {
                "name": "demo",
                "triggers": ["demo"],
                "reply": "Done",
                "steps": [
                    {"action": "open_app", "name": "notepad"},
                    {"action": "open_app", "name": "chrome"},
                ],
            }
        }
        with patch.object(macros, "load_macros", return_value=fake_macros), \
             patch("mivi.tools.tools.open_app", side_effect=fake_open_app):
            ok, msg = macros.run_macro("demo", cancel_event=cancel_ev)
        self.assertFalse(ok)
        self.assertIn("canceled", msg.lower())
        self.assertEqual(calls, ["notepad"])

    def test_tts_playback_gates_voice_stop_wake_mode(self) -> None:
        ctrl = _make_controller()
        fake_am = Mock()
        fake_am.mode = main.AudioMode.IDLE_WAKE
        ctrl._audio_manager = fake_am
        ctrl._action_loop_active = True
        ctrl._tts.muted = True  # Even when muted/no barge-in, IDLE_WAKE must pause during TTS.
        with patch.dict(config.FEATURES, {"voice_stop": True}):
            ctrl._speak_with_barge_in("Hello", ctrl._session_id, ctrl._active_cancel, allow_barge_in=False)
        modes_set = [call.args[0] for call in fake_am.set_mode.call_args_list]
        self.assertEqual(modes_set[0], main.AudioMode.PAUSED)
        self.assertEqual(modes_set[-1], main.AudioMode.IDLE_WAKE)

    def test_voice_stop_wake_check_calls_stop_all_on_bare_stop_on_shared_stream(self) -> None:
        ctrl = _make_controller()
        fake_am = Mock()
        fake_am.mode = main.AudioMode.IDLE_WAKE
        fake_am.wait_for_silence.return_value = True
        fake_am.stop_capture.return_value = b"wav"
        fake_am.last_capture_meta.return_value = {"max_rms": 0.02, "speech_started": True, "vad_chunks": 5}
        ctrl._audio_manager = fake_am
        ctrl._action_loop_active = True
        with patch.dict(config.FEATURES, {"voice_stop": True}), \
             patch.object(main, "transcribe_audio", return_value="Stop."), \
             patch.object(ctrl, "stop_all") as stop_all:
            ctrl._run_voice_stop_check()
        stop_all.assert_called_once()


class ShowNumbersOverlayTests(unittest.TestCase):
    def test_physical_to_logical_mapping_across_mixed_dpi_monitors(self) -> None:
        import mivi.ui.number_overlay as number_overlay

        monitors = [
            {"phys_rect": (0, 0, 2880, 1800), "log_origin": (0.0, 0.0), "dpr": 1.5},
            {"phys_rect": (2880, 0, 4800, 1080), "log_origin": (1920.0, 0.0), "dpr": 1.0},
        ]
        # Primary 150% laptop screen: physical (300, 150) -> logical (200, 100).
        self.assertEqual(
            number_overlay.physical_to_logical_point(300, 150, monitors),
            (200.0, 100.0),
        )
        # Secondary 100% external monitor: physical (3080, 200) -> logical (2120, 200).
        self.assertEqual(
            number_overlay.physical_to_logical_point(3080, 200, monitors),
            (2120.0, 200.0),
        )

    def test_overlay_local_layout_across_dpi_100_125_150_and_secondary_monitor(self) -> None:
        import mivi.ui.number_overlay as number_overlay

        cases = [
            (
                "primary_100",
                [{"phys_rect": (0, 0, 1920, 1080), "log_origin": (0.0, 0.0), "log_size": (1920.0, 1080.0), "dpr": 1.0}],
                (0, 0, 1920, 1080),
                [
                    {"name": "TopLeft", "rect": [0, 0, 40, 30]},
                    {"name": "Mid", "rect": [960, 540, 1040, 580]},
                    {"name": "FarEdge", "rect": [1915, 1075, 1930, 1090]},
                ],
                1.0,
            ),
            (
                "primary_125",
                [{"phys_rect": (0, 0, 1920, 1080), "log_origin": (0.0, 0.0), "log_size": (1536.0, 864.0), "dpr": 1.25}],
                (0, 0, 1920, 1080),
                [
                    {"name": "A", "rect": [250, 125, 375, 175]},
                    {"name": "Edge", "rect": [1910, 1070, 1920, 1080]},
                ],
                1.25,
            ),
            (
                "primary_150",
                [{"phys_rect": (0, 0, 2880, 1800), "log_origin": (0.0, 0.0), "log_size": (1920.0, 1200.0), "dpr": 1.5}],
                (0, 0, 2880, 1800),
                [
                    {"name": "A", "rect": [300, 150, 450, 210]},
                    {"name": "Edge", "rect": [2870, 1790, 2880, 1800]},
                ],
                1.5,
            ),
            (
                "secondary_nonzero_origin_125",
                [
                    {"phys_rect": (0, 0, 2880, 1800), "log_origin": (0.0, 0.0), "log_size": (1920.0, 1200.0), "dpr": 1.5},
                    {"phys_rect": (2880, 300, 5440, 1740), "log_origin": (1920.0, 200.0), "log_size": (2048.0, 1152.0), "dpr": 1.25},
                ],
                (2900, 320, 4800, 1400),
                [
                    {"name": "SecA", "rect": [3130, 550, 3250, 600]},
                    {"name": "SecEdge", "rect": [5430, 1730, 5440, 1740]},
                ],
                1.25,
            ),
        ]
        for label, monitors, win_rect, elems, expected_dpr in cases:
            with self.subTest(case=label):
                geom, dpr, entries, _screen = number_overlay.compute_overlay_layout(
                    elems, monitors=monitors, target_window_rect=win_rect
                )
                ox, oy, ow, oh = geom
                self.assertAlmostEqual(dpr, expected_dpr)
                self.assertGreater(ow, 0)
                self.assertGreater(oh, 0)
                self.assertEqual(len(entries), len(elems))
                for e in entries:
                    lx, ly = e["local_pos"]
                    self.assertGreaterEqual(lx, 0.0)
                    self.assertGreaterEqual(ly, 0.0)
                    self.assertLess(lx, ow)
                    self.assertLess(ly, oh)
                if label == "secondary_nonzero_origin_125":
                    self.assertEqual((ox, oy), (1920, 200))
                    # (3130 - 2880) / 1.25 = 200, (550 - 300) / 1.25 = 200.
                    self.assertEqual(entries[0]["local_pos"], (200.0, 200.0))

    def test_click_through_exstyle_never_forces_ws_ex_layered(self) -> None:
        import inspect
        import mivi.ui.number_overlay as number_overlay

        src = inspect.getsource(number_overlay.apply_click_through_exstyle)
        self.assertNotIn("0x00080000", src)
        self.assertNotIn("cur | flags", src)
        self.assertIn("WS_EX_TRANSPARENT", src)
        self.assertIn("WS_EX_NOACTIVATE", src)
        self.assertIn("WS_EX_TOOLWINDOW", src)

    def test_uia_walk_respects_timeout_and_limit(self) -> None:
        import mivi.tools.uia_tools as uia_tools

        class _SlowNode:
            def __init__(self, idx: int) -> None:
                self.ControlTypeName = "ButtonControl"
                self.IsOffscreen = False
                self.Name = f"Btn {idx}"
                self.AutomationId = f"btn_{idx}"
                self.BoundingRectangle = Mock(left=10, top=10, right=80, bottom=40)

            def GetChildren(self):
                import time as _t
                _t.sleep(0.03)
                return [_SlowNode(1), _SlowNode(2)]

        fake_auto = Mock()
        fake_auto.ControlFromHandle.return_value = _SlowNode(0)
        cm = Mock()
        cm.__enter__ = Mock(return_value=None)
        cm.__exit__ = Mock(return_value=False)
        fake_auto.UIAutomationInitializerInThread.return_value = cm

        with patch("os.name", "nt"), patch.dict(sys.modules, {"uiautomation": fake_auto}):
            items = uia_tools.uia_list_elements(max_depth=5, limit=40, hwnd=1234, timeout_seconds=0.06)
        self.assertLess(len(items), 40)

    def test_overlay_uses_signals_and_click_number_enforces_safety_gate(self) -> None:
        import mivi.ui.number_overlay as number_overlay

        ctrl = _make_controller()
        number_overlay._set_overlay_state(False)
        fake_items = [
            {"name": "Delete project", "automation_id": "del", "control_type": "ButtonControl", "rect": [10, 10, 90, 40]},
            {"name": "Save draft", "automation_id": "save", "control_type": "ButtonControl", "rect": [100, 10, 180, 40]},
        ]
        # Verify request_show updates thread-safe state and emits signal (never touches QWidget directly).
        emitted: list[tuple[int, object]] = []
        ctrl._number_overlay.show_requested.disconnect()
        ctrl._number_overlay.show_requested.connect(lambda hwnd, entries: emitted.append((hwnd, entries)))
        with patch.dict(config.FEATURES, {"show_numbers": True}), \
             patch("mivi.tools.uia_tools.uia_list_elements", return_value=fake_items), \
             patch.object(number_overlay, "_query_qt_monitors", return_value=[
                 {"phys_rect": (0, 0, 1920, 1080), "log_origin": (0.0, 0.0), "dpr": 1.0}
             ]):
            ctrl._handle_number_overlay_command(
                "show_numbers", {}, transcript="show numbers",
                session_id=ctrl._session_id, cancel_event=ctrl._active_cancel,
                active_window={"hwnd": 42, "process": "chrome.exe", "title": "App"},
                turn_saw_untrusted=False, from_text=True,
            )
        self.assertEqual(len(emitted), 1)
        self.assertEqual(emitted[0][0], 42)
        self.assertTrue(number_overlay.is_overlay_visible())

        # Risky badge ("Delete project") MUST arm PendingAction and NOT click!
        with patch.dict(config.FEATURES, {"show_numbers": True}), \
             patch("mivi.tools.uia_tools._click_rect_center") as click_mock, \
             patch.object(ctrl, "_arm_pending_action") as arm_mock:
            ctrl._handle_number_overlay_command(
                "click_number", {"index": 1}, transcript="click 1",
                session_id=ctrl._session_id, cancel_event=ctrl._active_cancel,
                active_window={"hwnd": 42, "process": "chrome.exe", "title": "App"},
                turn_saw_untrusted=False, from_text=True,
            )
        click_mock.assert_not_called()
        arm_mock.assert_called_once()
        self.assertEqual(arm_mock.call_args.args[0], "uia_click")
        self.assertFalse(number_overlay.is_overlay_visible())

        # Safe badge ("Save draft") clicks directly and hides overlay.
        number_overlay._set_overlay_state(True, hwnd=42, entries=[
            {"index": 2, "name": "Save draft", "automation_id": "save", "control_type": "ButtonControl", "rect": [100, 10, 180, 40]}
        ])
        with patch.dict(config.FEATURES, {"show_numbers": True}), \
             patch("mivi.tools.uia_tools._click_rect_center") as click_mock:
            ctrl._handle_number_overlay_command(
                "click_number", {"index": 2}, transcript="click 2",
                session_id=ctrl._session_id, cancel_event=ctrl._active_cancel,
                active_window={"hwnd": 42, "process": "chrome.exe", "title": "App"},
                turn_saw_untrusted=False, from_text=True,
            )
        click_mock.assert_called_once_with([100, 10, 180, 40])
        self.assertFalse(number_overlay.is_overlay_visible())

    def test_main_wires_show_numbers_off_does_not_invoke_overlay(self) -> None:
        ctrl = _make_controller()
        with patch.dict(config.FEATURES, {"show_numbers": False}), \
             patch.object(ctrl, "_handle_number_overlay_command") as handler, \
             patch.object(main, "route_command", return_value={"reply": "Nope", "actions": []}):
            ctrl._process_text_command(
                "show numbers",
                session_id=ctrl._session_id,
                cancel_event=ctrl._active_cancel,
                from_text=True,
            )
        handler.assert_not_called()


class DictationTests(unittest.TestCase):
    def test_defaults_off_and_routes_only_when_enabled(self) -> None:
        self.assertFalse(config.DEFAULT_CONFIG["features"]["dictation"])
        example = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))
        self.assertFalse(example["features"]["dictation"])
        with patch.dict(config.FEATURES, {"dictation": False}):
            self.assertIsNone(fast_router.route_fast("start dictation"))
            self.assertIsNone(fast_router.route_fast("stop dictation"))
        with patch.dict(config.FEATURES, {"dictation": True}):
            self.assertEqual(
                fast_router.route_fast("Start dictation.")["actions"],
                [{"tool": "start_dictation", "args": {}}],
            )
            self.assertEqual(
                fast_router.route_fast("Stop dictation.")["actions"],
                [{"tool": "stop_dictation", "args": {}}],
            )

    def test_phrase_normalization_newline_terminal_guard_clipboard_and_scratch(self) -> None:
        import mivi.audio.dictation as dictation

        # Trailing periods & casing normalized before command matching.
        self.assertEqual(dictation.classify_dictation_utterance("Stop dictation."), ("stop", ""))
        self.assertEqual(dictation.classify_dictation_utterance("  Scratch that! "), ("scratch", ""))
        self.assertEqual(dictation.classify_dictation_utterance("New line."), ("new_line", "\n"))
        self.assertEqual(dictation.classify_dictation_utterance("NEW PARAGRAPH."), ("new_paragraph", "\n\n"))

        win_doc = {"hwnd": 77, "process": "notepad.exe", "title": "notes.txt - Notepad"}
        win_other = {"hwnd": 88, "process": "chrome.exe", "title": "Other"}
        win_term = {"hwnd": 99, "process": "WindowsTerminal.exe", "title": "PowerShell"}

        clip_state = ["KEEP_ME"]

        def fake_paste_clip():
            return clip_state[0]

        def fake_copy_clip(val: str):
            clip_state[0] = val

        sess = dictation.DictationSession(
            get_active_window=lambda: win_doc,
            transcribe_fn=lambda *a, **kw: "",
        )
        with patch("mivi.tools.tools.clipboard_has_non_text", return_value=False), \
             patch("mivi.audio.dictation.pyperclip.paste", side_effect=fake_paste_clip), \
             patch("mivi.audio.dictation.pyperclip.copy", side_effect=fake_copy_clip), \
             patch("mivi.audio.dictation.pyautogui.hotkey") as hotkey_mock, \
             patch("mivi.audio.dictation.pyautogui.press") as press_mock, \
             patch("mivi.audio.dictation.time.sleep"):
            # Insert plain text -> preserves user clipboard!
            ok, _msg, should_stop = sess.handle_utterance("Hello world", active_window=win_doc)
            self.assertTrue(ok)
            self.assertFalse(should_stop)
            self.assertEqual(clip_state[0], "KEEP_ME")
            hotkey_mock.assert_called_with("ctrl", "v")
            self.assertEqual(sess.last_insertion()["count"], len("Hello world"))

            # Scratch that refuses when focus moved to a different hwnd!
            ok, msg, _ = sess.handle_utterance("Scratch that.", active_window=win_other)
            self.assertFalse(ok)
            self.assertIn("focus", msg.lower())
            press_mock.assert_not_called()

            # Scratch that deletes exact inserted count with fast interval on same hwnd.
            ok, _msg, _ = sess.handle_utterance("Scratch that.", active_window=win_doc)
            self.assertTrue(ok)
            press_mock.assert_called_once_with("backspace", presses=len("Hello world"), interval=0.002)

            # New line / new paragraph send Shift+Enter (NEVER plain Enter).
            hotkey_mock.reset_mock()
            ok, _msg, _ = sess.handle_utterance("New line.", active_window=win_doc)
            self.assertTrue(ok)
            hotkey_mock.assert_called_once_with("shift", "enter")

            hotkey_mock.reset_mock()
            ok, _msg, _ = sess.handle_utterance("New paragraph.", active_window=win_doc)
            self.assertTrue(ok)
            self.assertEqual(hotkey_mock.call_count, 2)
            for call in hotkey_mock.call_args_list:
                self.assertEqual(call.args, ("shift", "enter"))

            # Disabled inside terminal windows (no Shift+Enter or Enter sent).
            hotkey_mock.reset_mock()
            ok, msg, _ = sess.handle_utterance("New line.", active_window=win_term)
            self.assertFalse(ok)
            self.assertIn("terminal", msg.lower())
            hotkey_mock.assert_not_called()

    def test_dictation_exits_gracefully_on_stt_rate_limit(self) -> None:
        import mivi.audio.dictation as dictation

        indicators: list[bool] = []
        emotions: list[str] = []
        fake_am = Mock()
        fake_am.mode = main.AudioMode.CAPTURING
        fake_am.wait_for_silence.return_value = True
        fake_am.stop_capture.return_value = b"wav"
        fake_am.last_capture_meta.return_value = {"max_rms": 0.02, "speech_started": True, "vad_chunks": 5}

        sess = dictation.DictationSession(
            get_active_window=lambda: {"hwnd": 1, "process": "notepad.exe", "title": "Note"},
            transcribe_fn=Mock(side_effect=RuntimeError("STT limit reached (HTTP 429)")),
            on_indicator=indicators.append,
            on_emotion=lambda emo, _ms: emotions.append(emo),
        )
        msg = sess.run(fake_am, threading.Event(), main.AudioMode)
        self.assertIn("limit", msg.lower())
        self.assertEqual(indicators, [True, False])
        self.assertIn("flicker", emotions)
        self.assertFalse(sess.is_active())


class FollowUpListeningTests(unittest.TestCase):
    def test_defaults_off_and_seconds_default_5(self) -> None:
        self.assertFalse(config.DEFAULT_CONFIG["features"]["follow_up_listening"])
        self.assertEqual(config.DEFAULT_CONFIG["features"]["follow_up_seconds"], 5)
        example = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))
        self.assertFalse(example["features"]["follow_up_listening"])
        self.assertEqual(example["features"]["follow_up_seconds"], 5)

    def test_off_state_preserves_existing_behavior(self) -> None:
        ctrl = _make_controller()
        ctrl._active_mode = False
        with patch.dict(config.FEATURES, {"follow_up_listening": False}), \
             patch.object(main, "route_command", return_value={"reply": "It is noon.", "actions": []}), \
             patch.object(ctrl, "_speak_with_barge_in"):
            ctrl._process_text_command(
                "what time is it",
                session_id=ctrl._session_id,
                cancel_event=ctrl._active_cancel,
                from_text=False,
            )
        self.assertFalse(ctrl._active_mode)

        # Active session still resets to ACTIVE_SESSION_SECONDS (60s) when follow-up is OFF.
        ctrl._active_mode = True
        with patch.dict(config.FEATURES, {"follow_up_listening": False}), \
             patch.object(config, "ACTIVE_SESSION_SECONDS", 60), \
             patch.object(main, "route_command", return_value={"reply": "It is noon.", "actions": []}), \
             patch.object(ctrl, "_speak_with_barge_in"), \
             patch("mivi.app.time.monotonic", return_value=100.0):
            ctrl._process_text_command(
                "what time is it",
                session_id=ctrl._session_id,
                cancel_event=ctrl._active_cancel,
                from_text=False,
            )
        self.assertTrue(ctrl._active_mode)
        self.assertEqual(ctrl._active_deadline, 160.0)

    def test_on_state_arms_follow_up_window_and_respects_smart_f8_sleep(self) -> None:
        ctrl = _make_controller()
        ctrl._active_mode = False
        with patch.dict(config.FEATURES, {"follow_up_listening": True}), \
             patch.object(config, "FEATURE_FOLLOW_UP_SECONDS", 5.0), \
             patch.object(main, "route_command", return_value={"reply": "It is noon.", "actions": []}), \
             patch.object(ctrl, "_speak_with_barge_in"), \
             patch("mivi.app.time.monotonic", return_value=200.0):
            ctrl._process_text_command(
                "what time is it",
                session_id=ctrl._session_id,
                cancel_event=ctrl._active_cancel,
                from_text=False,
            )
        self.assertTrue(ctrl._active_mode)
        self.assertEqual(ctrl._active_deadline, 205.0)

        # Smart F8 submit_and_sleep MUST NOT reopen follow-up listening.
        ctrl._active_mode = True
        ctrl._sleep_after_this_turn = True
        with patch.dict(config.FEATURES, {"follow_up_listening": True}), \
             patch.object(config, "FEATURE_FOLLOW_UP_SECONDS", 5.0), \
             patch.object(main, "route_command", return_value={"reply": "Done.", "actions": []}), \
             patch.object(ctrl, "_speak_with_barge_in"):
            ctrl._process_text_command(
                "what time is it",
                session_id=ctrl._session_id,
                cancel_event=ctrl._active_cancel,
                from_text=False,
            )
        # _finish_session clears _active_mode when _sleep_after_this_turn is True.
        fake_am = Mock()
        ctrl._audio_manager = fake_am
        ctrl._finish_session(ctrl._session_id)
        self.assertFalse(ctrl._active_mode)
        fake_am.set_mode.assert_called_with(main.AudioMode.IDLE_WAKE)

    def test_on_state_no_speech_timeout_returns_to_idle_wake_and_skips_silent_text(self) -> None:
        ctrl = _make_controller()
        # Silent typed command must never open the mic for follow-up.
        ctrl._active_mode = False
        with patch.dict(config.FEATURES, {"follow_up_listening": True}), \
             patch.object(config, "SILENT_TEXT_REPLIES", True), \
             patch.object(main, "route_command", return_value={"reply": "Hi.", "actions": []}), \
             patch.object(ctrl, "_speak_with_barge_in"):
            ctrl._process_text_command(
                "hello",
                session_id=ctrl._session_id,
                cancel_event=ctrl._active_cancel,
                from_text=True,
            )
        self.assertFalse(ctrl._active_mode)

        # Armed 5s window with no speech passes start_timeout<=5.0 and returns to IDLE_WAKE.
        fake_am = Mock()
        fake_am.wait_for_silence.return_value = False
        fake_am.last_exit_reason.return_value = "no_speech_timeout"
        ctrl._audio_manager = fake_am
        ctrl._active_mode = True
        ctrl._active_deadline = main.time.monotonic() + 5.0
        ready = threading.Event()
        ready.set()
        ctrl._finish_tap_listen(ctrl._session_id, ctrl._active_cancel, ready, active_wait=True)
        self.assertFalse(ctrl._active_mode)
        passed_timeout = fake_am.wait_for_silence.call_args.kwargs.get("start_timeout")
        self.assertIsNotNone(passed_timeout)
        self.assertLessEqual(passed_timeout, 5.1)
        fake_am.set_mode.assert_called_with(main.AudioMode.IDLE_WAKE)


class DomNumberingAndBridgeFixesTests(unittest.TestCase):
    def test_uia_bfs_finds_shallow_buttons_and_dedupes_overlapping_rects(self) -> None:
        import mivi.tools.uia_tools as uia_tools

        class _Node:
            def __init__(self, name: str, ctype: str, rect: tuple[int, int, int, int], children=None, auto_id: str = "", offscreen: bool = False, enabled: bool = True) -> None:
                self.Name = name
                self.ControlTypeName = ctype
                self.AutomationId = auto_id
                self.IsOffscreen = offscreen
                self.IsEnabled = enabled
                self.BoundingRectangle = Mock(left=rect[0], top=rect[1], right=rect[2], bottom=rect[3])
                self._children = children or []

            def GetChildren(self):
                return self._children

        # Build a deep distracting chain (depth 1..5) alongside a shallow sibling visible button.
        deep_leaf = _Node("Deep", "ButtonControl", (100, 500, 180, 530))
        deep_chain = _Node("Wrap4", "PaneControl", (0, 0, 1920, 1080), [deep_leaf])
        deep_chain = _Node("Wrap3", "PaneControl", (0, 0, 1920, 1080), [deep_chain])
        deep_chain = _Node("Wrap2", "PaneControl", (0, 0, 1920, 1080), [deep_chain])
        shallow_btn = _Node("Save", "ButtonControl", (200, 200, 280, 230))
        # Overlapping Chrome Maximize/Restore pair at (1828, 4).
        max_btn = _Node("Maximize", "ButtonControl", (1828, 4, 1874, 34), auto_id="Maximize")
        restore_btn = _Node("Restore", "ButtonControl", (1828, 4, 1874, 34), auto_id="Restore")
        root = _Node("Chrome", "WindowControl", (0, 0, 1920, 1080), [deep_chain, max_btn, restore_btn, shallow_btn])

        fake_auto = Mock()
        fake_auto.ControlFromHandle.return_value = root
        cm = Mock()
        cm.__enter__ = Mock(return_value=None)
        cm.__exit__ = Mock(return_value=False)
        fake_auto.UIAutomationInitializerInThread.return_value = cm

        with patch("os.name", "nt"), patch.dict(sys.modules, {"uiautomation": fake_auto}):
            items = uia_tools.uia_list_elements(max_depth=5, limit=10, hwnd=555, timeout_seconds=1.5)

        names = [i["name"] for i in items]
        self.assertIn("Save", names)
        # Client control 'Save' prioritized ahead of titlebar chrome.
        self.assertEqual(names[0], "Save")
        # Duplicate overlapping Maximize/Restore at (1828, 4) collapsed to ONE badge.
        top_right = [i for i in items if i["rect"][0] == 1828 and i["rect"][1] == 4]
        self.assertEqual(len(top_right), 1)

    def test_chrome_https_uses_dom_numbers_and_enforces_safety_gate_on_risky_label(self) -> None:
        import mivi.tools.chrome_bridge as chrome_bridge
        import mivi.ui.number_overlay as number_overlay

        ctrl = _make_controller()
        number_overlay._set_overlay_state(False)
        dom_items = [
            {"index": 1, "label": "Delete chat", "tag": "button", "href": ""},
            {"index": 2, "label": "New chat", "tag": "button", "href": ""},
        ]
        with patch.dict(config.FEATURES, {"show_numbers": True}), \
             patch.object(chrome_bridge, "is_connected", return_value=True), \
             patch.object(chrome_bridge, "show_dom_numbers", return_value=(True, {"ok": True, "count": 2, "tabId": 9, "items": dom_items})) as show_dom, \
             patch("mivi.tools.uia_tools.uia_list_elements") as uia_walk:
            ctrl._handle_number_overlay_command(
                "show_numbers", {}, transcript="show numbers",
                session_id=ctrl._session_id, cancel_event=ctrl._active_cancel,
                active_window={"hwnd": 321, "process": "chrome.exe", "title": "Chat"},
                turn_saw_untrusted=False, from_text=True,
            )
        show_dom.assert_called_once()
        uia_walk.assert_not_called()
        self.assertTrue(number_overlay.is_overlay_visible())
        self.assertEqual(number_overlay.get_overlay_mode(), "dom")

        # Risky DOM badge MUST hide overlay, arm PendingAction, and NEVER call click_dom_number!
        with patch.dict(config.FEATURES, {"show_numbers": True}), \
             patch.object(chrome_bridge, "is_connected", return_value=True), \
             patch.object(chrome_bridge, "hide_dom_numbers") as hide_dom, \
             patch.object(chrome_bridge, "click_dom_number") as click_dom, \
             patch.object(ctrl, "_arm_pending_action") as arm_mock:
            ctrl._handle_number_overlay_command(
                "click_number", {"index": 1}, transcript="click 1",
                session_id=ctrl._session_id, cancel_event=ctrl._active_cancel,
                active_window={"hwnd": 321, "process": "chrome.exe", "title": "Chat"},
                turn_saw_untrusted=False, from_text=True,
            )
        click_dom.assert_not_called()
        arm_mock.assert_called_once()
        self.assertEqual(arm_mock.call_args.args[0], "click_dom_target")
        self.assertFalse(number_overlay.is_overlay_visible())

        # Safe DOM badge calls click_dom_number directly.
        ctrl._number_overlay.set_dom_overlay(321, dom_items, tab_id=9)
        with patch.dict(config.FEATURES, {"show_numbers": True}), \
             patch.object(chrome_bridge, "click_dom_number", return_value=(True, {"ok": True, "verified": True})) as click_dom:
            ctrl._handle_number_overlay_command(
                "click_number", {"index": 2}, transcript="click 2",
                session_id=ctrl._session_id, cancel_event=ctrl._active_cancel,
                active_window={"hwnd": 321, "process": "chrome.exe", "title": "Chat"},
                turn_saw_untrusted=False, from_text=True,
            )
        click_dom.assert_called_once_with(2, tab_id=9)
        self.assertFalse(number_overlay.is_overlay_visible())
        del hide_dom

    def test_chrome_bridge_heartbeat_and_timeout_leave_no_hung_futures(self) -> None:
        import asyncio
        import json
        import tempfile
        import mivi.tools.chrome_bridge as chrome_bridge

        class _FakeWs:
            def __init__(self, incoming):
                self._incoming = list(incoming)
                self.sent = []
                self.state = type("S", (), {"name": "OPEN"})()
                self.request = type(
                    "Req",
                    (),
                    {"headers": {"Origin": "chrome-extension://" + "a" * 32}},
                )()

            async def send(self, data):
                self.sent.append(json.loads(data))

            async def recv(self):
                val = self._incoming.pop(0)
                return val(self) if callable(val) else json.dumps(val)

            async def close(self, code=1000, reason=""):
                self.state = type("S", (), {"name": "CLOSED"})()

            def __aiter__(self):
                return self

            async def __anext__(self):
                if not self._incoming:
                    raise StopAsyncIteration
                val = self._incoming.pop(0)
                return val(self) if callable(val) else json.dumps(val)

        async def scenario():
            with tempfile.TemporaryDirectory() as tmp:
                sp = Path(tmp) / "s.json"
                secret = chrome_bridge.load_or_create_bridge_secret(sp)
                srv = chrome_bridge.ChromeBridgeServer(secret_path=sp)

                def auth_reply(ws):
                    s_nonce = ws.sent[0]["server_nonce"]
                    proof = chrome_bridge.compute_client_proof(secret, s_nonce, "cli1")
                    return json.dumps({"type": "auth_response", "client_nonce": "cli1", "client_proof": proof})

                ws = _FakeWs([auth_reply, {"type": "ping"}])
                await srv._handle_client(ws)
                # Server must reply {"type": "pong"} to client ping.
                self.assertIn({"type": "pong"}, ws.sent)

                # Timeout cleans up pending dict completely (no hung futures).
                silent_ws = _FakeWs([])
                srv._client = silent_ws
                srv._client_conn_id = 5
                with self.assertRaises(asyncio.TimeoutError):
                    await srv._send_rpc("list_tabs", {}, timeout=0.05)
                self.assertEqual(srv._pending, {})

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
