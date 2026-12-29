"""Floating, draggable Mivi pill with animated eyes and subtitles."""

from __future__ import annotations

import math
import os
import random
import time
import ctypes
from collections import deque
from typing import Callable

from PyQt6.QtCore import (QEasingCurve, QEvent, QPoint, QPointF, QRectF, QSettings, Qt,
                          QTimer, QVariantAnimation, pyqtSignal, pyqtSlot)
from PyQt6.QtGui import (QAction, QColor, QCursor, QFont, QFontMetrics, QIcon, QPainter,
                         QPainterPath, QPen, QPixmap)
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel,
                             QLineEdit, QMenu, QMessageBox, QPlainTextEdit, QPushButton,
                             QSystemTrayIcon, QVBoxLayout, QWidget)

from config import KILL_HOTKEY, NOTES_DIR
from logger_setup import LOG_FILE, LOGS_DIR

IDLE_WIDTH = 136
IDLE_HEIGHT = 48
SHADOW_MARGIN = 7
SUBTITLE_WIDTH = 352
DRAWER_WIDTH = 430
DRAWER_HEIGHT = 282
DRAWER_GAP = 8
ACTIVE_FPS_MS = 16
IDLE_FPS_MS = 100
IDLE_STILL_SECONDS = 1.5
CLICK_DISTANCE = 5
CLICK_SECONDS = 0.25
BOOP_SECONDS = 0.18
POKE_WINDOW_SECONDS = 2.5
POKE_ANGRY_COUNT = 4
SHAKE_VELOCITY_THRESHOLD = 650.0
SHAKE_WINDOW_SECONDS = 0.8
VALID_EMOTIONS = frozenset({
    "squinch", "happy", "excited", "rewarding", "angry",
    "scared", "stressed", "flicker", "confused", "sleepy",
})


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(value, high))


def _lerp(current: float, target: float, amount: float) -> float:
    return current + (target - current) * amount


class _ControlCard(QFrame):
    def mousePressEvent(self, event):  # noqa: N802
        event.accept()

    def mouseReleaseEvent(self, event):  # noqa: N802
        event.accept()


def _create_tray_icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor("#555565"), 2))
    painter.setBrush(QColor("#0a0a0a"))
    painter.drawRoundedRect(QRectF(3, 12, 58, 40), 20, 20)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#ffffff"))
    for x in (24, 40):
        painter.drawRoundedRect(QRectF(x - 4, 23, 8, 18), 4, 4)
    painter.end()
    return QIcon(pixmap)


class MiviPill(QWidget):
    """Always-on-top overlay whose position survives size animations."""

    state_changed = pyqtSignal(str, str, str)
    collapse_requested = pyqtSignal(int)
    quit_requested = pyqtSignal()
    cancel_requested = pyqtSignal()
    wake_word_toggled = pyqtSignal(bool)
    wake_status_changed = pyqtSignal(bool)
    listen_requested = pyqtSignal()
    journal_listen_requested = pyqtSignal()
    flash_requested = pyqtSignal()
    voice_engine_changed = pyqtSignal(bool)
    mute_toggled = pyqtSignal(bool)
    provider_changed = pyqtSignal(str)
    screenshot_requested = pyqtSignal()
    confirmation_requested = pyqtSignal(object)
    emotion_requested = pyqtSignal(str, int)
    live_mode_toggled = pyqtSignal(bool)
    live_status_changed = pyqtSignal(bool)
    calibrate_mic_requested = pyqtSignal()
    pending_confirm_requested = pyqtSignal(str, int)
    pending_confirm_cleared = pyqtSignal()
    confirm_clicked = pyqtSignal()
    cancel_clicked = pyqtSignal()
    text_command_submitted = pyqtSignal(str)
    reload_config_requested = pyqtSignal()

    def __init__(self, level_provider: Callable[[], float] | None = None,
                 settings: QSettings | None = None) -> None:
        super().__init__()
        self._flash_started = 0.0
        self.flash_requested.connect(self._flash_pill)
        self.confirmation_requested.connect(self._confirm_action)
        self.emotion_requested.connect(self.set_emotion)
        self._level_provider = level_provider
        self._result_view = QPlainTextEdit(self)
        self._result_view.setReadOnly(True)
        self._result_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._result_view.setStyleSheet(
            "QPlainTextEdit { background: #161618; color: #f5f5f7; border: 1px solid #2e2e36;"
            " border-radius: 8px; padding: 6px; font-size: 12px; }")
        self._result_view.hide()
        self._confirm_bar = QFrame(self)
        self._confirm_bar.setStyleSheet(
            "QFrame { background: transparent; }"
            "QPushButton { color: #f5f5f7; background: #252529; border: 1px solid #3a3a44;"
            " border-radius: 7px; padding: 3px 12px; font: 9pt 'Segoe UI'; }"
            "QPushButton#confirmYes { background: #143326; border-color: #2ecc71; color: #b8f5d0; }"
            "QPushButton#confirmYes:hover { background: #1c4734; }"
            "QPushButton#confirmNo:hover { background: #3b2226; border-color: #e04f4f; }"
        )
        confirm_layout = QHBoxLayout(self._confirm_bar)
        confirm_layout.setContentsMargins(0, 0, 0, 0)
        confirm_layout.setSpacing(8)
        confirm_layout.addStretch()
        yes_btn = QPushButton("Confirm", self._confirm_bar)
        yes_btn.setObjectName("confirmYes")
        yes_btn.clicked.connect(self._on_confirm_clicked)
        no_btn = QPushButton("Cancel", self._confirm_bar)
        no_btn.setObjectName("confirmNo")
        no_btn.clicked.connect(self._on_cancel_clicked)
        confirm_layout.addWidget(yes_btn)
        confirm_layout.addWidget(no_btn)
        confirm_layout.addStretch()
        self._confirm_bar.hide()
        self._confirm_expiry_timer = QTimer(self)
        self._confirm_expiry_timer.setSingleShot(True)
        self._confirm_expiry_timer.timeout.connect(self._clear_pending_confirm)
        self.pending_confirm_requested.connect(self._show_pending_confirm)
        self.pending_confirm_cleared.connect(self._clear_pending_confirm)
        self._state = "idle"
        self._user_text = ""
        self._status_text = ""
        self._size = (float(IDLE_WIDTH), float(IDLE_HEIGHT))
        self._header_size = self._size
        self._from_header = self._to_header = self._size
        self._drawer_open = False
        self._drawer_amount = self._from_drawer = self._to_drawer = 0.0
        self._from_size = self._size
        self._to_size = self._size
        self._center_x = 0.0
        self._top_y = 0
        self._settings = settings if settings is not None else QSettings("Mivi", "Mivi")
        self._screen_name = ""
        self._press_pos: QPoint | None = None
        self._press_origin: QPoint | None = None
        self._press_time = 0.0
        self._dragging = False
        self._touch_active = False
        self._click_times: deque[float] = deque()
        self._last_drag_pos: QPoint | None = None
        self._last_drag_time = 0.0
        self._last_drag_dir = 0
        self._shake_reversals: deque[float] = deque()
        self._shaking = False
        self._emotion = ""
        self._emotion_draw = ""
        self._emotion_started = 0.0
        self._emotion_until = 0.0
        self._emotion_blend = 0.0
        self._blink_started: float | None = None
        self._blink_kind = "normal"
        self._double_pending = False
        self._second_blink = False
        self._boop_started = -math.inf
        self._error_started = -math.inf
        self._level = 0.0
        self._epoch = time.monotonic()
        self._last_tick = self._epoch
        self._last_activity_ts = self._epoch
        self._last_breath_step = -1
        self._last_cursor: QPoint | None = None
        self._cursor_still_since = self._epoch
        self._idle_glance_until = 0.0
        self._idle_glance_next = self._epoch + random.uniform(4, 8)
        self._idle_glance = QPointF()
        self._gaze = QPointF()
        self._eye_width = 13.0
        self._eye_height = 23.0
        self._eye_y = 0.0
        # Translation, rotation and squash each have a position and velocity.
        self._spring = [0.0] * 4
        self._velocity = [0.0] * 4
        self._user_font = QFont("Segoe UI", 9)
        self._status_font = QFont("Segoe UI", 10, QFont.Weight.DemiBold)

        self.setWindowTitle("Mivi")
        self.setAccessibleName("Mivi voice assistant")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_AcceptTouchEvents, True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_pill_menu)

        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim_step)
        self._anim.finished.connect(self._sync_drawer)

        self._fx_timer = QTimer(self)
        self._fx_timer.setInterval(ACTIVE_FPS_MS)
        self._fx_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._fx_timer.timeout.connect(self._on_fx_tick)
        self._blink_timer = QTimer(self)
        self._blink_timer.setSingleShot(True)
        self._blink_timer.timeout.connect(self._start_blink)
        self._collapse_timer = QTimer(self)
        self._collapse_timer.setSingleShot(True)
        self._collapse_timer.timeout.connect(self._collapse_to_idle)
        self.state_changed.connect(self._apply_state)
        self.collapse_requested.connect(self._schedule_collapse)

        self._menu = self._build_menu()
        self._drawer = self._build_drawer()
        self._outside_timer = QTimer(self)
        self._outside_timer.setInterval(40)
        self._outside_timer.timeout.connect(self._check_drawer_dismissal)
        self._outside_buttons = 0
        self.wake_status_changed.connect(self.set_wake_word_enabled)
        self.live_status_changed.connect(self.set_live_mode_enabled)
        self._tray: QSystemTrayIcon | None = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self._tray = QSystemTrayIcon(_create_tray_icon(), self)
            self._tray.setToolTip("Mivi Voice Assistant (Hold F8 to speak)")
            self._tray.setContextMenu(self._menu)
            self._tray.show()
        self.reset_position(save=False)
        self._restore_position()
        self._schedule_blink()

    @pyqtSlot()
    def _flash_pill(self):
        self._flash_started = time.monotonic()
        self._wake_fx(self._flash_started)
        self.update()

    @pyqtSlot(str, int)
    def _show_pending_confirm(self, message: str, expiry_ms: int = 15000) -> None:
        self._confirm_expiry_timer.stop()
        self._apply_state("confirm", "", message)
        self._confirm_bar.show()
        self._confirm_bar.raise_()
        self._confirm_expiry_timer.start(max(1000, int(expiry_ms)))

    @pyqtSlot()
    def _clear_pending_confirm(self) -> None:
        self._confirm_expiry_timer.stop()
        self._confirm_bar.hide()
        if self._state == "confirm":
            self._apply_state("idle", "", "")

    def _on_confirm_clicked(self) -> None:
        self._confirm_expiry_timer.stop()
        self._confirm_bar.hide()
        self.confirm_clicked.emit()

    def _on_cancel_clicked(self) -> None:
        self._confirm_expiry_timer.stop()
        self._confirm_bar.hide()
        self.cancel_clicked.emit()

    @pyqtSlot(object)
    def _confirm_action(self, request) -> None:
        try:
            if request.done.is_set() or (request.cancel_event and request.cancel_event.is_set()):
                return
            answer = QMessageBox.question(
                self, "Confirm Mivi action", request.message,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            request.approved = answer == QMessageBox.StandardButton.Yes
        finally:
            request.done.set()

    def _build_drawer(self) -> QFrame:
        card = _ControlCard(self)
        card.setObjectName("controlCard")
        card.setStyleSheet("""
            QFrame#controlCard { background: #151517; border: 1px solid #2e2e36; border-radius: 14px; }
            QLabel, QCheckBox { color: #e8e8eb; font: 9pt "Segoe UI"; background: transparent; }
            QPushButton, QComboBox { color: #f5f5f7; background: #252529;
                border: 1px solid #38383e; border-radius: 6px; padding: 4px 7px; font: 9pt "Segoe UI"; }
            QPushButton:hover, QComboBox:hover { background: #333338; }
            QPushButton#liveToggle:checked { background: #143326; border-color: #2ecc71; color: #b8f5d0; }
            QLineEdit { color: #f5f5f7; background: #0f0f12; border: 1px solid #383842;
                border-radius: 7px; padding: 5px 8px; font: 9pt "Segoe UI"; }
            QLineEdit:focus { border-color: #6b6b80; }
            QPushButton#sendCmd { background: #2d2d36; border-color: #4a4a58; padding: 5px 11px; }
            QComboBox QAbstractItemView { color: #f5f5f7; background: #252529; }
        """)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)

        def row():
            box = QHBoxLayout()
            box.setSpacing(6)
            layout.addLayout(box)
            return box

        top = row()
        top.addWidget(QLabel("Mivi controls", card))
        top.addStretch()
        reload_btn = QPushButton("Reload Config", card)
        reload_btn.setToolTip("Reload config.yaml & macros.yaml")
        reload_btn.clicked.connect(lambda: self._drawer_action(self.reload_config_requested.emit))
        top.addWidget(reload_btn)
        listen = QPushButton("Listen", card)
        listen.clicked.connect(lambda: self._drawer_action(self.listen_requested.emit))
        top.addWidget(listen)

        cmd_row = row()
        self._cmd_input = QLineEdit(card)
        self._cmd_input.setPlaceholderText("Type a command...")
        self._cmd_input.setClearButtonEnabled(True)
        self._cmd_input.returnPressed.connect(self._submit_text_command)
        self._cmd_input.installEventFilter(self)
        cmd_row.addWidget(self._cmd_input, 1)
        send_btn = QPushButton("Send", card)
        send_btn.setObjectName("sendCmd")
        send_btn.clicked.connect(self._submit_text_command)
        cmd_row.addWidget(send_btn)
        toggles = row()
        self._drawer_wake = QCheckBox("Wake word", card)
        self._drawer_wake.toggled.connect(self.wake_word_toggled.emit)
        toggles.addWidget(self._drawer_wake)
        self._drawer_mute = QCheckBox("Mute TTS", card)
        self._drawer_mute.toggled.connect(self.mute_toggled.emit)
        toggles.addWidget(self._drawer_mute)
        toggles.addStretch()
        voice = row()
        voice.addWidget(QLabel("Voice", card))
        voice.addStretch()
        self._drawer_voice = QComboBox(card)
        self._drawer_voice.addItems(["Edge TTS", "ElevenLabs"])
        self._drawer_voice.currentIndexChanged.connect(lambda i: self.voice_engine_changed.emit(i == 1))
        voice.addWidget(self._drawer_voice)
        provider = row()
        provider.addWidget(QLabel("Provider", card))
        provider.addStretch()
        self._drawer_provider = QComboBox(card)
        self._drawer_provider.addItems(["Auto Failover", "Groq", "OpenRouter", "Gemini", "NVIDIA"])
        self._drawer_provider.currentTextChanged.connect(self.provider_changed.emit)
        provider.addWidget(self._drawer_provider)
        live_row = row()
        self._drawer_live = QPushButton("Live Mode: OFF", card)
        self._drawer_live.setObjectName("liveToggle")
        self._drawer_live.setCheckable(True)
        self._drawer_live.setChecked(False)
        self._drawer_live.toggled.connect(self._on_live_button_toggled)
        live_row.addWidget(self._drawer_live)
        calibrate = QPushButton("Calibrate Mic", card)
        calibrate.clicked.connect(lambda: self._drawer_action(self.calibrate_mic_requested.emit))
        live_row.addWidget(calibrate)
        actions = row()
        for label, callback in (
            ("Screenshot", lambda: self._drawer_action(self.screenshot_requested.emit)),
            ("Open Notes", self._open_notes_folder),
            ("View Logs", self._open_logs),
            ("Reset Position", lambda: self._drawer_action(self.reset_position)),
            ("Quit", lambda: self._drawer_action(self.quit_requested.emit)),
        ):
            button = QPushButton(label, card)
            button.clicked.connect(lambda checked=False, fn=callback: fn())
            actions.addWidget(button)
        card.hide()
        return card

    def _drawer_action(self, callback) -> None:
        self._set_drawer_open(False)
        callback()

    def _submit_text_command(self) -> None:
        text = self._cmd_input.text().strip()
        if not text:
            return
        self._cmd_input.clear()
        self._set_drawer_open(False)
        self.text_command_submitted.emit(text)

    def _set_focusable(self, focusable: bool) -> None:
        currently_non_focus = bool(self.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
        want_non_focus = not focusable
        if currently_non_focus == want_non_focus:
            return
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, want_non_focus)
        if was_visible:
            self.show()

    def _set_drawer_open(self, opened: bool) -> None:
        if self._drawer_open == opened:
            return
        self._drawer_open = opened
        self._wake_fx()
        if opened:
            self._set_focusable(True)
            self._outside_buttons = 0
            self._outside_timer.start()
        else:
            self._outside_timer.stop()
            self._cmd_input.clearFocus()
            self._set_focusable(False)
        self._resize_for_state()
        if opened:
            QTimer.singleShot(30, self._focus_cmd_input)

    def _focus_cmd_input(self) -> None:
        if self._drawer_open and self._drawer.isVisible():
            self.activateWindow()
            self._cmd_input.setFocus(Qt.FocusReason.OtherFocusReason)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is getattr(self, "_cmd_input", None) and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self._set_drawer_open(False)
                return True
        return super().eventFilter(obj, event)

    def _check_drawer_dismissal(self) -> None:
        if not self._drawer_open or QApplication.activePopupWidget() is not None:
            return
        if os.name != "nt":
            return
        # The pill does not take focus, so observe outside clicks and Escape globally.
        state = ctypes.windll.user32.GetAsyncKeyState
        buttons = (1 if state(0x01) & 0x8000 else 0) | (2 if state(0x02) & 0x8000 else 0)
        if state(0x1B) & 0x8000 or (buttons & ~self._outside_buttons and
                                   not self.geometry().contains(QCursor.pos())):
            self._set_drawer_open(False)
        self._outside_buttons = buttons

    def _sync_drawer(self) -> None:
        if not self._drawer_open and self._drawer_amount <= 0.01:
            self._drawer.hide()
            return
        if self._drawer_amount <= 0.01:
            return
        self._drawer.setGeometry((self.width() - DRAWER_WIDTH) // 2,
                                 round(SHADOW_MARGIN + self._header_size[1] + DRAWER_GAP),
                                 DRAWER_WIDTH, DRAWER_HEIGHT)
        self._drawer.show()
        self._drawer.raise_()

    def _build_menu(self) -> QMenu:
        menu = QMenu()
        menu.setStyleSheet("""
            QMenu { background: #161618; color: #f5f5f7; border: 1px solid #3a3a4a;
                    border-radius: 8px; padding: 4px; font: 9pt "Segoe UI"; }
            QMenu::item { padding: 6px 14px; border-radius: 5px; }
            QMenu::item:selected { background: #303038; }
        """)
        stop = QAction(f"Stop / Cancel ({KILL_HOTKEY.upper()})", menu)
        stop.triggered.connect(lambda checked=False: self.cancel_requested.emit())
        menu.addAction(stop)
        self._wake_action = QAction("Toggle Wake Word", menu)
        self._wake_action.setCheckable(True)
        self._wake_action.triggered.connect(self.wake_word_toggled.emit)
        menu.addAction(self._wake_action)
        reset = QAction("Reset Position", menu)
        reset.triggered.connect(lambda checked=False: self.reset_position())
        menu.addAction(reset)
        notes = QAction("Open Notes Folder", menu)
        notes.triggered.connect(self._open_notes_folder)
        menu.addAction(notes)
        reload_action = QAction("Reload Config & Macros", menu)
        reload_action.triggered.connect(lambda checked=False: self.reload_config_requested.emit())
        menu.addAction(reload_action)
        menu.addSeparator()
        quit_action = QAction("Quit Mivi", menu)
        quit_action.triggered.connect(lambda checked=False: self.quit_requested.emit())
        menu.addAction(quit_action)
        return menu

    def _show_pill_menu(self, pos: QPoint) -> None:
        self._menu.exec(self.mapToGlobal(pos))

    def set_wake_word_enabled(self, enabled: bool) -> None:
        self._wake_action.setChecked(enabled)
        self._drawer_wake.blockSignals(True)
        self._drawer_wake.setChecked(enabled)
        self._drawer_wake.blockSignals(False)

    def _on_live_button_toggled(self, enabled: bool) -> None:
        self._drawer_live.setText("Live Mode: ON" if enabled else "Live Mode: OFF")
        self.live_mode_toggled.emit(enabled)

    def set_live_mode_enabled(self, enabled: bool) -> None:
        self._drawer_live.blockSignals(True)
        self._drawer_live.setChecked(bool(enabled))
        self._drawer_live.setText("Live Mode: ON" if enabled else "Live Mode: OFF")
        self._drawer_live.blockSignals(False)

    def set_voice_engine(self, elevenlabs: bool) -> None:
        self._drawer_voice.blockSignals(True)
        self._drawer_voice.setCurrentIndex(1 if elevenlabs else 0)
        self._drawer_voice.blockSignals(False)

    def _open_notes_folder(self) -> None:
        try:
            NOTES_DIR.mkdir(parents=True, exist_ok=True)
            os.startfile(str(NOTES_DIR))
        except OSError:
            pass

    def _open_logs(self) -> None:
        try:
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            if not LOG_FILE.exists():
                LOG_FILE.touch()
            os.startfile(str(LOG_FILE))
        except OSError:
            pass

    def hide_tray(self) -> None:
        if self._tray is not None:
            self._tray.hide()

    def reset_position(self, save: bool = True) -> None:
        screen = QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            self._screen_name = screen.name()
            self._center_x = geo.x() + geo.width() / 2
            self._top_y = geo.y() + 40
        self._apply_geometry()
        if save:
            self._save_position()

    def _current_screen(self):
        return next((s for s in QApplication.screens() if s.name() == self._screen_name),
                    QApplication.primaryScreen())

    def _restore_position(self) -> None:
        try:
            name = str(self._settings.value("position/screen", ""))
            screen = next((s for s in QApplication.screens() if s.name() == name), None)
            if screen is None:
                return
            x = float(self._settings.value("position/center_x"))
            y = int(self._settings.value("position/top_y"))
            if not math.isfinite(x):
                return
            geo = screen.availableGeometry()
            x = _clamp(x, geo.x(), geo.x() + geo.width())
            y = int(_clamp(y, geo.y(), geo.y() + geo.height()))
            self._screen_name, self._center_x, self._top_y = name, x, y
            self._apply_geometry()
            # Keep the anchor on the visible screen after resolution changes.
            self._center_x = self.x() + self.width() / 2
            self._top_y = self.y() + SHADOW_MARGIN
        except (TypeError, ValueError, OverflowError):
            return

    def _save_position(self) -> None:
        self._settings.setValue("position/screen", self._screen_name)
        self._settings.setValue("position/center_x", self._center_x)
        self._settings.setValue("position/top_y", self._top_y)
        self._settings.sync()

    @staticmethod
    def _bounded_position(pos: QPoint, width: int, height: int, screen) -> QPoint:
        if screen is None:
            return pos
        geo = screen.availableGeometry()
        return QPoint(
            int(_clamp(pos.x(), geo.x(), max(geo.x(), geo.x() + geo.width() - width))),
            int(_clamp(pos.y(), geo.y(), max(geo.y(), geo.y() + geo.height() - height))),
        )

    def _apply_geometry(self) -> None:
        width = round(self._size[0]) + 2 * SHADOW_MARGIN
        height = round(self._size[1]) + 2 * SHADOW_MARGIN
        pos = QPoint(round(self._center_x - width / 2), self._top_y - SHADOW_MARGIN)
        pos = self._bounded_position(pos, width, height, self._current_screen())
        self.setGeometry(pos.x(), pos.y(), width, height)
        if self._state == "result":
            self._result_view.setGeometry(20, SHADOW_MARGIN + IDLE_HEIGHT + 5,
                                          max(1, width - 40), max(1, round(self._header_size[1]) - 62))
        if self._state == "confirm":
            self._confirm_bar.setGeometry(20, SHADOW_MARGIN + 78, max(1, width - 40), 28)

    def _pointer_press(self, pos: QPoint) -> None:
        self._wake_fx()
        self._press_pos = pos
        self._press_origin = self.pos()
        self._press_time = time.monotonic()
        self._dragging = False
        self._last_drag_pos = pos
        self._last_drag_time = self._press_time
        self._last_drag_dir = 0
        self._shake_reversals.clear()
        self._shaking = False

    def _pointer_move(self, pos: QPoint) -> None:
        self._wake_fx()
        if self._press_pos is None or self._press_origin is None:
            return
        delta = pos - self._press_pos
        if math.hypot(delta.x(), delta.y()) >= CLICK_DISTANCE:
            self._dragging = True
        if not self._dragging:
            return
        now = time.monotonic()
        if self._last_drag_pos is not None:
            dt = max(0.008, now - self._last_drag_time)
            vx = (pos.x() - self._last_drag_pos.x()) / dt
            if abs(vx) >= SHAKE_VELOCITY_THRESHOLD:
                direction = 1 if vx > 0 else -1
                if self._last_drag_dir and direction != self._last_drag_dir:
                    self._shake_reversals.append(now)
                    while self._shake_reversals and now - self._shake_reversals[0] > SHAKE_WINDOW_SECONDS:
                        self._shake_reversals.popleft()
                    if len(self._shake_reversals) >= 2 and not self._shaking:
                        self._shaking = True
                        self.set_emotion("scared", 0)
                self._last_drag_dir = direction
        self._last_drag_pos = pos
        self._last_drag_time = now
        screen = QApplication.screenAt(pos) or self._current_screen()
        if screen is not None:
            self._screen_name = screen.name()
        target = self._bounded_position(self._press_origin + delta, self.width(), self.height(), screen)
        self.move(target)
        self._center_x = target.x() + self.width() / 2
        self._top_y = target.y() + SHADOW_MARGIN

    def _pointer_release(self, pos: QPoint) -> None:
        if self._press_pos is None:
            return
        self._pointer_move(pos)
        if self._dragging:
            self._save_position()
            if self._shaking:
                self._shaking = False
                self._emotion_until = time.monotonic() + 0.25
        elif time.monotonic() - self._press_time < CLICK_SECONDS:
            now = time.monotonic()
            self._click_times.append(now)
            while self._click_times and now - self._click_times[0] > POKE_WINDOW_SECONDS:
                self._click_times.popleft()
            self._boop(pos)
            if len(self._click_times) >= POKE_ANGRY_COUNT:
                self._click_times.clear()
                self.set_emotion("angry", 2000)
            else:
                self.set_emotion("squinch", 350)
            self._set_drawer_open(not self._drawer_open)
        self._press_pos = self._press_origin = None
        self._dragging = False
        self._last_drag_pos = None
        self._last_drag_dir = 0
        self._shake_reversals.clear()

    @pyqtSlot(str, int)
    def set_emotion(self, emotion: str, duration_ms: int = 1800) -> None:
        """Display a micro-reaction emotion, then blend gracefully back to the base state."""
        name = (emotion or "").strip().lower()
        if name in {"", "neutral", "none", "clear"}:
            self._emotion = ""
            self._emotion_until = 0.0
            self.update()
            return
        if name not in VALID_EMOTIONS:
            return
        now = time.monotonic()
        self._emotion = name
        self._emotion_draw = name
        self._emotion_started = now
        self._emotion_until = math.inf if duration_ms <= 0 else now + (duration_ms / 1000.0)
        if name == "squinch":
            self._velocity[3] = _clamp(self._velocity[3] + 2.6, -3.5, 3.5)
            self._velocity[1] = _clamp(self._velocity[1] - 28.0, -70.0, 70.0)
        elif name == "excited":
            self._velocity[1] = _clamp(self._velocity[1] - 42.0, -70.0, 70.0)
            self._velocity[3] = _clamp(self._velocity[3] + 1.8, -3.5, 3.5)
        elif name == "angry":
            self._velocity[0] = _clamp(self._velocity[0] + 55.0, -90.0, 90.0)
        self._wake_fx(now)
        self.update()

    def _boop(self, global_pos: QPoint) -> None:
        local = self.mapFromGlobal(global_pos)
        dx = _clamp((local.x() - self.width() / 2) / max(1, self.width() / 2), -1, 1)
        dy = _clamp((local.y() - IDLE_HEIGHT / 2 - SHADOW_MARGIN) / (IDLE_HEIGHT / 2), -1, 1)
        # A centered tap still gives a small upward flick.
        self._velocity[0] += (dx if abs(dx) > 0.15 else 0.25) * 65
        self._velocity[1] += (dy if abs(dy) > 0.15 else -0.65) * 50
        self._velocity[2] += (dx if abs(dx) > 0.15 else 0.25) * 80
        self._velocity[3] += 2.0
        for i, limit in enumerate((90, 70, 110, 3)):
            self._velocity[i] = _clamp(self._velocity[i], -limit, limit)
        self._boop_started = time.monotonic()
        self._wake_fx(self._boop_started)
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._pointer_press(event.globalPosition().toPoint())
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._press_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._pointer_move(event.globalPosition().toPoint())
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._pointer_release(event.globalPosition().toPoint())
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def event(self, event) -> bool:
        kind = event.type()
        if kind in (QEvent.Type.TouchBegin, QEvent.Type.TouchUpdate, QEvent.Type.TouchEnd,
                    QEvent.Type.TouchCancel):
            points = event.points()
            if kind == QEvent.Type.TouchBegin and points:
                self._touch_active = True
                self._pointer_press(points[0].globalPosition().toPoint())
            elif kind == QEvent.Type.TouchUpdate and self._touch_active and points:
                self._pointer_move(points[0].globalPosition().toPoint())
            elif kind == QEvent.Type.TouchEnd and self._touch_active:
                if points:
                    self._pointer_release(points[0].globalPosition().toPoint())
                else:
                    self._press_pos = self._press_origin = None
                self._touch_active = False
            elif kind == QEvent.Type.TouchCancel:
                self._touch_active = False
                self._press_pos = self._press_origin = None
                self._dragging = False
            event.accept()
            return True
        return super().event(event)

    def _apply_state(self, state: str, user_text: str, status_text: str) -> None:
        self._collapse_timer.stop()
        if state == "error" and self._state != "error":
            self._error_started = time.monotonic()
        self._state = state
        self._user_text = (user_text or "").strip()
        self._status_text = (status_text or "").strip()
        self._result_view.setVisible(state == "result")
        self._confirm_bar.setVisible(state == "confirm")
        if state == "result":
            self._result_view.setPlainText(self._status_text)
        if state == "listening":
            self._status_text = "Listening..."
        self._resize_for_state()

        self._blink_timer.stop()
        self._blink_started = None
        self._double_pending = False
        self._second_blink = False
        if state == "idle":
            self._level = 0.0
            self._schedule_blink()
        self._wake_fx()
        self.update()

    def _resize_for_state(self) -> None:
        if self._state == "idle":
            header = (IDLE_WIDTH, IDLE_HEIGHT)
        elif self._state == "listening":
            header = (200, 76)
        elif self._state == "result":
            header = (SUBTITLE_WIDTH, 220)
        elif self._state == "confirm":
            header = (SUBTITLE_WIDTH, 118)
        else:
            header = (SUBTITLE_WIDTH, 98 if self._user_text else 76)
        target = (max(header[0], DRAWER_WIDTH) if self._drawer_open else header[0],
                  header[1] + DRAWER_GAP + DRAWER_HEIGHT if self._drawer_open else header[1])

        self._anim.stop()
        self._from_size = self._size
        self._to_size = tuple(map(float, target))
        self._from_header = self._header_size
        self._to_header = tuple(map(float, header))
        self._from_drawer = self._drawer_amount
        self._to_drawer = 1.0 if self._drawer_open else 0.0
        if self._from_size != self._to_size or self._from_header != self._to_header:
            self._anim.setDuration(280)
            self._anim.start()
        else:
            self._sync_drawer()

    def _schedule_collapse(self, delay_ms: int) -> None:
        self._collapse_timer.start(max(0, delay_ms))

    def _collapse_to_idle(self) -> None:
        self._apply_state("idle", "", "")

    def _on_anim_step(self, value: object) -> None:
        t = float(value)
        self._size = tuple(a + (b - a) * t for a, b in zip(self._from_size, self._to_size))
        self._header_size = tuple(a + (b - a) * t for a, b in zip(self._from_header, self._to_header))
        self._drawer_amount = _lerp(self._from_drawer, self._to_drawer, t)
        self._apply_geometry()
        self._sync_drawer()
        self.update()

    def _schedule_blink(self) -> None:
        if self._double_pending:
            self._double_pending = False
            self._second_blink = True
            self._blink_timer.start(130)
        else:
            self._blink_timer.start(random.randint(3000, 5000))

    def _start_blink(self) -> None:
        if self._state == "idle":
            now = time.monotonic()
            self._blink_started = now
            self._wake_fx(now)
            if self._second_blink:
                self._second_blink = False
                self._blink_kind = "normal"
            else:
                chance = random.random()
                self._blink_kind = "asymmetric" if chance < 0.22 else "normal"
                self._double_pending = chance > 0.91

    def _wake_fx(self, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        self._last_activity_ts = ts
        if self._fx_timer.interval() != ACTIVE_FPS_MS:
            self._fx_timer.setInterval(ACTIVE_FPS_MS)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._wake_fx()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._wake_fx()
        super().leaveEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        self._last_tick = time.monotonic()
        self._wake_fx(self._last_tick)
        self._fx_timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._fx_timer.stop()
        super().hideEvent(event)

    def _on_fx_tick(self) -> None:
        now = time.monotonic()
        dt = _clamp(now - self._last_tick, 0.001, 0.05)
        self._last_tick = now
        if self._blink_started is not None:
            duration = 0.29 if self._blink_kind == "asymmetric" else 0.22
            if now - self._blink_started >= duration:
                self._blink_started = None
                self._schedule_blink()
        if self._state == "listening" and self._level_provider is not None:
            raw = max(0.0, min(1.0, float(self._level_provider())))
            self._level = self._level * 0.65 + raw * 0.35
        if self._emotion and now >= self._emotion_until:
            self._emotion = ""
        target_blend = 1.0 if self._emotion else 0.0
        blend_alpha = 1 - math.exp(-16 * dt)
        self._emotion_blend = _lerp(self._emotion_blend, target_blend, blend_alpha)
        if not self._emotion and self._emotion_blend < 0.01:
            self._emotion_blend = 0.0
            self._emotion_draw = ""

        cursor = QCursor.pos()
        cursor_moved = self._last_cursor is None or cursor != self._last_cursor
        hovering = self.geometry().contains(cursor)
        prev_gaze = self._gaze
        self._update_gaze(now, dt, cursor=cursor)
        self._update_eye_motion(now, dt)
        self._step_spring(dt)

        is_animating = (
            self._state != "idle"
            or self._drawer_open
            or self._anim.state() == QVariantAnimation.State.Running
            or self._dragging
            or self._blink_started is not None
            or bool(self._emotion)
            or self._emotion_blend > 0.01
            or any(abs(v) > 0.001 for v in self._spring)
            or any(abs(v) > 0.001 for v in self._velocity)
            or (now - self._boop_started < BOOP_SECONDS + 0.05)
            or (now - self._flash_started < 0.85)
            or now < self._idle_glance_until
            or cursor_moved
            or hovering
        )
        if is_animating:
            self._wake_fx(now)
            self._last_breath_step = int((now - self._epoch) * 1.8 / 0.35)
            self.update()
            return

        if now - self._last_activity_ts >= IDLE_STILL_SECONDS:
            if self._fx_timer.interval() != IDLE_FPS_MS:
                self._fx_timer.setInterval(IDLE_FPS_MS)
            breath_step = int((now - self._epoch) * 1.8 / 0.35)
            gaze_changed = (
                abs(self._gaze.x() - prev_gaze.x()) > 0.004
                or abs(self._gaze.y() - prev_gaze.y()) > 0.004
            )
            if breath_step != self._last_breath_step or gaze_changed:
                self._last_breath_step = breath_step
                self.update()
            return

        self.update()

    def _update_gaze(self, now: float, dt: float, cursor: QPoint | None = None) -> None:
        if cursor is None:
            cursor = QCursor.pos()
        if self._last_cursor is None or cursor != self._last_cursor:
            self._cursor_still_since = now
            self._idle_glance_until = 0.0
            self._last_cursor = cursor
        eye_center = self.mapToGlobal(QPoint(self.width() // 2, SHADOW_MARGIN + IDLE_HEIGHT // 2))
        delta = cursor - eye_center
        distance = math.hypot(delta.x(), delta.y())
        divisor = max(240.0, distance)
        target = QPointF(delta.x() / divisor, delta.y() / divisor)
        if self._state == "idle" and now - self._cursor_still_since > 2.5:
            if now >= self._idle_glance_next:
                angle = random.uniform(0, 2 * math.pi)
                self._idle_glance = QPointF(math.cos(angle) * 0.75, math.sin(angle) * 0.55)
                self._idle_glance_until = now + random.uniform(0.7, 1.3)
                self._idle_glance_next = now + random.uniform(3.5, 7)
            if now < self._idle_glance_until:
                target = target * 0.3 + self._idle_glance * 0.7
        if self._state == "thinking":
            target = QPointF(0.85 * math.sin((now - self._epoch) * 2.4), 0)
        elif self._state in {"speaking", "action"}:
            target = target * 0.35
        alpha = 1 - math.exp(-9 * dt)
        self._gaze = QPointF(_lerp(self._gaze.x(), target.x(), alpha),
                             _lerp(self._gaze.y(), target.y(), alpha))

    def _update_eye_motion(self, now: float, dt: float) -> None:
        width, height, y = 13.0, 23.0, 0.0
        if now - self._boop_started < BOOP_SECONDS:
            width, height = 16.0, 28.0
        elif self._state == "listening":
            width, height = 15.0 + self._level, 25.0 + self._level * 2
        elif self._state in {"speaking", "action"}:
            beat = math.sin((now - self._epoch) * 7)
            height = 22 + 1.4 * beat
            y = -1.8 * abs(beat)
        elif self._state == "error":
            t = _clamp((now - self._error_started) / 0.45, 0, 1)
            height *= 1 - 0.7 * math.sin(math.pi * t) ** 2
        alpha = 1 - math.exp(-18 * dt)
        self._eye_width = _lerp(self._eye_width, width, alpha)
        self._eye_height = _lerp(self._eye_height, height, alpha)
        self._eye_y = _lerp(self._eye_y, y, alpha)

    def _step_spring(self, dt: float) -> None:
        # Small integration steps keep the damped spring stable after a delayed frame.
        steps = max(1, math.ceil(dt / 0.008))
        step = dt / steps
        for _ in range(steps):
            for i in range(4):
                acceleration = -180 * self._spring[i] - 15 * self._velocity[i]
                self._velocity[i] += acceleration * step
                self._spring[i] += self._velocity[i] * step
        for i in range(4):
            if abs(self._spring[i]) < 0.001 and abs(self._velocity[i]) < 0.001:
                self._spring[i] = self._velocity[i] = 0.0

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        m = SHADOW_MARGIN
        w = min(self._header_size[0], self.width() - 2 * m)
        h = min(self._header_size[1], self.height() - 2 * m)
        if w <= 0 or h <= 0:
            return
        left = (self.width() - w) / 2
        rect = QRectF(left, m, w, h)
        center = rect.center()
        sx, sy, angle, squash = self._spring
        stretch = _clamp(squash * 0.055, -3 / w, 3 / w)
        painter.translate(center.x() + _clamp(sx, -2, 2), center.y() + _clamp(sy, -2, 2))
        painter.rotate(_clamp(angle, -2.2, 2.2) * min(1.0, IDLE_WIDTH / w))
        painter.scale(1 + stretch, 1 - stretch * 1.5)
        painter.translate(-center.x(), -center.y())
        radius = min(24, h / 2) if self._state == "result" else h / 2
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        # A quiet neutral rim and inner sheen define the capsule.
        breath = (0.5 + 0.5 * math.sin((time.monotonic() - self._epoch) * 1.8)
                  if self._state == "idle" else 0.5)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.fillPath(path, QColor("#0a0a0a"))
        elapsed = time.monotonic() - self._flash_started
        flash = max(0.0, 1 - elapsed / 0.8) * abs(math.sin(elapsed * 18)) if elapsed < 0.8 else 0
        rim = QColor(int(46 + 110 * flash), int(46 + 110 * flash), int(54 + 110 * flash))
        rim_width = 1 + flash
        if self._emotion_draw and self._emotion_blend > 0.01:
            emo_elapsed = time.monotonic() - self._emotion_started
            b = self._emotion_blend
            if self._emotion_draw == "rewarding":
                shimmer = 0.55 + 0.45 * math.sin(emo_elapsed * 6.0)
                tint = QColor(245, 197, 66)
                a = 0.48 * b * shimmer
                rim = QColor(
                    int(_lerp(rim.red(), tint.red(), a)),
                    int(_lerp(rim.green(), tint.green(), a)),
                    int(_lerp(rim.blue(), tint.blue(), a)),
                )
                rim_width = max(rim_width, 1.0 + 0.7 * b * shimmer)
            elif self._emotion_draw == "excited":
                pulse = 0.5 + 0.5 * math.sin(emo_elapsed * 14.0)
                a = 0.55 * b * pulse
                rim = QColor(
                    int(_lerp(rim.red(), 245, a)),
                    int(_lerp(rim.green(), 245, a)),
                    int(_lerp(rim.blue(), 250, a)),
                )
                rim_width = max(rim_width, 1.0 + 0.8 * b * pulse)
            elif self._emotion_draw == "angry":
                a = 0.45 * b
                rim = QColor(
                    int(_lerp(rim.red(), 224, a)),
                    int(_lerp(rim.green(), 79, a)),
                    int(_lerp(rim.blue(), 79, a)),
                )
                rim_width = max(rim_width, 1.0 + 0.6 * b)
            elif self._emotion_draw == "stressed":
                a = 0.36 * b * (0.7 + 0.3 * math.sin(emo_elapsed * 10.0))
                rim = QColor(
                    int(_lerp(rim.red(), 245, a)),
                    int(_lerp(rim.green(), 158, a)),
                    int(_lerp(rim.blue(), 11, a)),
                )
        painter.setPen(QPen(rim, rim_width))
        painter.drawPath(path)
        painter.setClipPath(path)

        cx = left + w / 2
        cy = m + IDLE_HEIGHT / 2
        # The faint reflection moves against the gaze.
        reflection = QPainterPath()
        shift = -self._gaze.x() * 3
        lift = -self._gaze.y() * 0.5
        reflection.moveTo(cx - w * 0.19 + shift, m + 1.5 + lift)
        reflection.quadTo(cx + shift, m + 0.7 + lift, cx + w * 0.19 + shift, m + 1.5 + lift)
        painter.setPen(QPen(QColor(205, 205, 210, int(20 + 10 * breath)), 1))
        painter.drawPath(reflection)
        self._draw_eyes(painter, cx, cy)
        if self._state != "idle" or h > IDLE_HEIGHT:
            opacity = max(0.0, min(1.0, (h - IDLE_HEIGHT) / 24))
            if opacity > 0.01 and self._state != "result":
                painter.setOpacity(opacity)
                if self._user_text:
                    self._draw_line(painter, self._user_text, self._user_font, QColor("#a1a1ad"),
                                    left + 22, m + 48, w - 44, 19)
                    status_y = m + 68
                else:
                    status_y = m + 48
                self._draw_line(painter, self._status_text, self._status_font, QColor("#f5f5f7"),
                                left + 22, status_y, w - 44, 22)
        painter.end()

    @staticmethod
    def _draw_line(painter: QPainter, text: str, font: QFont, color: QColor,
                   x: float, y: float, width: float, height: float) -> None:
        painter.setFont(font)
        painter.setPen(color)
        line = " ".join(text.splitlines())
        line = QFontMetrics(font).elidedText(line, Qt.TextElideMode.ElideRight, max(1, int(width)))
        painter.drawText(QRectF(x, y, width, height), Qt.AlignmentFlag.AlignCenter, line)

    def _draw_eyes(self, painter: QPainter, cx: float, cy: float) -> None:
        now = time.monotonic()
        emo = self._emotion_draw
        blend = self._emotion_blend
        if emo and blend > 0.05:
            self._draw_emotion_eyes(painter, cx, cy, now, emo, blend)
            return

        width = self._eye_width
        painter.setPen(Qt.PenStyle.NoPen)
        for index, offset in enumerate((-15, 15)):
            height = self._eye_height
            if self._blink_started is not None and now - self._boop_started >= BOOP_SECONDS:
                delay = 0.065 * index if self._blink_kind == "asymmetric" else 0
                t = _clamp((now - self._blink_started - delay) / 0.22, 0, 1)
                height *= 1 - 0.94 * math.sin(math.pi * t) ** 2
            x = cx + offset + _clamp(self._gaze.x(), -1, 1) * 6
            y = cy + self._eye_y + _clamp(self._gaze.y(), -1, 1) * 4
            for spread, alpha in ((2, 10), (1, 22)):
                painter.setBrush(QColor(245, 245, 247, alpha))
                painter.drawRoundedRect(QRectF(x - width / 2 - spread, y - height / 2 - spread,
                                               width + spread * 2, height + spread * 2),
                                        min(width, height) / 2 + spread,
                                        min(width, height) / 2 + spread)
            eye = QRectF(x - width / 2, y - height / 2, width, height)
            painter.setBrush(QColor("#f5f5f7"))
            radius = min(width, height) / 2
            painter.drawRoundedRect(eye, radius, radius)

    def _draw_emotion_eyes(
        self, painter: QPainter, cx: float, cy: float, now: float, emo: str, blend: float
    ) -> None:
        elapsed = max(0.0, now - self._emotion_started)
        base_gaze_x = _clamp(self._gaze.x(), -1, 1) * 6
        base_gaze_y = _clamp(self._gaze.y(), -1, 1) * 4
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        def draw_stroke_eye(path: QPainterPath, stroke_width: float) -> None:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for spread, alpha in ((4.0, 14), (2.0, 28)):
                painter.setPen(QPen(QColor(245, 245, 247, int(alpha * blend)),
                                    stroke_width + spread, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                painter.drawPath(path)
            painter.setPen(QPen(QColor(245, 245, 247, int(255)),
                                stroke_width, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawPath(path)

        if emo == "squinch":
            # Tight > < chevrons with a quick compression bounce.
            squeeze = 1.0 - 0.22 * math.exp(-elapsed * 8.0) * math.cos(elapsed * 26.0)
            for index, offset in enumerate((-15.0, 15.0)):
                ex = cx + offset + base_gaze_x * 0.25
                ey = cy + self._eye_y + base_gaze_y * 0.2
                s = 6.5 * blend * squeeze
                sign = 1.0 if index == 0 else -1.0
                chevron = QPainterPath()
                chevron.moveTo(ex - sign * s, ey - s * 0.78)
                chevron.lineTo(ex + sign * s, ey)
                chevron.lineTo(ex - sign * s, ey + s * 0.78)
                draw_stroke_eye(chevron, 3.8)
            painter.restore()
            return

        if emo in {"happy", "rewarding"}:
            # Upward smiling arcs (^ ^) with a gentle float.
            lift = math.sin(elapsed * 5.0) * -2.2 * blend
            for offset in (-15.0, 15.0):
                ex = cx + offset + base_gaze_x * 0.35
                ey = cy + self._eye_y + lift + base_gaze_y * 0.25 + 2.0
                w = 15.0 * blend + 2.0
                h = 10.5 * blend + 1.0
                arc = QPainterPath()
                arc.moveTo(ex - w / 2, ey + h * 0.15)
                arc.quadTo(ex, ey - h, ex + w / 2, ey + h * 0.15)
                draw_stroke_eye(arc, 4.0)
            painter.restore()
            return

        # Solid-eye emotions: excited, angry, scared, stressed, flicker, confused, sleepy.
        eye_offsets = (-15.0, 15.0)
        shake_x = 0.0
        shake_y = 0.0
        alpha_mult = 1.0
        width_mults = [1.0, 1.0]
        height_mults = [1.0, 1.0]
        y_shifts = [0.0, 0.0]

        if emo == "excited":
            width_mults = [1.0 + 0.24 * blend, 1.0 + 0.24 * blend]
            height_mults = [1.0 + 0.18 * blend, 1.0 + 0.18 * blend]
            hop = abs(math.sin(elapsed * 12.0)) * -4.2 * math.exp(-elapsed * 1.4)
            shake_y = hop * blend
        elif emo == "angry":
            shake_x = math.sin(elapsed * 46.0) * 2.6 * math.exp(-elapsed * 2.2) * blend
            width_mults = [1.0 + 0.08 * blend, 1.0 + 0.08 * blend]
            height_mults = [1.0 - 0.12 * blend, 1.0 - 0.12 * blend]
        elif emo == "scared":
            eye_offsets = (-_lerp(15.0, 11.2, blend), _lerp(15.0, 11.2, blend))
            width_mults = [1.0 + 0.18 * blend, 1.0 + 0.18 * blend]
            height_mults = [1.0 + 0.28 * blend, 1.0 + 0.28 * blend]
            shake_x = math.sin(elapsed * 65.0) * 1.2 * blend
            shake_y = math.cos(elapsed * 77.0) * 0.9 * blend
        elif emo == "stressed":
            width_mults = [1.0 - 0.18 * blend, 1.0 - 0.18 * blend]
            height_mults = [1.0 - 0.28 * blend, 1.0 - 0.28 * blend]
            shake_x = (math.sin(elapsed * 14.0) * 5.2 + math.sin(elapsed * 53.0) * 0.7) * blend
            shake_y = math.cos(elapsed * 47.0) * 0.5 * blend
        elif emo == "flicker":
            # 3-frame rapid opacity/height glitch flicker.
            frame = int(elapsed / 0.06)
            pattern = (0.15, 0.92, 0.12, 0.85, 0.25, 1.0)
            factor = pattern[frame] if frame < len(pattern) else 1.0
            alpha_mult = _lerp(1.0, factor, blend)
            h_factor = _lerp(1.0, 0.28 if factor < 0.4 else 1.0, blend)
            height_mults = [h_factor, h_factor]
            shake_x = ((1.8 if frame % 2 else -1.8) if frame < 5 else 0.0) * blend
        elif emo == "confused":
            width_mults = [1.0 + 0.16 * blend, 1.0 - 0.16 * blend]
            height_mults = [1.0 + 0.18 * blend, 1.0 - 0.26 * blend]
            y_shifts = [-2.5 * blend, 2.5 * blend]
        elif emo == "sleepy":
            droop = 0.52 * blend
            slow_blink = 0.5 + 0.5 * math.sin(elapsed * 1.9)
            lid_drop = droop + 0.18 * slow_blink * blend
            height_mults = [1.0 - 0.12 * blend, 1.0 - 0.12 * blend]
            y_shifts = [2.2 * blend, 2.2 * blend]

        painter.setPen(Qt.PenStyle.NoPen)
        for index, offset in enumerate(eye_offsets):
            w = self._eye_width * width_mults[index]
            h = max(3.0, self._eye_height * height_mults[index])
            x = cx + offset + base_gaze_x * (0.3 if emo in {"angry", "stressed"} else 0.7) + shake_x
            y = cy + self._eye_y + base_gaze_y * 0.5 + y_shifts[index] + shake_y
            for spread, alpha in ((2, 10), (1, 22)):
                painter.setBrush(QColor(245, 245, 247, int(alpha * alpha_mult)))
                painter.drawRoundedRect(
                    QRectF(x - w / 2 - spread, y - h / 2 - spread, w + spread * 2, h + spread * 2),
                    min(w, h) / 2 + spread,
                    min(w, h) / 2 + spread,
                )
            eye = QRectF(x - w / 2, y - h / 2, w, h)
            painter.setBrush(QColor(245, 245, 247, int(255 * alpha_mult)))
            radius = min(w, h) / 2
            painter.drawRoundedRect(eye, radius, radius)

            if emo == "angry":
                # Slanted inner-brow cut (\ /) using the capsule dark background color.
                cut = QPainterPath()
                cut_depth = h * 0.52 * blend
                if index == 0:
                    cut.moveTo(eye.left() - 2, eye.top() - 2)
                    cut.lineTo(eye.right() + 2, eye.top() - 2)
                    cut.lineTo(eye.right() + 2, eye.top() + cut_depth)
                else:
                    cut.moveTo(eye.left() - 2, eye.top() - 2)
                    cut.lineTo(eye.right() + 2, eye.top() - 2)
                    cut.lineTo(eye.left() - 2, eye.top() + cut_depth)
                cut.closeSubpath()
                painter.setBrush(QColor("#0a0a0a"))
                painter.drawPath(cut)
            elif emo == "sleepy":
                # Half-lidded drooping eyelid mask across the top of each eye.
                lid = QPainterPath()
                lid_y = eye.top() + h * min(0.72, lid_drop)
                lid.moveTo(eye.left() - 2, eye.top() - 2)
                lid.lineTo(eye.right() + 2, eye.top() - 2)
                lid.lineTo(eye.right() + 2, lid_y)
                lid.quadTo(x, lid_y + 1.8 * blend, eye.left() - 2, lid_y)
                lid.closeSubpath()
                painter.setBrush(QColor("#0a0a0a"))
                painter.drawPath(lid)

        painter.restore()

