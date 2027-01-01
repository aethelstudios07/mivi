"""Offline checks for the pill's pointer, motion and position handling."""
import os
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QPoint, QPointF
from PyQt6.QtGui import QColor, QImage, QPainter
from PyQt6.QtWidgets import QApplication

from ui_pill import BOOP_SECONDS, IDLE_HEIGHT, SHADOW_MARGIN, MiviPill


class MemorySettings:
    def __init__(self):
        self.values = {}

    def value(self, key, default=None):
        return self.values.get(key, default)

    def setValue(self, key, value):
        self.values[key] = value

    def sync(self):
        pass


class PillMotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.settings = MemorySettings()
        self.pill = MiviPill(settings=self.settings)

    def tearDown(self):
        self.pill.hide_tray()
        self.pill.close()

    def test_click_boop_and_spring_settle(self):
        point = self.pill.mapToGlobal(QPoint(self.pill.width() // 2 + 20, SHADOW_MARGIN + IDLE_HEIGHT // 2))
        self.pill._pointer_press(point)
        self.pill._pointer_release(point)
        self.assertLess(time.monotonic() - self.pill._boop_started, BOOP_SECONDS)
        self.assertTrue(any(self.pill._velocity))
        for _ in range(200):
            self.pill._step_spring(0.016)
        self.assertTrue(all(abs(x) < 0.01 for x in self.pill._spring))
        self.assertEqual(self.pill._state, "idle")

    def test_long_press_does_not_boop(self):
        point = self.pill.pos() + QPoint(20, 20)
        self.pill._pointer_press(point)
        self.pill._press_time -= 1
        self.pill._pointer_release(point)
        self.assertFalse(any(self.pill._velocity))

    def test_drag_clamps_and_restores(self):
        point = self.pill.pos() + QPoint(30, 20)
        self.pill._pointer_press(point)
        self.pill._pointer_release(point + QPoint(5000, 5000))
        screen = self.pill._current_screen().availableGeometry()
        self.assertTrue(screen.contains(self.pill.geometry()))
        self.assertFalse(any(self.pill._velocity))
        restored = MiviPill(settings=self.settings)
        try:
            self.assertEqual(restored.pos(), self.pill.pos())
            reset = next(a for a in restored._menu.actions() if a.text() == "Reset Position")
            reset.trigger()
            self.assertEqual(self.settings.value("position/center_x"), restored._center_x)
        finally:
            restored.hide_tray()
            restored.close()

    def test_gaze_eases_and_stays_in_bounds(self):
        center = self.pill.mapToGlobal(QPoint(self.pill.width() // 2, SHADOW_MARGIN + IDLE_HEIGHT // 2))
        with patch("ui_pill.QCursor") as cursor:
            cursor.pos.return_value = center + QPoint(2000, -2000)
            self.pill._update_gaze(time.monotonic(), 0.016)
        self.assertGreater(self.pill._gaze.x(), 0)
        self.assertLess(self.pill._gaze.y(), 0)
        self.assertLessEqual(self.pill._gaze.x() ** 2 + self.pill._gaze.y() ** 2, 1)

    def test_solid_eyes_move_as_a_unit(self):
        image = QImage(120, 60, QImage.Format.Format_ARGB32)
        image.fill(QColor("#0a0a0a"))
        self.pill._gaze = QPointF(1, -1)
        painter = QPainter(image)
        self.pill._draw_eyes(painter, 60, 30)
        painter.end()
        for x in (60 - 15 + 6, 60 + 15 + 6):
            self.assertEqual(image.pixelColor(x, 30 - 4).name(), "#f5f5f7")

    def test_state_motion_and_timer_lifecycle(self):
        self.pill.show()
        self.app.processEvents()
        self.assertTrue(self.pill._fx_timer.isActive())
        for state in ("listening", "thinking", "speaking", "error", "idle"):
            self.pill._apply_state(state, "", state)
            self.pill._update_eye_motion(time.monotonic(), 0.016)
            self.pill.grab()
        self.pill.hide()
        self.assertFalse(self.pill._fx_timer.isActive())


if __name__ == "__main__":
    unittest.main()

