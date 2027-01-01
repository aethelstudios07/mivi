"""Offline unit and offscreen render tests for the editorial dark-glass pill redesign."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QEvent, QPoint, QPointF, QSettings, Qt, QVariantAnimation
from PyQt6.QtGui import QKeyEvent, QMouseEvent
from PyQt6.QtWidgets import QApplication, QComboBox, QLineEdit, QPushButton

import mivi.ui.ui_pill as ui_pill


def _make_mouse_event(kind: QEvent.Type, local: QPointF, global_pt: QPointF) -> QMouseEvent:
    return QMouseEvent(
        kind,
        local,
        global_pt,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )


class PillRedesignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.settings = QSettings(
            str(Path(self._tmpdir.name) / "pill.ini"), QSettings.Format.IniFormat
        )
        self.pill = ui_pill.MiviPill(settings=self.settings)
        self.pill.show()
        self.app.processEvents()

    def tearDown(self) -> None:
        self.pill.hide_tray()
        self.pill.close()
        self.pill.deleteLater()
        self.app.processEvents()
        self._tmpdir.cleanup()

    def _finish_anim(self) -> None:
        self.pill._anim.stop()
        self.pill._on_anim_step(1.0)
        self.pill._on_anim_finished()
        self.app.processEvents()

    def test_single_click_waits_for_timer_then_toggles_drawer(self) -> None:
        center = self.pill.geometry().center()
        self.pill._pointer_press(center)
        self.pill._pointer_release(center)
        self.assertFalse(self.pill._drawer_open)
        self.assertEqual(self.pill._state, "idle")
        self.assertTrue(self.pill._single_click_timer.isActive())
        self.assertEqual(self.pill._single_click_timer.interval(), ui_pill.SINGLE_CLICK_DELAY_MS)

        self.pill._single_click_timer.stop()
        self.pill._on_single_click_timeout()
        self._finish_anim()
        self.assertTrue(self.pill._drawer_open)
        self.assertTrue(self.pill._drawer.isVisible())

    def test_double_click_event_opens_command_bar_without_drawer(self) -> None:
        center = self.pill.geometry().center()
        local = QPointF(self.pill.width() / 2.0, self.pill.height() / 2.0)
        self.pill._pointer_press(center)
        self.pill._pointer_release(center)
        self.assertTrue(self.pill._single_click_timer.isActive())

        dbl = _make_mouse_event(QEvent.Type.MouseButtonDblClick, local, QPointF(center))
        self.pill.mouseDoubleClickEvent(dbl)
        self.assertFalse(self.pill._single_click_timer.isActive())
        self.assertFalse(self.pill._drawer_open)
        self.assertEqual(self.pill._state, "command_bar")

    def test_two_fast_taps_open_command_bar_without_drawer(self) -> None:
        center = self.pill.geometry().center()
        self.pill._pointer_press(center)
        self.pill._pointer_release(center)
        self.assertTrue(self.pill._single_click_timer.isActive())

        self.pill._pointer_press(center)
        self.pill._pointer_release(center)
        self.assertFalse(self.pill._single_click_timer.isActive())
        self.assertFalse(self.pill._drawer_open)
        self.assertEqual(self.pill._state, "command_bar")

    def test_command_bar_geometry_eyes_right_and_no_send_button(self) -> None:
        idle_left = (self.pill.width() - ui_pill.IDLE_WIDTH) / 2.0
        idle_cx, _ = self.pill._eye_center_local(idle_left, ui_pill.IDLE_WIDTH, ui_pill.SHADOW_MARGIN)
        self.assertAlmostEqual(idle_cx, idle_left + ui_pill.IDLE_WIDTH / 2.0, places=2)

        self.pill._open_command_bar()
        self.assertEqual(self.pill._anim.state(), QVariantAnimation.State.Running)
        self.assertFalse(bool(self.pill.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus))
        self._finish_anim()

        self.assertEqual(round(self.pill._header_size[0]), ui_pill.COMMAND_BAR_WIDTH)
        self.assertEqual(round(self.pill._header_size[1]), ui_pill.COMMAND_BAR_HEIGHT)
        bar_left = (self.pill.width() - ui_pill.COMMAND_BAR_WIDTH) / 2.0
        bar_cx, _ = self.pill._eye_center_local(
            bar_left, ui_pill.COMMAND_BAR_WIDTH, ui_pill.SHADOW_MARGIN
        )
        self.assertGreater(bar_cx, bar_left + ui_pill.COMMAND_BAR_WIDTH * 0.80)

        self.assertTrue(self.pill._cmd_input.isVisible())
        self.assertEqual(self.pill._cmd_input.placeholderText(), "Ask Mivi...")
        # No Send button anywhere on the pill or drawer.
        button_labels = {
            btn.text().strip().lower() for btn in self.pill.findChildren(QPushButton)
        }
        self.assertNotIn("send", button_labels)

    def test_command_bar_enter_submits_and_collapses_and_esc_cancels(self) -> None:
        submitted: list[str] = []
        self.pill.text_command_submitted.connect(submitted.append)

        self.pill._open_command_bar()
        self._finish_anim()
        self.pill._cmd_input.setText("open downloads")
        self.pill._cmd_input.returnPressed.emit()
        self._finish_anim()

        self.assertEqual(submitted, ["open downloads"])
        self.assertEqual(self.pill._state, "idle")
        self.assertTrue(self.pill._cmd_input.isHidden())
        self.assertTrue(bool(self.pill.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus))

        # Escape cancels without submitting.
        self.pill._open_command_bar()
        self._finish_anim()
        self.pill._cmd_input.setText("never send this")
        esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        handled = self.pill.eventFilter(self.pill._cmd_input, esc)
        self._finish_anim()
        self.assertTrue(handled)
        self.assertEqual(submitted, ["open downloads"])
        self.assertEqual(self.pill._state, "idle")

    def test_drawer_switches_dropdowns_and_two_row_grid(self) -> None:
        self.pill._set_drawer_open(True)
        self._finish_anim()

        # Verify custom animated monochrome switches (Wake, Mute, Live).
        toggles = self.pill._drawer.findChildren(ui_pill.MinimalToggleSwitch)
        self.assertEqual([t.text() for t in toggles], ["Wake", "Mute", "Live"])
        for toggle in toggles:
            self.assertFalse(toggle.isChecked())
            self.assertEqual(toggle._anim.duration(), 130)
            toggle.click()
            self.assertTrue(toggle.isChecked())
            toggle.click()
            self.assertFalse(toggle.isChecked())

        # Verify recessed Voice and Provider dropdowns.
        combos = self.pill._drawer.findChildren(QComboBox)
        self.assertEqual(len(combos), 2)
        self.assertIs(combos[0], self.pill._drawer_voice)
        self.assertIs(combos[1], self.pill._drawer_provider)
        self.assertEqual(combos[0].height(), 36)
        self.assertEqual(combos[1].height(), 36)

        # Verify primary Listen pill, 3 balanced quick-action pills, and footer links.
        self.assertEqual(self.pill._listen_btn.text(), "Listen")
        self.assertEqual(self.pill._listen_btn.height(), 38)
        self.assertEqual(self.pill._record_btn.text(), "Record")
        self.assertEqual(self.pill._screenshot_btn.text(), "Screenshot")
        self.assertEqual(self.pill._notes_btn.text(), "Notes")
        for btn in (self.pill._record_btn, self.pill._screenshot_btn, self.pill._notes_btn):
            self.assertEqual(btn.height(), 38)

        link_texts = [b.text() for b in self.pill._drawer.findChildren(ui_pill._LinkButton)]
        self.assertEqual(link_texts, ["Calibrate", "Logs", "Reload", "Reset", "Quit"])

        # Verify inline PendingAction confirmation banner hidden when idle, revealed when armed.
        self.assertTrue(self.pill._drawer_confirm_banner.isHidden())
        self.pill._show_pending_confirm("Delete temp.txt?", 15000)
        self._finish_anim()
        self.assertTrue(self.pill._drawer_confirm_banner.isVisible())
        self.assertIn("Delete temp.txt?", self.pill._drawer_confirm_label.text())
        self.pill._clear_pending_confirm()
        self._finish_anim()
        self.assertTrue(self.pill._drawer_confirm_banner.isHidden())

        # Confirm exact popover width, 8px visual gap below pill, and 150ms anim.
        self.assertEqual(ui_pill.DRAWER_WIDTH, 392)
        self.assertEqual(ui_pill.DRAWER_ANIM_MS, 150)
        expected_card_top = round(
            ui_pill.SHADOW_MARGIN + self.pill._header_size[1] + ui_pill.DRAWER_GAP
        )
        visual_card_top = self.pill._drawer.y() + ui_pill.DRAWER_SHADOW_MARGIN - 2
        self.assertEqual(visual_card_top, expected_card_top)
        # Ensure inline drawer style uses dark obsidian banner & dropdown tokens.
        style = self.pill._drawer.styleSheet()
        self.assertIn("#161512", style)
        self.assertIn("#14161B", style)
        self.assertIn("rgba(245, 197, 66, 0.35)", style)

    def test_outside_click_dismisses_command_bar_and_drawer(self) -> None:
        self.pill._open_command_bar()
        self._finish_anim()
        self.assertEqual(self.pill._state, "command_bar")

        far = QPoint(self.pill.geometry().right() + 50, self.pill.geometry().bottom() + 50)
        with patch("mivi.ui.ui_pill.os.name", "nt"), patch("mivi.ui.ui_pill.QCursor.pos", return_value=far), patch(
            "mivi.ui.ui_pill.ctypes.windll.user32.GetAsyncKeyState",
            side_effect=lambda vk: 0x8000 if vk == 0x01 else 0,
        ):
            self.pill._outside_buttons = 0
            self.pill._check_dismissal()
        self.assertEqual(self.pill._state, "idle")

        self.pill._set_drawer_open(True)
        self._finish_anim()
        with patch("mivi.ui.ui_pill.os.name", "nt"), patch("mivi.ui.ui_pill.QCursor.pos", return_value=far), patch(
            "mivi.ui.ui_pill.ctypes.windll.user32.GetAsyncKeyState",
            side_effect=lambda vk: 0x8000 if vk == 0x01 else 0,
        ):
            self.pill._outside_buttons = 0
            self.pill._check_dismissal()
        self.assertFalse(self.pill._drawer_open)

    def test_offscreen_render_all_states(self) -> None:
        scratch_dir = os.environ.get("MIVI_RENDER_DIR")
        states = ("idle", "command_bar", "drawer", "drawer_active", "drawer_confirm", "confirm")
        for state in states:
            if state == "idle":
                self.pill._clear_pending_confirm()
                self.pill.set_recording_indicator(False, "screen")
                self.pill.set_live_mode_enabled(False)
                self.pill._apply_state("idle", "", "")
            elif state == "command_bar":
                self.pill._open_command_bar()
            elif state == "drawer":
                self.pill._clear_pending_confirm()
                self.pill.set_recording_indicator(False, "screen")
                self.pill.set_live_mode_enabled(False)
                self.pill._apply_state("idle", "", "")
                self.pill._set_drawer_open(True)
            elif state == "drawer_active":
                self.pill._clear_pending_confirm()
                self.pill.set_wake_word_enabled(True)
                self.pill.set_live_mode_enabled(True)
                self.pill._apply_state("listening", "", "")
                self.pill.set_recording_indicator(True, "screen")
                self.pill._record_btn.setText("00:14")
                self.pill._set_drawer_open(True)
            elif state == "drawer_confirm":
                self.pill.set_recording_indicator(False, "screen")
                self.pill.set_live_mode_enabled(False)
                self.pill._apply_state("idle", "", "")
                self.pill._set_drawer_open(True)
                self.pill._show_pending_confirm("Delete temp.txt?", 15000)
            elif state == "confirm":
                self.pill._set_drawer_open(False)
                self.pill._show_pending_confirm("Delete temp.txt?", 15000)
            self._finish_anim()
            pixmap = self.pill.grab()
            self.assertFalse(pixmap.isNull())
            self.assertGreater(pixmap.width(), 100)
            self.assertGreater(pixmap.height(), 40)
            img = pixmap.toImage()
            # Ensure pill dark surface and white eye/text pixels actually painted.
            non_transparent = 0
            for x in range(0, img.width(), 8):
                for y in range(0, img.height(), 8):
                    if img.pixelColor(x, y).alpha() > 200:
                        non_transparent += 1
            self.assertGreater(non_transparent, 20, f"State {state} rendered nearly empty")
            if scratch_dir:
                Path(scratch_dir).mkdir(parents=True, exist_ok=True)
                pixmap.save(str(Path(scratch_dir) / f"pill_{state}.png"))


if __name__ == "__main__":
    unittest.main()
