"""Pass 2 runtime reliability offline tests (types, VAD/settle, STT, TTS, Chrome bridge, Win32)."""

from __future__ import annotations

import ast
import sys
import typing
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mivi.audio.audio_io as audio_io


class Task1TypingAndImportsTests(unittest.TestCase):
    def test_audio_io_edge_tts_loop_type_hints_resolve(self) -> None:
        # Evaluating get_type_hints() fails with NameError if Any is missing from module globals.
        hints = typing.get_type_hints(audio_io._EdgeTTSLoop.run_coro)
        self.assertIn("coro", hints)
        self.assertIn("return", hints)
        self.assertIs(hints["coro"], typing.Any)
        self.assertIs(hints["return"], typing.Any)

    def test_no_missing_typing_names_across_mivi(self) -> None:
        typing_names = {
            "Any", "Callable", "Optional", "Union", "Literal", "Sequence",
            "Mapping", "Iterable", "Iterator", "TypedDict", "Protocol",
        }
        files = [ROOT / "main.py", ROOT / "doctor.py"] + sorted((ROOT / "mivi").rglob("*.py"))
        missing_all: list[str] = []
        for path in files:
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src, str(path))
            defined: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        defined.add((a.asname or a.name).split(".")[0])
                elif isinstance(node, ast.ImportFrom):
                    for a in node.names:
                        defined.add(a.asname or a.name)
                elif isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    defined.add(node.name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and node.id in typing_names and node.id not in defined:
                    missing_all.append(f"{path.name}:{node.lineno}:{node.id}")
        self.assertEqual(missing_all, [])


class Task2PostTtsSettleAndAdaptiveVadTests(unittest.TestCase):
    def test_session_continue_uses_flush_preroll_and_post_tts_settle_ms(self) -> None:
        import threading
        from unittest.mock import patch
        import mivi.app as app_mod
        import mivi.core.config as config

        ctrl = object.__new__(app_mod.MiviController)
        ctrl._lock = threading.Lock()
        ctrl._shutting_down = False
        ctrl._live_active = False
        ctrl._active_mode = False
        ctrl._active_deadline = 0.0
        ctrl._busy = False
        ctrl._audio_manager = None
        ctrl._wake = type("W", (), {"take_preroll": lambda self: None, "pause": lambda self: None})()
        ctrl._active_cancel = threading.Event()
        ctrl._sleep_after_this_turn = False
        ctrl._session_id = 0
        ctrl._recording_ready = threading.Event()
        ctrl._last_wake_start_at = 0.0
        ctrl._wake_cooldown_seconds = 1.5

        captured_kwargs: dict = {}
        started = threading.Event()

        def fake_begin(*_args, **kwargs):
            captured_kwargs.update(kwargs)
            started.set()

        old_settle = getattr(config, "POST_TTS_SETTLE_MS", 300)
        try:
            config.POST_TTS_SETTLE_MS = 300
            with patch.object(ctrl, "_begin_listening", side_effect=fake_begin):
                ok = ctrl._start_active_listen(reset_timer=False)
            self.assertTrue(ok)
            self.assertTrue(started.wait(timeout=1.0))
        finally:
            config.POST_TTS_SETTLE_MS = old_settle

        self.assertTrue(captured_kwargs.get("flush_preroll"))
        self.assertEqual(captured_kwargs.get("settle_ms"), 300)
        self.assertEqual(captured_kwargs.get("source"), "session_continue")

    def test_adaptive_ambient_ema_no_rigid_0006_cap_and_low_speech_enters_vad(self) -> None:
        import mivi.core.config as config

        old_amb = audio_io.get_ambient_rms()
        old_min = config.MIN_VOICE_RMS
        old_mult = config.AMBIENT_MULTIPLIER
        try:
            config.MIN_VOICE_RMS = 0.0012
            config.AMBIENT_MULTIPLIER = 1.4
            audio_io.set_ambient_rms(0.0010)
            # Low speech rms=0.005 clearly exceeds floor=max(0.0012, 0.0014)=0.0014
            self.assertLessEqual(audio_io.get_proximity_floor(), 0.005)
            self.assertAlmostEqual(audio_io.get_proximity_floor(), 0.0014, places=4)

            # Higher ambient (e.g. loud AC / fan at 0.010) is NOT capped at rigid 0.0060.
            audio_io.set_ambient_rms(0.010)
            self.assertGreater(audio_io.get_proximity_floor(), 0.0060)
            self.assertAlmostEqual(audio_io.get_proximity_floor(), 0.014, places=4)

            # Verified quiet non-speech EMA (alpha=0.02) adapts ambient downward cleanly.
            before = audio_io.get_ambient_rms()
            audio_io.update_idle_ambient_ema(0.002, vad_prob=0.05)
            after = audio_io.get_ambient_rms()
            self.assertLess(after, before)
            self.assertAlmostEqual(after, before * 0.98 + 0.002 * 0.02, places=6)

            # Speech frame (vad_prob >= 0.25) MUST NOT pull ambient upward.
            audio_io.update_idle_ambient_ema(0.05, vad_prob=0.80)
            self.assertAlmostEqual(audio_io.get_ambient_rms(), after, places=6)
        finally:
            config.MIN_VOICE_RMS = old_min
            config.AMBIENT_MULTIPLIER = old_mult
            audio_io.set_ambient_rms(old_amb)


if __name__ == "__main__":
    unittest.main()
