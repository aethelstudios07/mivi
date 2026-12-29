"""Offline tests for Mivi's Emotion & Micro-Reaction Engine."""
from __future__ import annotations

import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import QApplication

import battery_watcher
import config
import llm_router
import main
from ui_pill import IDLE_HEIGHT, SHADOW_MARGIN, VALID_EMOTIONS, MiviPill


class MemorySettings:
    def __init__(self):
        self.values = {}

    def value(self, key, default=None):
        return self.values.get(key, default)

    def setValue(self, key, value):
        self.values[key] = value

    def sync(self):
        pass


class EmotionRendererTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.pill = MiviPill(settings=MemorySettings())

    def tearDown(self):
        self.pill.hide_tray()
        self.pill.close()

    def _render_bytes(self, emotion: str, age: float = 0.1) -> bytes:
        self.pill._emotion = emotion
        self.pill._emotion_draw = emotion
        self.pill._emotion_blend = 1.0 if emotion else 0.0
        self.pill._emotion_started = time.monotonic() - age
        self.pill._emotion_until = time.monotonic() + 2.0
        image = QImage(160, 70, QImage.Format.Format_ARGB32)
        image.fill(QColor("#0a0a0a"))
        painter = QPainter(image)
        self.pill._draw_eyes(painter, 80, 35)
        painter.end()
        return bytes(image.constBits().asstring(image.sizeInBytes()))

    def test_all_ten_emotions_render_distinctly_and_return_to_base(self):
        expected = {
            "squinch", "happy", "excited", "rewarding", "angry",
            "scared", "stressed", "flicker", "confused", "sleepy",
        }
        self.assertEqual(VALID_EMOTIONS, expected)
        neutral = self._render_bytes("")
        for emo in sorted(expected):
            with self.subTest(emotion=emo):
                age = 0.02 if emo == "flicker" else 0.1
                rendered = self._render_bytes(emo, age=age)
                self.assertNotEqual(rendered, neutral)
                self.pill.set_emotion(emo, 100)
                self.pill.grab()

        # Returns smoothly to base state after expiry.
        self.pill.set_emotion("happy", 50)
        self.pill._emotion_blend = 1.0
        self.pill._emotion_until = time.monotonic() - 0.01
        for _ in range(30):
            self.pill._last_tick = time.monotonic() - 0.04
            self.pill._on_fx_tick()
        self.assertEqual(self.pill._emotion, "")
        self.assertEqual(self.pill._emotion_draw, "")
        self.assertEqual(self.pill._emotion_blend, 0.0)

    def test_tap_squinch_and_poke_annoyance_angry(self):
        point = self.pill.mapToGlobal(QPoint(self.pill.width() // 2, SHADOW_MARGIN + IDLE_HEIGHT // 2))
        self.pill._pointer_press(point)
        self.pill._pointer_release(point)
        self.assertEqual(self.pill._emotion, "squinch")
        self.assertAlmostEqual(self.pill._emotion_until - self.pill._emotion_started, 0.35, delta=0.05)

        for _ in range(3):
            self.pill._pointer_press(point)
            self.pill._pointer_release(point)
        self.assertEqual(self.pill._emotion, "angry")
        self.assertAlmostEqual(self.pill._emotion_until - self.pill._emotion_started, 2.0, delta=0.05)

    def test_shake_drag_triggers_scared_until_release(self):
        base = self.pill.pos() + QPoint(40, 20)
        self.pill._pointer_press(base)
        now = time.monotonic()
        clock = [now]

        def tick():
            clock[0] += 0.02
            return clock[0]

        with patch("ui_pill.time.monotonic", side_effect=tick):
            self.pill._pointer_move(base + QPoint(30, 0))
            self.pill._pointer_move(base - QPoint(30, 0))
            self.pill._pointer_move(base + QPoint(30, 0))
            self.assertEqual(self.pill._emotion, "scared")
            self.assertTrue(self.pill._shaking)
            self.pill._pointer_release(base + QPoint(30, 0))
        self.assertFalse(self.pill._shaking)
        self.assertLess(self.pill._emotion_until, clock[0] + 1.0)


class EmotionTriggerTests(unittest.TestCase):
    def test_llm_mood_normalization_and_failover_callback(self):
        res = llm_router._normalize_result({"reply": "Hi!", "mood": "HAPPY", "actions": []})
        self.assertEqual(res["mood"], "happy")
        res_bad = llm_router._normalize_result({"reply": "Hi!", "mood": "banana", "actions": []})
        self.assertNotIn("mood", res_bad)

        events = []
        llm_router.set_failover_callback(lambda a, b: events.append((a, b)))
        try:
            def fail(_u, _s):
                raise RuntimeError("429")
            def ok(_u, _s):
                return {"reply": "Done", "mood": "rewarding", "actions": []}
            with patch.object(llm_router, "PROVIDERS", (("Groq", "", fail), ("OpenRouter", "", ok))):
                out = llm_router.route_command("hello")
            self.assertEqual(out["mood"], "rewarding")
            self.assertEqual(events, [("Groq", "OpenRouter")])
        finally:
            llm_router.set_failover_callback(None)

    def test_battery_and_memory_emotion_triggers(self):
        emitted = []
        notify = Mock()
        watcher = battery_watcher.BatteryWatcher(
            notify,
            on_emotion=lambda emotion, ms: emitted.append((emotion, ms)),
        )
        with patch.object(
            battery_watcher.psutil,
            "sensors_battery",
            return_value=SimpleNamespace(percent=12, power_plugged=False),
        ), patch.object(
            battery_watcher.psutil,
            "virtual_memory",
            return_value=SimpleNamespace(percent=91),
        ):
            watcher.check()
        notify.assert_called_once_with(12)
        self.assertIn(("flicker", 900), emitted)
        self.assertIn(("stressed", 2000), emitted)

    def test_main_triggers_confused_scared_rewarding_sleepy_and_mood(self):
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer") as tts, \
             patch.object(main, "MiviPill") as pill_cls, patch.object(main, "WakeWordListener"), \
             patch.object(main, "BargeInListener"):
            tts.return_value.muted = True
            ctrl = main.MiviController(Mock())
        try:
            # Empty speech -> confused
            with patch.object(main, "transcribe_audio", return_value=""):
                ctrl._process_audio(b"wav", 0, ctrl._active_cancel)
            pill_cls.return_value.emotion_requested.emit.assert_any_call("confused", 1800)

            # LLM mood tag -> forwarded
            with patch.object(main, "transcribe_audio", return_value="tell me a joke"), \
                 patch.object(main, "route_command", return_value={"reply": "Ha!", "mood": "excited", "actions": []}):
                ctrl._process_audio(b"wav", 0, ctrl._active_cancel)
            pill_cls.return_value.emotion_requested.emit.assert_any_call("excited", 1800)

            # Missing file -> confused
            with patch.object(main, "transcribe_audio", return_value="open missing.pdf"), \
                 patch.object(main, "route_command", return_value={"reply": "Ok", "actions": [{"tool": "open_file", "args": {"path": "x"}}]}), \
                 patch.object(main, "execute_action", return_value=(False, "File not found: missing.pdf")):
                ctrl._process_audio(b"wav", 0, ctrl._active_cancel)
            pill_cls.return_value.emotion_requested.emit.assert_any_call("confused", 1800)

            # Log workout milestone -> rewarding
            with patch.dict(config.PLUGINS, {"personal": True}, clear=False):
                with patch.object(main, "transcribe_audio", return_value="log workout 5k run"), \
                     patch.object(main, "execute_action", return_value=(True, "Workout logged.")):
                    ctrl._process_audio(b"wav", 0, ctrl._active_cancel)
                pill_cls.return_value.emotion_requested.emit.assert_any_call("rewarding", 2200)

                # Night mode -> sleepy
                with patch.object(main, "transcribe_audio", return_value="night mode"), \
                     patch.object(main, "execute_action", return_value=(True, "Night mode requested.")):
                    ctrl._process_audio(b"wav", 0, ctrl._active_cancel)
                pill_cls.return_value.emotion_requested.emit.assert_any_call("sleepy", 2600)

            # Guardrail confirmation -> scared
            def auto_approve(req):
                req.approved = False
                req.done.set()
            pill_cls.return_value.confirmation_requested.emit.side_effect = auto_approve
            self.assertFalse(ctrl._confirm_action("Delete file?"))
            pill_cls.return_value.emotion_requested.emit.assert_any_call("scared", 2000)

            # Active session timeout -> sleepy
            ctrl._active_mode = True
            ctrl._active_deadline = time.monotonic() - 1
            ctrl._finish_session(ctrl._session_id)
            pill_cls.return_value.emotion_requested.emit.assert_any_call("sleepy", 2400)
        finally:
            llm_router.set_failover_callback(None)


if __name__ == "__main__":
    unittest.main()
