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

import config  # noqa: E402
import fast_router  # noqa: E402
import macros  # noqa: E402
import main  # noqa: E402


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
             patch("tools.open_app", side_effect=fake_open_app):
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


if __name__ == "__main__":
    unittest.main()
