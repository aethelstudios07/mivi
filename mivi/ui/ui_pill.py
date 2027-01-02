"""Floating, draggable Mivi pill with animated eyes, command bar, and dark-glass drawer."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import math
import os
import random
import sys
import time
from collections import deque
from typing import Callable

from PyQt6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QRectF,
    QSettings,
    Qt,
    QTimer,
    QVariantAnimation,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

import mivi.core.config as _cfg
from mivi.core.config import KILL_HOTKEY, NOTES_DIR
from mivi.core.logger_setup import LOG_FILE, LOGS_DIR

IDLE_WIDTH = 136
IDLE_HEIGHT = 48
COMMAND_BAR_WIDTH = 420
COMMAND_BAR_HEIGHT = 50
SHADOW_MARGIN = 7
SUBTITLE_WIDTH = 352
DRAWER_WIDTH = 392
DRAWER_SHADOW_MARGIN = 12
DRAWER_RADIUS = 18
DRAWER_PAD = 18
DRAWER_HEIGHT = 204
DRAWER_GAP = 8
DRAWER_ANIM_MS = 150
DRAWER_SLIDE_PX = 6
SINGLE_CLICK_DELAY_MS = 220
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

_UI_FONT_FAMILY: str | None = None


def _resolve_ui_font_family() -> str:
    global _UI_FONT_FAMILY
    if _UI_FONT_FAMILY is None:
        try:
            families = set(QFontDatabase.families())
        except Exception:
            families = set()
        for candidate in ("Segoe UI Variable Text", "Segoe UI Variable", "Segoe UI"):
            if candidate in families:
                _UI_FONT_FAMILY = candidate
                break
        else:
            _UI_FONT_FAMILY = "Segoe UI"
    return _UI_FONT_FAMILY


def _ui_font(
    pixel_size: float,
    weight: QFont.Weight = QFont.Weight.Normal,
    letter_spacing: float = 0.0,
) -> QFont:
    font = QFont(_resolve_ui_font_family())
    font.setPixelSize(max(8, round(pixel_size)))
    font.setWeight(weight)
    if letter_spacing:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, letter_spacing)
    return font


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(value, high))


def _lerp(current: float, target: float, amount: float) -> float:
    return current + (target - current) * amount


def draw_vector_icon(painter: QPainter, name: str, rect: QRectF, color: QColor) -> None:
    """Draw crisp antialiased 1.5px vector icons inside rect (no emojis or bitmaps)."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(color, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    cx = rect.center().x()
    cy = rect.center().y()
    s = min(rect.width(), rect.height())

    if name == "mic":
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        # Mic capsule
        mw = s * 0.34
        mh = s * 0.48
        painter.drawRoundedRect(QRectF(cx - mw / 2.0, cy - mh * 0.72, mw, mh), mw / 2.0, mw / 2.0)
        # Cradle arc
        arc_r = s * 0.30
        arc_rect = QRectF(cx - arc_r, cy - arc_r * 0.9, arc_r * 2.0, arc_r * 1.95)
        painter.drawArc(arc_rect, 180 * 16, 180 * 16)
        # Stem + base
        stem_top = cy + arc_r * 1.05
        stem_bot = cy + s * 0.46
        painter.drawLine(QPointF(cx, stem_top), QPointF(cx, stem_bot))
        painter.drawLine(QPointF(cx - s * 0.18, stem_bot), QPointF(cx + s * 0.18, stem_bot))
    elif name == "record_dot":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        r = s * 0.30
        painter.drawEllipse(QPointF(cx, cy), r, r)
    elif name == "stop_square":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        side = s * 0.54
        painter.drawRoundedRect(QRectF(cx - side / 2.0, cy - side / 2.0, side, side), 2.0, 2.0)
    elif name == "camera":
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        bw = s * 0.86
        bh = s * 0.62
        top = cy - bh * 0.44
        painter.drawRoundedRect(QRectF(cx - bw / 2.0, top, bw, bh), 2.4, 2.4)
        # Top notch
        nw = bw * 0.34
        notch = QPainterPath()
        notch.moveTo(cx - nw * 0.65, top)
        notch.lineTo(cx - nw * 0.35, top - s * 0.13)
        notch.lineTo(cx + nw * 0.35, top - s * 0.13)
        notch.lineTo(cx + nw * 0.65, top)
        painter.drawPath(notch)
        # Lens
        lr = s * 0.17
        painter.drawEllipse(QPointF(cx, top + bh / 2.0), lr, lr)
    elif name == "notes":
        painter.setPen(QPen(color, 1.35, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        pw = s * 0.68
        ph = s * 0.82
        left = cx - pw / 2.0
        top = cy - ph / 2.0
        painter.drawRoundedRect(QRectF(left, top, pw, ph), 2.2, 2.2)
        painter.drawLine(QPointF(left + pw * 0.24, cy - ph * 0.12), QPointF(left + pw * 0.76, cy - ph * 0.12))
        painter.drawLine(QPointF(left + pw * 0.24, cy + ph * 0.16), QPointF(left + pw * 0.62, cy + ph * 0.16))
    elif name == "chevron_down":
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        chev = QPainterPath()
        chev.moveTo(cx - s * 0.30, cy - s * 0.12)
        chev.lineTo(cx, cy + s * 0.18)
        chev.lineTo(cx + s * 0.30, cy - s * 0.12)
        painter.drawPath(chev)

    painter.restore()


class _ControlCard(QFrame):
    """Matte obsidian dark-glass popover with custom multi-step painted drop shadow."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def mousePressEvent(self, event):  # noqa: N802
        event.accept()

    def mouseReleaseEvent(self, event):  # noqa: N802
        event.accept()

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        m = float(DRAWER_SHADOW_MARGIN)
        card_rect = QRectF(m, m - 2.0, self.width() - 2.0 * m, self.height() - 2.0 * m)
        if card_rect.width() <= 0 or card_rect.height() <= 0:
            p.end()
            return

        # Soft multi-step ambient drop shadow inside the transparent outer margin.
        shadow_steps = (
            (10.0, 5.0, 14),
            (7.5, 4.0, 20),
            (5.5, 3.0, 26),
            (3.5, 2.0, 34),
            (1.8, 1.0, 40),
        )
        p.setPen(Qt.PenStyle.NoPen)
        for spread, dy, alpha in shadow_steps:
            p.setBrush(QColor(0, 0, 0, alpha))
            srect = card_rect.adjusted(-spread * 0.55, -spread * 0.25 + dy, spread * 0.55, spread * 0.65 + dy)
            p.drawRoundedRect(srect, DRAWER_RADIUS + spread * 0.35, DRAWER_RADIUS + spread * 0.35)

        # Matte obsidian glass surface (#0D0E12 @ 246 alpha)
        path = QPainterPath()
        path.addRoundedRect(card_rect, DRAWER_RADIUS, DRAWER_RADIUS)
        p.fillPath(path, QColor(13, 14, 18, 246))

        # Subtle 1px inner top-edge highlight (rgba(255,255,255,0.05))
        p.save()
        p.setClipPath(path)
        p.setPen(QPen(QColor(255, 255, 255, 13), 1.0))
        inset_rect = card_rect.adjusted(0.8, 0.8, -0.8, 0.0)
        p.drawLine(
            QPointF(inset_rect.left() + DRAWER_RADIUS * 0.8, inset_rect.top() + 0.5),
            QPointF(inset_rect.right() - DRAWER_RADIUS * 0.8, inset_rect.top() + 0.5),
        )
        p.restore()

        # Crisp 1px outer border (rgba(255,255,255,0.08))
        p.setPen(QPen(QColor(255, 255, 255, 20), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(card_rect.adjusted(0.5, 0.5, -0.5, -0.5), DRAWER_RADIUS, DRAWER_RADIUS)
        p.end()


class _IconPillButton(QPushButton):
    """Crisp flat pill button with custom vector icon, hover/press states, and active modes."""

    def __init__(
        self,
        text: str,
        icon_name: str = "",
        *,
        variant: str = "quick",
        height: int = 38,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self._icon_name = icon_name
        self._variant = variant
        self._active = False
        self._hovered = False
        self._pressed = False
        self._pulse_phase = 0.0
        self.setFixedHeight(height)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._font = _ui_font(
            12.5 if variant == "quick" else 13.0,
            QFont.Weight.DemiBold if variant == "listen" else QFont.Weight.Medium,
        )

    def set_icon_name(self, name: str) -> None:
        if self._icon_name != name:
            self._icon_name = name
            self.update()

    def set_active(self, active: bool) -> None:
        val = bool(active)
        if self._active != val:
            self._active = val
            self.update()

    def is_active(self) -> bool:
        return self._active

    def set_pulse_phase(self, phase: float) -> None:
        self._pulse_phase = float(phase)
        if self._active:
            self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self._pressed = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)

        if self._variant == "listen":
            radius = 11.0
            if self._active:
                bg = QColor(239, 68, 68, 48 if self._hovered else 38)
                border = QColor(239, 68, 68, 140)
                fg = QColor("#FCA5A5")
            else:
                if self._pressed:
                    bg = QColor("#DCDFE4")
                elif self._hovered:
                    bg = QColor("#FFFFFF")
                else:
                    bg = QColor("#F3F4F6")
                border = QColor(0, 0, 0, 0)
                fg = QColor("#0B0C0F")
        else:
            radius = 10.0
            if self._active:
                bg = QColor(239, 68, 68, 46 if self._hovered else 36)
                border = QColor(239, 68, 68, 115)
                fg = QColor("#FCA5A5")
            else:
                if self._pressed:
                    bg = QColor("#222630")
                elif self._hovered:
                    bg = QColor("#1C1F27")
                else:
                    bg = QColor("#14161B")
                border = QColor(255, 255, 255, 38 if self._hovered else 18)
                fg = QColor("#E5E7EB")

        p.setBrush(bg)
        p.setPen(QPen(border, 1.0) if border.alpha() > 0 else Qt.PenStyle.NoPen)
        p.drawRoundedRect(rect, radius, radius)
        p.setClipRect(rect.adjusted(2.0, 1.0, -2.0, -1.0))

        label = self.text()
        p.setFont(self._font)
        fm = QFontMetrics(self._font)
        text_w = fm.horizontalAdvance(label)
        has_icon = bool(self._icon_name) or (self._variant == "listen" and self._active)
        icon_s = 13.5
        gap = 5.0 if has_icon and label else 0.0
        total_w = (icon_s if has_icon else 0.0) + gap + text_w
        start_x = max(8.0, (self.width() - total_w) / 2.0)
        cy = self.height() / 2.0

        if self._variant == "listen" and self._active:
            alpha = int(155 + 100 * (0.5 + 0.5 * math.sin(self._pulse_phase)))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(248, 113, 113, alpha))
            p.drawEllipse(QPointF(start_x + icon_s / 2.0, cy), 3.6, 3.6)
        elif self._icon_name:
            icon_color = QColor("#E5484D") if (self._icon_name == "record_dot" and not self._active) else fg
            icon_rect = QRectF(start_x, cy - icon_s / 2.0, icon_s, icon_s)
            draw_vector_icon(p, self._icon_name, icon_rect, icon_color)

        p.setPen(fg)
        text_x = start_x + (icon_s + gap if has_icon else 0.0)
        p.drawText(
            QRectF(text_x, 0.0, text_w + 2.0, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            label,
        )
        p.end()


class _LinkButton(QPushButton):
    """Low-emphasis flat footer link button."""

    def __init__(self, text: str, *, danger: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._danger = danger
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFlat(True)
        self.setFont(_ui_font(11.5, QFont.Weight.Normal))
        hover_color = "#F87171" if danger else "#EAECEF"
        self.setStyleSheet(
            f"QPushButton {{ background: transparent; border: none; color: #6E7380; padding: 2px 1px; }}"
            f"QPushButton:hover {{ color: {hover_color}; }}"
            f"QPushButton:pressed {{ color: {hover_color}; }}"
        )


class _DarkComboBox(QComboBox):
    """Recessed monochrome combo box with painted vector chevron and frameless dark popup."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(36)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFont(_ui_font(13.0, QFont.Weight.Normal))
        popup_view = QListView(self)
        popup_view.setMouseTracking(True)
        popup_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        popup_view.setUniformItemSizes(True)
        popup_view.setSpacing(1)
        self.setView(popup_view)

    def showPopup(self) -> None:  # noqa: N802
        super().showPopup()
        container = self.view().window()
        if container is not None and container is not self.window():
            container.setWindowFlags(
                Qt.WindowType.Popup
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.NoDropShadowWindowHint
            )
            container.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
            container.setStyleSheet(
                "QFrame { background: #14161B; border: 1px solid rgba(255, 255, 255, 0.10);"
                " border-radius: 10px; }"
            )
            container.show()

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        icon_rect = QRectF(self.width() - 22.0, (self.height() - 12.0) / 2.0, 12.0, 12.0)
        draw_vector_icon(p, "chevron_down", icon_rect, QColor(236, 238, 242, 165))
        p.end()


class MinimalToggleSwitch(QWidget):
    """Animated 34x19 monochrome capsule switch (13px thumb, 130ms OutCubic)."""

    toggled = pyqtSignal(bool)

    def __init__(
        self,
        label: str,
        *,
        show_active_dot: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._label = label
        self._show_active_dot = show_active_dot
        self._checked = False
        self._pos = 0.0
        self._font = _ui_font(12.0, QFont.Weight.Medium)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(22)
        text_w = QFontMetrics(self._font).horizontalAdvance(label)
        extra_dot = 10 if show_active_dot else 0
        self.setFixedWidth(34 + 6 + text_w + extra_dot + 2)

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(130)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_step)

    def text(self) -> str:
        return self._label

    def isChecked(self) -> bool:  # noqa: N802
        return self._checked

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        value = bool(checked)
        if self._checked == value:
            return
        self._checked = value
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if value else 0.0)
        if self.isVisible():
            self._anim.start()
        else:
            self._pos = 1.0 if value else 0.0
            self.update()
        self.toggled.emit(value)

    def click(self) -> None:
        self.setChecked(not self._checked)

    def _on_step(self, value: object) -> None:
        self._pos = float(value)
        self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.click()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        tw, th = 34.0, 19.0
        ty = (self.height() - th) / 2.0
        track = QRectF(0.5, ty, tw, th)

        # OFF: #1E2028 + rgba(255,255,255,0.06) border | ON: #F2F3F5
        bg = QColor(
            int(_lerp(0x1E, 0xF2, self._pos)),
            int(_lerp(0x20, 0xF3, self._pos)),
            int(_lerp(0x28, 0xF5, self._pos)),
            255,
        )
        border_alpha = int(_lerp(16, 0, self._pos))
        p.setPen(QPen(QColor(255, 255, 255, border_alpha), 1.0) if border_alpha > 0 else Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(track, th / 2.0, th / 2.0)

        # 13px sliding thumb: OFF #6C727F | ON #0D0E12
        kd = 13.0
        kx = _lerp(3.0, tw - kd - 2.5, self._pos)
        ky = ty + (th - kd) / 2.0
        thumb = QColor(
            int(_lerp(0x6C, 0x0D, self._pos)),
            int(_lerp(0x72, 0x0E, self._pos)),
            int(_lerp(0x7F, 0x12, self._pos)),
            255,
        )
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(thumb)
        p.drawEllipse(QRectF(kx, ky, kd, kd))

        # Label: OFF #7C8290 | ON #F3F4F6
        tx = tw + 6.0
        p.setFont(self._font)
        fm = QFontMetrics(self._font)
        p.setPen(QColor("#F3F4F6") if self._checked else QColor("#7C8290"))
        p.drawText(
            QRectF(tx, 0.0, fm.horizontalAdvance(self._label) + 2.0, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self._label,
        )

        # Tiny 5px soft-emerald dot next to "Live" when active.
        if self._show_active_dot and self._checked:
            dot_x = tx + fm.horizontalAdvance(self._label) + 6.0
            dot_y = self.height() / 2.0
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#34D399"))
            p.drawEllipse(QPointF(dot_x, dot_y), 2.5, 2.5)
        p.end()


_PillToggle = MinimalToggleSwitch


def _create_tray_icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(255, 255, 255, 36), 1.5))
    painter.setBrush(QColor("#0a0a0c"))
    painter.drawRoundedRect(QRectF(3, 12, 58, 40), 20, 20)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#f5f5f7"))
    for x in (24, 40):
        painter.drawRoundedRect(QRectF(x - 4, 23, 8, 18), 4, 4)
    painter.end()
    return QIcon(pixmap)


class MiviPill(QWidget):
    """Always-on-top editorial dark-glass overlay with animated eyes and command bar."""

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
    voice_provider_changed = pyqtSignal(str)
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
    recording_indicator_requested = pyqtSignal(bool, str)
    dictating_indicator_requested = pyqtSignal(bool)
    auto_scroll_indicator_requested = pyqtSignal(bool, str, int, bool)
    stop_scroll_requested = pyqtSignal()
    hotkey_triggered = pyqtSignal(int)
    stop_recording_requested = pyqtSignal()
    record_toggled = pyqtSignal()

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
            "QPlainTextEdit { background: rgba(14, 15, 18, 240); color: #f5f5f7;"
            " border: 1px solid rgba(255, 255, 255, 0.09);"
            " border-radius: 10px; padding: 8px; font: 9.5pt 'Segoe UI'; }"
        )
        self._result_view.hide()

        self._confirm_bar = QFrame(self)
        self._confirm_bar.setStyleSheet(
            "QFrame { background: transparent; }"
            "QPushButton { color: #e8e8ed; background: rgba(255, 255, 255, 0.07);"
            " border: 1px solid rgba(255, 255, 255, 0.11);"
            " border-radius: 9px; padding: 4px 14px; font: 9pt 'Segoe UI'; }"
            "QPushButton:hover { background: rgba(255, 255, 255, 0.13); }"
            "QPushButton#confirmYes { background: rgba(46, 204, 113, 0.16);"
            " border-color: rgba(46, 204, 113, 0.42); color: #d4f5e2; }"
            "QPushButton#confirmYes:hover { background: rgba(46, 204, 113, 0.26); }"
            "QPushButton#confirmNo:hover { background: rgba(224, 79, 79, 0.20);"
            " border-color: rgba(224, 79, 79, 0.40); }"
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

        # Minimal borderless command input embedded inside the pill in command_bar mode (no Send button).
        self._cmd_input = QLineEdit(self)
        self._cmd_input.setPlaceholderText("Ask Mivi...")
        self._cmd_input.setStyleSheet(
            "QLineEdit { background: transparent; color: #f5f5f7; border: none;"
            " selection-background-color: rgba(255, 255, 255, 0.18);"
            " font: 10.5pt 'Segoe UI'; padding: 0px 2px; }"
        )
        self._cmd_input.returnPressed.connect(self._submit_text_command)
        self._cmd_input.installEventFilter(self)
        self._cmd_input.hide()

        self._confirm_expiry_timer = QTimer(self)
        self._confirm_expiry_timer.setSingleShot(True)
        self._confirm_expiry_timer.timeout.connect(self._clear_pending_confirm)
        self.pending_confirm_requested.connect(self._show_pending_confirm)
        self.pending_confirm_cleared.connect(self._clear_pending_confirm)
        self.recording_indicator_requested.connect(self.set_recording_indicator)
        self.dictating_indicator_requested.connect(self.set_dictating_indicator)
        self.auto_scroll_indicator_requested.connect(self.set_auto_scroll_indicator)

        self._rec_active = False
        self._dictating_active = False
        self._auto_scroll_active = False
        self._auto_scroll_dir = "down"
        self._auto_scroll_speed = 2
        self._auto_scroll_paused = False
        self._rec_kind = "screen"
        self._rec_started_at = 0.0
        self._last_rec_step = -1
        self._pending_message = ""
        self._rec_timer = QTimer(self)
        self._rec_timer.setInterval(500)
        self._rec_timer.timeout.connect(self._update_rec_timer)
        self._drawer_opacity: QGraphicsOpacityEffect | None = None

        self._state = "idle"
        self._user_text = ""
        self._status_text = ""
        self._size = (float(IDLE_WIDTH), float(IDLE_HEIGHT))
        self._header_size = self._size
        self._from_header = self._to_header = self._size
        self._drawer_open = False
        self._drawer_amount = self._from_drawer = self._to_drawer = 0.0
        self._bar_amount = self._from_bar = self._to_bar = 0.0
        self._from_size = self._size
        self._to_size = self._size
        self._center_x = 0.0
        self._top_y = 0
        self._settings = settings if settings is not None else QSettings("Mivi", "Mivi")
        self._screen_name = ""
        self._press_pos: QPoint | None = None
        self._press_origin: QPoint | None = None
        self._press_time = 0.0
        self._pending_click_pos: QPoint | None = None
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
        self._spring = [0.0] * 4
        self._velocity = [0.0] * 4
        self._user_font = QFont("Segoe UI", 9)
        self._status_font = QFont("Segoe UI", 10, QFont.Weight.Medium)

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
        self._anim.finished.connect(self._on_anim_finished)

        self._single_click_timer = QTimer(self)
        self._single_click_timer.setSingleShot(True)
        self._single_click_timer.setInterval(SINGLE_CLICK_DELAY_MS)
        self._single_click_timer.timeout.connect(self._on_single_click_timeout)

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
        self._outside_timer.timeout.connect(self._check_dismissal)
        self._outside_buttons = 0
        self.wake_status_changed.connect(self.set_wake_word_enabled)
        self.live_status_changed.connect(self.set_live_mode_enabled)
        self._tray: QSystemTrayIcon | None = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self._tray = QSystemTrayIcon(_create_tray_icon(), self)
            self._tray.setToolTip("Mivi Voice Assistant (F8 to speak, double-click to type)")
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
        self._pending_message = (message or "").strip()
        summary = self._pending_message if self._pending_message.lower().startswith("confirm:") else f"Confirm: {self._pending_message}"
        if hasattr(self, "_drawer_confirm_label"):
            self._drawer_confirm_label.setText(summary)
        if hasattr(self, "_drawer_confirm_banner"):
            self._drawer_confirm_banner.show()
        if self._drawer_open:
            self._resize_for_state()
        else:
            self._apply_state("confirm", "", self._pending_message)
            self._confirm_bar.show()
            self._confirm_bar.raise_()
        self._confirm_expiry_timer.start(max(1000, int(expiry_ms)))

    @pyqtSlot()
    def _clear_pending_confirm(self) -> None:
        self._confirm_expiry_timer.stop()
        self._pending_message = ""
        self._confirm_bar.hide()
        if hasattr(self, "_drawer_confirm_banner"):
            self._drawer_confirm_banner.hide()
        if self._drawer_open:
            self._resize_for_state()
        elif self._state == "confirm":
            self._apply_state("idle", "", "")

    def _on_confirm_clicked(self) -> None:
        self._confirm_expiry_timer.stop()
        self._pending_message = ""
        self._confirm_bar.hide()
        if hasattr(self, "_drawer_confirm_banner"):
            self._drawer_confirm_banner.hide()
        if self._drawer_open:
            self._resize_for_state()
        self.confirm_clicked.emit()

    def _on_cancel_clicked(self) -> None:
        self._confirm_expiry_timer.stop()
        self._pending_message = ""
        self._confirm_bar.hide()
        if hasattr(self, "_drawer_confirm_banner"):
            self._drawer_confirm_banner.hide()
        if self._drawer_open:
            self._resize_for_state()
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
            QFrame#controlCard {
                background: transparent;
                border: none;
            }
            QFrame#pendingBanner {
                background: #161512;
                border: 1px solid rgba(245, 197, 66, 0.35);
                border-radius: 12px;
            }
            QLabel#pendingLabel {
                color: #F3E8C8;
                background: transparent;
            }
            QPushButton#bannerConfirm {
                background: #F3F4F6;
                color: #0B0C0F;
                border: none;
                border-radius: 8px;
                padding: 4px 11px;
            }
            QPushButton#bannerConfirm:hover {
                background: #FFFFFF;
            }
            QPushButton#bannerCancel {
                background: transparent;
                color: #A1A6B3;
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 8px;
                padding: 4px 10px;
            }
            QPushButton#bannerCancel:hover {
                color: #EAECEF;
                border-color: rgba(255, 255, 255, 0.16);
            }
            QFrame#hairline {
                background: rgba(255, 255, 255, 0.06);
                border: none;
                max-height: 1px;
                min-height: 1px;
            }
            QComboBox {
                color: #ECEEF2;
                background: #14161B;
                border: 1px solid rgba(255, 255, 255, 0.07);
                border-radius: 10px;
                padding: 0px 26px 0px 12px;
            }
            QComboBox:hover {
                background: #191C22;
                border-color: rgba(255, 255, 255, 0.16);
            }
            QComboBox::drop-down {
                border: none;
                width: 24px;
                background: transparent;
            }
            QComboBox::down-arrow {
                image: none;
                width: 0px;
                height: 0px;
            }
            QComboBox QAbstractItemView {
                color: #ECEEF2;
                background: #14161B;
                border: 1px solid rgba(255, 255, 255, 0.10);
                border-radius: 10px;
                padding: 4px;
                outline: 0;
                selection-background-color: #22252E;
                selection-color: #FFFFFF;
            }
            QComboBox QAbstractItemView::item {
                min-height: 32px;
                padding-left: 10px;
                padding-right: 10px;
                border-radius: 6px;
            }
            QComboBox QAbstractItemView::item:hover {
                background: #22252E;
            }
            QComboBox QAbstractItemView::item:selected {
                background: #22252E;
                color: #FFFFFF;
            }
        """)

        layout = QVBoxLayout(card)
        pad = DRAWER_SHADOW_MARGIN + DRAWER_PAD
        layout.setContentsMargins(pad, pad - 2, pad, pad)
        layout.setSpacing(0)

        # Inline PendingAction Confirmation Banner (hidden when idle).
        self._drawer_confirm_banner = QFrame(card)
        self._drawer_confirm_banner.setObjectName("pendingBanner")
        banner_layout = QHBoxLayout(self._drawer_confirm_banner)
        banner_layout.setContentsMargins(12, 8, 8, 8)
        banner_layout.setSpacing(8)
        self._drawer_confirm_label = QLabel("", self._drawer_confirm_banner)
        self._drawer_confirm_label.setObjectName("pendingLabel")
        self._drawer_confirm_label.setFont(_ui_font(12.0, QFont.Weight.Medium))
        self._drawer_confirm_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        banner_layout.addWidget(self._drawer_confirm_label, 1)

        b_yes = QPushButton("Confirm", self._drawer_confirm_banner)
        b_yes.setObjectName("bannerConfirm")
        b_yes.setCursor(Qt.CursorShape.PointingHandCursor)
        b_yes.setFont(_ui_font(11.5, QFont.Weight.DemiBold))
        b_yes.clicked.connect(self._on_confirm_clicked)
        banner_layout.addWidget(b_yes)

        b_no = QPushButton("Cancel", self._drawer_confirm_banner)
        b_no.setObjectName("bannerCancel")
        b_no.setCursor(Qt.CursorShape.PointingHandCursor)
        b_no.setFont(_ui_font(11.5, QFont.Weight.Normal))
        b_no.clicked.connect(self._on_cancel_clicked)
        banner_layout.addWidget(b_no)

        self._drawer_confirm_banner.hide()
        layout.addWidget(self._drawer_confirm_banner)

        # Row 1: Primary Listen Pill + 3 Animated Monochrome Toggle Switches
        self._banner_gap = QWidget(card)
        self._banner_gap.setFixedHeight(12)
        self._banner_gap.hide()
        layout.addWidget(self._banner_gap)

        row1 = QHBoxLayout()
        row1.setContentsMargins(0, 0, 0, 0)
        row1.setSpacing(8)
        self._listen_btn = _IconPillButton("Listen", "mic", variant="listen", height=38, parent=card)
        self._listen_btn.setFixedWidth(96)
        self._listen_btn.clicked.connect(lambda checked=False: self._on_listen_btn_clicked())
        row1.addWidget(self._listen_btn)
        row1.addStretch(1)

        toggles = QHBoxLayout()
        toggles.setContentsMargins(0, 0, 0, 0)
        toggles.setSpacing(11)
        self._drawer_wake = MinimalToggleSwitch("Wake", parent=card)
        self._drawer_wake.toggled.connect(self.wake_word_toggled.emit)
        toggles.addWidget(self._drawer_wake)

        self._drawer_mute = MinimalToggleSwitch("Mute", parent=card)
        self._drawer_mute.toggled.connect(self.mute_toggled.emit)
        toggles.addWidget(self._drawer_mute)

        self._drawer_live = MinimalToggleSwitch("Live", show_active_dot=True, parent=card)
        self._drawer_live.toggled.connect(self.live_mode_toggled.emit)
        toggles.addWidget(self._drawer_live)
        row1.addLayout(toggles)
        layout.addLayout(row1)
        layout.addSpacing(14)

        # Row 2: 2-Column Recessed Dropdowns (VOICE & PROVIDER)
        selectors = QHBoxLayout()
        selectors.setContentsMargins(0, 0, 0, 0)
        selectors.setSpacing(12)

        def _make_combo_col(title: str, items: list[str], on_change) -> tuple[QVBoxLayout, _DarkComboBox]:
            col = QVBoxLayout()
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(5)
            lbl = QLabel(title, card)
            lbl.setFont(_ui_font(10.0, QFont.Weight.DemiBold, letter_spacing=0.8))
            lbl.setStyleSheet("color: #6E7380; background: transparent;")
            col.addWidget(lbl)
            combo = _DarkComboBox(card)
            combo.addItems(items)
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            on_change(combo)
            col.addWidget(combo)
            return col, combo

        _voice_providers = ("edge_tts", "piper_local", "elevenlabs")

        def _on_voice_combo_changed(idx: int) -> None:
            provider = _voice_providers[idx] if 0 <= idx < len(_voice_providers) else "edge_tts"
            self.voice_provider_changed.emit(provider)
            self.voice_engine_changed.emit(provider == "elevenlabs")

        voice_col, self._drawer_voice = _make_combo_col(
            "VOICE",
            ["Edge TTS", "Piper Local", "ElevenLabs"],
            lambda c: c.currentIndexChanged.connect(_on_voice_combo_changed),
        )
        prov_col, self._drawer_provider = _make_combo_col(
            "PROVIDER",
            ["Auto Failover", "Groq", "OpenRouter", "Gemini", "NVIDIA"],
            lambda c: c.currentTextChanged.connect(self.provider_changed.emit),
        )
        selectors.addLayout(voice_col, 1)
        selectors.addLayout(prov_col, 1)
        layout.addLayout(selectors)
        layout.addSpacing(12)

        # Row 3: 3 Balanced Quick-Action Pills (Record, Screenshot, Notes)
        quick_row = QHBoxLayout()
        quick_row.setContentsMargins(0, 0, 0, 0)
        quick_row.setSpacing(10)
        self._record_btn = _IconPillButton("Record", "record_dot", variant="quick", height=38, parent=card)
        self._record_btn.clicked.connect(lambda checked=False: self._on_record_btn_clicked())
        self._screenshot_btn = _IconPillButton("Screenshot", "camera", variant="quick", height=38, parent=card)
        self._screenshot_btn.clicked.connect(lambda checked=False: self._drawer_action(self.screenshot_requested.emit))
        self._notes_btn = _IconPillButton("Notes", "notes", variant="quick", height=38, parent=card)
        self._notes_btn.clicked.connect(lambda checked=False: self._open_notes_folder())

        for btn in (self._record_btn, self._screenshot_btn, self._notes_btn):
            btn.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            quick_row.addWidget(btn, 1)
        layout.addLayout(quick_row)

        # Contextual quick toggle shown only while hands-free auto-scroll is active.
        self._stop_scroll_gap = QWidget(card)
        self._stop_scroll_gap.setFixedHeight(8)
        self._stop_scroll_gap.hide()
        layout.addWidget(self._stop_scroll_gap)
        self._stop_scroll_btn = _IconPillButton("Stop Scroll", "stop_square", variant="quick", height=32, parent=card)
        self._stop_scroll_btn.clicked.connect(lambda checked=False: self.stop_scroll_requested.emit())
        self._stop_scroll_btn.hide()
        layout.addWidget(self._stop_scroll_btn)

        # Footer: Subtle hairline divider (14px top, 12px bottom) & low-emphasis links
        layout.addSpacing(14)
        hairline = QFrame(card)
        hairline.setObjectName("hairline")
        hairline.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(hairline)
        layout.addSpacing(12)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(6)
        links = (
            ("Calibrate", lambda: self._drawer_action(self.calibrate_mic_requested.emit)),
            ("Logs", self._open_logs),
            ("Reload", lambda: self._drawer_action(self.reload_config_requested.emit)),
            ("Reset", lambda: self._drawer_action(self.reset_position)),
        )
        for idx, (label, callback) in enumerate(links):
            if idx > 0:
                dot = QLabel("·", card)
                dot.setFont(_ui_font(11.5, QFont.Weight.Normal))
                dot.setStyleSheet("color: #3D414D; background: transparent;")
                footer.addWidget(dot)
            lnk = _LinkButton(label, parent=card)
            lnk.clicked.connect(lambda checked=False, fn=callback: fn())
            footer.addWidget(lnk)
        footer.addStretch(1)
        quit_lnk = _LinkButton("Quit", danger=True, parent=card)
        quit_lnk.clicked.connect(lambda checked=False: self._drawer_action(self.quit_requested.emit))
        footer.addWidget(quit_lnk)
        layout.addLayout(footer)

        card.hide()
        return card

    def _on_listen_btn_clicked(self) -> None:
        self._set_drawer_open(False)
        self.listen_requested.emit()

    def _on_record_btn_clicked(self) -> None:
        if self._rec_active:
            self.stop_recording_requested.emit()
        else:
            self.record_toggled.emit()

    def _drawer_target_size(self) -> tuple[int, int]:
        total_w = DRAWER_WIDTH + 2 * DRAWER_SHADOW_MARGIN
        if hasattr(self, "_drawer_confirm_banner"):
            show_banner = bool(self._pending_message)
            self._drawer_confirm_banner.setVisible(show_banner)
            if hasattr(self, "_banner_gap"):
                self._banner_gap.setVisible(show_banner)
        if hasattr(self, "_stop_scroll_btn"):
            show_scroll_stop = bool(self._auto_scroll_active)
            self._stop_scroll_btn.setVisible(show_scroll_stop)
            if hasattr(self, "_stop_scroll_gap"):
                self._stop_scroll_gap.setVisible(show_scroll_stop)
        hint_h = self._drawer.layout().sizeHint().height() if self._drawer.layout() is not None else 0
        total_h = max(DRAWER_HEIGHT + 2 * DRAWER_SHADOW_MARGIN, hint_h)
        return total_w, total_h

    def _drawer_action(self, callback) -> None:
        self._set_drawer_open(False)
        callback()

    def _submit_text_command(self) -> None:
        text = self._cmd_input.text().strip()
        if not text:
            self._close_command_bar()
            return
        self._cmd_input.clear()
        self._close_command_bar()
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

    def _open_command_bar(self) -> None:
        """Expand horizontally into the frameless Ask Mivi... command bar (eyes move right)."""
        self._single_click_timer.stop()
        self._pending_click_pos = None
        if self._drawer_open:
            self._drawer_open = False
        self._collapse_timer.stop()
        self._confirm_bar.hide()
        self._result_view.hide()
        self._state = "command_bar"
        self._user_text = ""
        self._status_text = ""
        self._blink_timer.stop()
        self._blink_started = None
        self._set_focusable(True)
        self._outside_buttons = 0
        self._outside_timer.start()
        self._wake_fx()
        self._resize_for_state()
        QTimer.singleShot(40, self._focus_cmd_input)

    def _close_command_bar(self) -> None:
        if self._state != "command_bar":
            return
        self._outside_timer.stop()
        self._cmd_input.clear()
        self._cmd_input.clearFocus()
        self._cmd_input.hide()
        self._set_focusable(False)
        self._apply_state("idle", "", "")

    def _set_drawer_open(self, opened: bool) -> None:
        if opened and self._state == "command_bar":
            self._close_command_bar()
        if self._drawer_open == opened:
            return
        self._drawer_open = opened
        self._wake_fx()
        if opened:
            self._outside_buttons = 0
            self._outside_timer.start()
        else:
            self._outside_timer.stop()
        self._resize_for_state()

    def _focus_cmd_input(self) -> None:
        if self._state == "command_bar":
            self._sync_command_input()
            self.activateWindow()
            self._cmd_input.setFocus(Qt.FocusReason.OtherFocusReason)

    def _sync_command_input(self) -> None:
        if self._state != "command_bar" and self._bar_amount <= 0.25:
            self._cmd_input.hide()
            return
        m = SHADOW_MARGIN
        w = min(self._header_size[0], self.width() - 2 * m)
        h = min(self._header_size[1], self.height() - 2 * m)
        left = (self.width() - w) / 2
        if self._bar_amount > 0.28 and w > 180:
            input_x = round(left + 22)
            input_w = max(40, round(w - 106))
            input_h = 28
            input_y = round(m + (h - input_h) / 2)
            self._cmd_input.setGeometry(input_x, input_y, input_w, input_h)
            self._cmd_input.show()
            self._cmd_input.raise_()
        else:
            self._cmd_input.hide()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is getattr(self, "_cmd_input", None) and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self._close_command_bar()
                return True
        return super().eventFilter(obj, event)

    def _check_dismissal(self) -> None:
        if (not self._drawer_open and self._state != "command_bar") or QApplication.activePopupWidget() is not None:
            return
        if os.name != "nt":
            return
        state = ctypes.windll.user32.GetAsyncKeyState
        state.argtypes = [ctypes.c_int]
        state.restype = ctypes.c_short
        buttons = (1 if state(0x01) & 0x8000 else 0) | (2 if state(0x02) & 0x8000 else 0)
        esc_pressed = bool(state(0x1B) & 0x8000)
        outside_click = bool(buttons & ~self._outside_buttons) and not self.geometry().contains(QCursor.pos())
        if esc_pressed or outside_click:
            if self._state == "command_bar":
                self._close_command_bar()
            if self._drawer_open:
                self._set_drawer_open(False)
        self._outside_buttons = buttons

    def _sync_drawer(self) -> None:
        if not self._drawer_open and self._drawer_amount <= 0.01:
            if self._drawer_opacity is not None:
                self._drawer.setGraphicsEffect(None)
                self._drawer_opacity = None
            self._drawer.hide()
            return
        if self._drawer_amount <= 0.01:
            return
        dw, dh = self._drawer_target_size()
        slide_y = round((1.0 - self._drawer_amount) * DRAWER_SLIDE_PX)
        base_y = round(SHADOW_MARGIN + self._header_size[1] + DRAWER_GAP - DRAWER_SHADOW_MARGIN + 2)
        self._drawer.setGeometry(
            (self.width() - dw) // 2,
            base_y + slide_y,
            dw,
            dh,
        )
        if self._drawer_amount < 0.995:
            if self._drawer_opacity is None:
                self._drawer_opacity = QGraphicsOpacityEffect(self._drawer)
                self._drawer.setGraphicsEffect(self._drawer_opacity)
            self._drawer_opacity.setOpacity(_clamp(self._drawer_amount, 0.0, 1.0))
        elif self._drawer_opacity is not None:
            self._drawer.setGraphicsEffect(None)
            self._drawer_opacity = None
        self._drawer.show()
        self._drawer.raise_()

    def _on_anim_finished(self) -> None:
        self._sync_drawer()
        self._sync_command_input()

    def _build_menu(self) -> QMenu:
        menu = QMenu()
        menu.setStyleSheet("""
            QMenu { background: rgba(14, 15, 18, 245); color: #f0f0f5;
                    border: 1px solid rgba(255, 255, 255, 0.10);
                    border-radius: 10px; padding: 4px; font: 9pt "Segoe UI"; }
            QMenu::item { padding: 6px 14px; border-radius: 6px; }
            QMenu::item:selected { background: rgba(255, 255, 255, 0.10); }
        """)
        stop = QAction(f"Stop / Cancel ({KILL_HOTKEY.upper()})", menu)
        stop.triggered.connect(lambda checked=False: self.cancel_requested.emit())
        menu.addAction(stop)
        self._wake_action = QAction("Toggle Wake Word", menu)
        self._wake_action.setCheckable(True)
        self._wake_action.triggered.connect(self.wake_word_toggled.emit)
        menu.addAction(self._wake_action)
        type_action = QAction("Ask Mivi... (Double-click)", menu)
        type_action.triggered.connect(lambda checked=False: self._open_command_bar())
        menu.addAction(type_action)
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

    def set_live_mode_enabled(self, enabled: bool) -> None:
        self._drawer_live.blockSignals(True)
        self._drawer_live.setChecked(bool(enabled))
        self._drawer_live.blockSignals(False)

    def set_voice_provider(self, provider: str) -> None:
        order = {"edge_tts": 0, "piper_local": 1, "elevenlabs": 2}
        idx = order.get(str(provider or "edge_tts").strip().lower(), 0)
        self._drawer_voice.blockSignals(True)
        self._drawer_voice.setCurrentIndex(idx)
        self._drawer_voice.blockSignals(False)

    def set_voice_engine(self, elevenlabs: bool) -> None:
        self.set_voice_provider("elevenlabs" if elevenlabs else "edge_tts")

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
            self._result_view.setGeometry(
                20, SHADOW_MARGIN + IDLE_HEIGHT + 5,
                max(1, width - 40), max(1, round(self._header_size[1]) - 62),
            )
        if self._state == "confirm":
            self._confirm_bar.setGeometry(20, SHADOW_MARGIN + 78, max(1, width - 40), 28)
        self._sync_command_input()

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

            if self._state == "command_bar":
                # Clicking the eyes region collapses command_bar cleanly.
                local = self.mapFromGlobal(pos)
                if local.x() >= self.width() - 88:
                    self._close_command_bar()
            elif self._single_click_timer.isActive():
                self._single_click_timer.stop()
                self._pending_click_pos = None
                self._open_command_bar()
            else:
                self._pending_click_pos = pos
                self._single_click_timer.start()
        self._press_pos = self._press_origin = None
        self._dragging = False
        self._last_drag_pos = None
        self._last_drag_dir = 0
        self._shake_reversals.clear()

    def _on_single_click_timeout(self) -> None:
        self._pending_click_pos = None
        if self._state == "command_bar":
            return
        self._set_drawer_open(not self._drawer_open)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._single_click_timer.stop()
            self._pending_click_pos = None
            self._open_command_bar()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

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
        if self._state == "command_bar" and state != "command_bar":
            self._cmd_input.clear()
            self._cmd_input.clearFocus()
            self._cmd_input.hide()
            self._set_focusable(False)
            if not self._drawer_open:
                self._outside_timer.stop()
        if state == "error" and self._state != "error":
            self._error_started = time.monotonic()
        self._state = state
        self._user_text = (user_text or "").strip()
        self._status_text = (status_text or "").strip()
        self._result_view.setVisible(state == "result")
        self._confirm_bar.setVisible(state == "confirm")
        if state == "result":
            self._result_view.setPlainText(self._status_text)
        if hasattr(self, "_listen_btn"):
            is_listen = state == "listening"
            self._listen_btn.set_active(is_listen)
            self._listen_btn.setText("Listening" if is_listen else "Listen")
            self._listen_btn.setFixedWidth(102 if is_listen else 96)
        self._resize_for_state()

        self._blink_timer.stop()
        self._blink_started = None
        self._double_pending = False
        self._second_blink = False
        if state in {"idle", "command_bar"}:
            self._level = 0.0
            self._schedule_blink()
        self._wake_fx()
        self.update()

    def _resize_for_state(self) -> None:
        if self._state == "idle":
            if self._dictating_active:
                header = (176, 68)
            elif self._auto_scroll_active:
                header = (162, IDLE_HEIGHT)
            else:
                header = (IDLE_WIDTH, IDLE_HEIGHT)
        elif self._state == "command_bar":
            header = (COMMAND_BAR_WIDTH, COMMAND_BAR_HEIGHT)
        elif self._state == "listening":
            if self._status_text:
                header = (224, 76)
            else:
                header = (158 if _cfg.SHOW_REC_BADGE else IDLE_WIDTH, IDLE_HEIGHT)
        elif self._state == "result":
            header = (SUBTITLE_WIDTH, 220)
        elif self._state == "confirm":
            header = (SUBTITLE_WIDTH, 118)
        else:
            header = (SUBTITLE_WIDTH, 98 if self._user_text else 76)
        dw, dh = self._drawer_target_size()
        target = (
            max(header[0], dw - 2 * SHADOW_MARGIN) if self._drawer_open else header[0],
            header[1] + DRAWER_GAP + dh - DRAWER_SHADOW_MARGIN + DRAWER_SLIDE_PX if self._drawer_open else header[1],
        )

        self._anim.stop()
        self._from_size = self._size
        self._to_size = tuple(map(float, target))
        self._from_header = self._header_size
        self._to_header = tuple(map(float, header))
        self._from_drawer = self._drawer_amount
        self._to_drawer = 1.0 if self._drawer_open else 0.0
        self._from_bar = self._bar_amount
        self._to_bar = 1.0 if self._state == "command_bar" else 0.0
        if (
            self._from_size != self._to_size
            or self._from_header != self._to_header
            or self._from_bar != self._to_bar
        ):
            self._anim.setDuration(DRAWER_ANIM_MS if (self._from_drawer != self._to_drawer) else (240 if self._state == "command_bar" else 260))
            self._anim.start()
        else:
            self._sync_drawer()
            self._sync_command_input()

    def _schedule_collapse(self, delay_ms: int) -> None:
        self._collapse_timer.start(max(0, delay_ms))

    def _collapse_to_idle(self) -> None:
        self._apply_state("idle", "", "")

    def _on_anim_step(self, value: object) -> None:
        t = float(value)
        self._size = tuple(a + (b - a) * t for a, b in zip(self._from_size, self._to_size))
        self._header_size = tuple(a + (b - a) * t for a, b in zip(self._from_header, self._to_header))
        self._drawer_amount = _lerp(self._from_drawer, self._to_drawer, t)
        self._bar_amount = _lerp(self._from_bar, self._to_bar, t)
        self._apply_geometry()
        self._sync_drawer()
        self._sync_command_input()
        self.update()

    def _schedule_blink(self) -> None:
        if self._double_pending:
            self._double_pending = False
            self._second_blink = True
            self._blink_timer.start(130)
        else:
            self._blink_timer.start(random.randint(3000, 5000))

    def _start_blink(self) -> None:
        if self._state in {"idle", "command_bar"}:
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

    def _update_rec_timer(self) -> None:
        if not self._rec_active or not hasattr(self, "_record_btn"):
            return
        elapsed = max(0, int(time.monotonic() - self._rec_started_at))
        mins, secs = divmod(elapsed, 60)
        self._record_btn.setText(f"{mins:02d}:{secs:02d}")

    def set_dictating_indicator(self, active: bool) -> None:
        """Show/hide a subtle monochrome 'Dictating' indicator on the pill."""
        val = bool(active)
        if self._dictating_active == val:
            return
        self._dictating_active = val
        self._resize_for_state()
        self._wake_fx()
        self.update()

    def set_auto_scroll_indicator(
        self,
        active: bool,
        direction: str = "down",
        speed: int = 2,
        paused: bool = False,
    ) -> None:
        """Show/hide the minimal monochrome auto-scroll badge and contextual Stop Scroll toggle."""
        val = bool(active)
        norm_dir = "up" if str(direction or "down").strip().lower() == "up" else "down"
        norm_speed = max(1, min(5, int(speed)))
        norm_paused = bool(paused)
        changed = (
            self._auto_scroll_active != val
            or self._auto_scroll_dir != norm_dir
            or self._auto_scroll_speed != norm_speed
            or self._auto_scroll_paused != norm_paused
        )
        if not changed:
            return
        self._auto_scroll_active = val
        self._auto_scroll_dir = norm_dir
        self._auto_scroll_speed = norm_speed
        self._auto_scroll_paused = norm_paused
        if hasattr(self, "_stop_scroll_btn") and self._stop_scroll_btn is not None:
            self._stop_scroll_btn.setVisible(val)
        if hasattr(self, "_stop_scroll_gap") and self._stop_scroll_gap is not None:
            self._stop_scroll_gap.setVisible(val)
        self._resize_for_state()
        self._wake_fx()
        self.update()

    def set_recording_indicator(self, active: bool, kind: str = "screen") -> None:
        """Show/hide the subtle breathing crimson dot and live elapsed Record button timer."""
        self._rec_active = bool(active)
        self._rec_kind = str(kind or "screen").strip().lower()
        if hasattr(self, "_record_btn") and self._record_btn is not None:
            if self._rec_active:
                self._rec_started_at = time.monotonic()
                self._record_btn.set_active(True)
                self._record_btn.set_icon_name("stop_square")
                self._record_btn.setText("00:00")
                self._rec_timer.start()
            else:
                self._rec_timer.stop()
                self._rec_started_at = 0.0
                self._record_btn.set_active(False)
                self._record_btn.set_icon_name("record_dot")
                self._record_btn.setText("Record")
        self._wake_fx()
        self.update()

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
        if self._state == "listening" and hasattr(self, "_listen_btn"):
            self._listen_btn.set_pulse_phase((now - self._epoch) * 4.2)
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
            rec_step = int((now - self._epoch) * 3.8 / 0.25) if (self._rec_active or self._dictating_active) else -1
            gaze_changed = (
                abs(self._gaze.x() - prev_gaze.x()) > 0.004
                or abs(self._gaze.y() - prev_gaze.y()) > 0.004
            )
            if breath_step != self._last_breath_step or rec_step != self._last_rec_step or gaze_changed:
                self._last_breath_step = breath_step
                self._last_rec_step = rec_step
                self.update()
            return

        self.update()

    def _eye_center_local(self, left: float, w: float, m: float) -> tuple[float, float]:
        """Compute local eye pair center, gliding smoothly to the right in command_bar mode."""
        center_x = left + w / 2.0
        right_x = left + w - 42.0
        cx = _lerp(center_x, right_x, self._bar_amount)
        cy = m + (_lerp(IDLE_HEIGHT, COMMAND_BAR_HEIGHT, self._bar_amount)) / 2.0
        return cx, cy

    def _update_gaze(self, now: float, dt: float, cursor: QPoint | None = None) -> None:
        if cursor is None:
            cursor = QCursor.pos()
        if self._last_cursor is None or cursor != self._last_cursor:
            self._cursor_still_since = now
            self._idle_glance_until = 0.0
            self._last_cursor = cursor
        m = SHADOW_MARGIN
        w = min(self._header_size[0], self.width() - 2 * m)
        left = (self.width() - w) / 2.0
        lx, ly = self._eye_center_local(left, w, m)
        eye_center = self.mapToGlobal(QPoint(round(lx), round(ly)))
        delta = cursor - eye_center
        distance = math.hypot(delta.x(), delta.y())
        divisor = max(240.0, distance)
        target = QPointF(delta.x() / divisor, delta.y() / divisor)
        if self._state == "command_bar":
            target = target * 0.25
        elif self._state == "idle" and now - self._cursor_still_since > 2.5:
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
        self._gaze = QPointF(
            _lerp(self._gaze.x(), target.x(), alpha),
            _lerp(self._gaze.y(), target.y(), alpha),
        )

    def _update_eye_motion(self, now: float, dt: float) -> None:
        width, height, y = 13.0, 23.0, 0.0
        if now - self._boop_started < BOOP_SECONDS:
            width, height = 16.0, 28.0
        elif self._state == "command_bar":
            width, height = 10.5, 20.0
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

        radius = min(22, h / 2) if self._state == "result" else h / 2
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        # Flat editorial dark-glass fill — no gradients, no neon glows.
        painter.fillPath(path, QColor(12, 13, 16, 244))

        elapsed = time.monotonic() - self._flash_started
        flash = max(0.0, 1 - elapsed / 0.8) * abs(math.sin(elapsed * 18)) if elapsed < 0.8 else 0
        rim = QColor(255, 255, 255, int(24 + 90 * flash))
        rim_width = 1.0
        if self._emotion_draw and self._emotion_blend > 0.01:
            emo_elapsed = time.monotonic() - self._emotion_started
            b = self._emotion_blend
            if self._emotion_draw == "rewarding":
                shimmer = 0.55 + 0.45 * math.sin(emo_elapsed * 5.0)
                tint = QColor(245, 197, 66)
                a = 0.34 * b * shimmer
                rim = QColor(
                    int(_lerp(255, tint.red(), a)),
                    int(_lerp(255, tint.green(), a)),
                    int(_lerp(255, tint.blue(), a)),
                    int(_lerp(24, 92, a)),
                )
            elif self._emotion_draw == "angry":
                a = 0.38 * b
                rim = QColor(224, 79, 79, int(_lerp(24, 110, a)))
            elif self._emotion_draw == "stressed":
                a = 0.30 * b
                rim = QColor(245, 158, 11, int(_lerp(24, 96, a)))
            elif self._emotion_draw == "excited":
                pulse = 0.5 + 0.5 * math.sin(emo_elapsed * 12.0)
                rim = QColor(255, 255, 255, int(24 + 44 * b * pulse))

        painter.setPen(QPen(rim, rim_width))
        painter.drawPath(path)
        painter.setClipPath(path)

        # Subtle vertical hairline separating input field and eyes in command_bar mode.
        if self._bar_amount > 0.45:
            sep_x = left + w - 76.0
            sep_alpha = int(22 * _clamp((self._bar_amount - 0.45) / 0.55, 0.0, 1.0))
            painter.setPen(QPen(QColor(255, 255, 255, sep_alpha), 1))
            painter.drawLine(QPointF(sep_x, m + 13), QPointF(sep_x, m + h - 13))

        cx, cy = self._eye_center_local(left, w, m)
        self._draw_eyes(painter, cx, cy)

        # Subtle breathing crimson dot near the left edge during screen/memo recording.
        if self._rec_active:
            pulse = 0.5 + 0.5 * math.sin((time.monotonic() - self._epoch) * 3.8)
            dot_alpha = int(145 + 110 * pulse)
            rec_x = left + 16.0
            rec_y = m + (13.0 if self._status_text else h / 2.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(229, 72, 77, dot_alpha))
            painter.drawEllipse(QPointF(rec_x, rec_y), 3.0, 3.0)

        # Minimal flat recording dot (and optional REC badge controlled by config.SHOW_REC_BADGE).
        if self._state == "listening":
            dot_x = left + w - (42.0 if _cfg.SHOW_REC_BADGE else 18.0)
            dot_y = m + (13.0 if self._status_text else h / 2.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#e5484d"))
            painter.drawEllipse(QPointF(dot_x, dot_y), 3.2, 3.2)
            if _cfg.SHOW_REC_BADGE:
                rec_font = QFont("Segoe UI", 6, QFont.Weight.Bold)
                painter.setFont(rec_font)
                painter.setPen(QColor("#e5484d"))
                painter.drawText(
                    QRectF(dot_x + 6.0, dot_y - 7.0, 28.0, 14.0),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    "REC",
                )

        # Subtle monochrome "Dictating" label when continuous dictation is active.
        if self._dictating_active and self._state == "idle" and h > IDLE_HEIGHT:
            dict_font = QFont("Segoe UI", 8, QFont.Weight.Medium)
            painter.setFont(dict_font)
            fm = QFontMetrics(dict_font)
            text = "Dictating"
            tw = fm.horizontalAdvance(text)
            total_w = 10.0 + tw
            sx = left + (w - total_w) / 2.0
            sy = m + 46.0
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(235, 237, 240, 210))
            painter.drawEllipse(QPointF(sx + 2.5, sy + 7.5), 2.5, 2.5)
            painter.setPen(QColor(218, 221, 226, 230))
            painter.drawText(
                QRectF(sx + 9.0, sy, tw + 2.0, 15.0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                text,
            )

        # Minimal monochrome auto-scroll badge (e.g. ↓2 / ↑3 / ‖2), zero neon glow.
        if self._auto_scroll_active and self._state not in {"listening", "command_bar"}:
            glyph = "‖" if self._auto_scroll_paused else ("↑" if self._auto_scroll_dir == "up" else "↓")
            badge_text = f"{glyph}{self._auto_scroll_speed}"
            badge_font = QFont("Segoe UI", 8, QFont.Weight.Medium)
            painter.setFont(badge_font)
            fm = QFontMetrics(badge_font)
            bw = max(24.0, float(fm.horizontalAdvance(badge_text)) + 10.0)
            bh = 18.0
            bx = left + w - bw - 10.0
            by = m + (10.0 if self._status_text else (h - bh) / 2.0)
            painter.setPen(QPen(QColor(255, 255, 255, 24), 1.0))
            painter.setBrush(QColor(255, 255, 255, 18))
            painter.drawRoundedRect(QRectF(bx, by, bw, bh), bh / 2.0, bh / 2.0)
            painter.setPen(QColor(229, 231, 235, 235))
            painter.drawText(
                QRectF(bx, by, bw, bh),
                Qt.AlignmentFlag.AlignCenter,
                badge_text,
            )

        if self._state not in {"idle", "command_bar"} or h > COMMAND_BAR_HEIGHT:
            opacity = max(0.0, min(1.0, (h - IDLE_HEIGHT) / 24))
            if opacity > 0.01 and self._state != "result" and self._status_text:
                painter.setOpacity(opacity)
                if self._user_text:
                    self._draw_line(
                        painter, self._user_text, self._user_font, QColor(161, 161, 173),
                        left + 22, m + 48, w - 44, 19,
                    )
                    status_y = m + 68
                else:
                    status_y = m + 48
                self._draw_line(
                    painter, self._status_text, self._status_font, QColor("#f5f5f7"),
                    left + 22, status_y, w - 44, 22,
                )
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
        sep = _lerp(15.0, 12.0, self._bar_amount)
        gaze_scale = _lerp(1.0, 0.5, self._bar_amount)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#f5f5f7"))
        for index, offset in enumerate((-sep, sep)):
            height = self._eye_height
            if self._blink_started is not None and now - self._boop_started >= BOOP_SECONDS:
                delay = 0.065 * index if self._blink_kind == "asymmetric" else 0
                t = _clamp((now - self._blink_started - delay) / 0.22, 0, 1)
                height *= 1 - 0.94 * math.sin(math.pi * t) ** 2
            x = cx + offset + _clamp(self._gaze.x(), -1, 1) * 6 * gaze_scale
            y = cy + self._eye_y + _clamp(self._gaze.y(), -1, 1) * 4 * gaze_scale
            eye = QRectF(x - width / 2, y - height / 2, width, height)
            radius = min(width, height) / 2
            painter.drawRoundedRect(eye, radius, radius)

    def _draw_emotion_eyes(
        self, painter: QPainter, cx: float, cy: float, now: float, emo: str, blend: float
    ) -> None:
        elapsed = max(0.0, now - self._emotion_started)
        sep = _lerp(15.0, 12.0, self._bar_amount)
        gaze_scale = _lerp(1.0, 0.5, self._bar_amount)
        base_gaze_x = _clamp(self._gaze.x(), -1, 1) * 6 * gaze_scale
        base_gaze_y = _clamp(self._gaze.y(), -1, 1) * 4 * gaze_scale
        bg_cut = QColor(12, 13, 16, 255)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        def draw_stroke_eye(path: QPainterPath, stroke_width: float) -> None:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(
                    QColor("#f5f5f7"),
                    stroke_width,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            painter.drawPath(path)

        if emo == "squinch":
            squeeze = 1.0 - 0.22 * math.exp(-elapsed * 8.0) * math.cos(elapsed * 26.0)
            for index, offset in enumerate((-sep, sep)):
                ex = cx + offset + base_gaze_x * 0.25
                ey = cy + self._eye_y + base_gaze_y * 0.2
                s = 6.5 * blend * squeeze
                sign = 1.0 if index == 0 else -1.0
                chevron = QPainterPath()
                chevron.moveTo(ex - sign * s, ey - s * 0.78)
                chevron.lineTo(ex + sign * s, ey)
                chevron.lineTo(ex - sign * s, ey + s * 0.78)
                draw_stroke_eye(chevron, 3.6)
            painter.restore()
            return

        if emo in {"happy", "rewarding"}:
            lift = math.sin(elapsed * 5.0) * -2.2 * blend
            for offset in (-sep, sep):
                ex = cx + offset + base_gaze_x * 0.35
                ey = cy + self._eye_y + lift + base_gaze_y * 0.25 + 2.0
                w = 14.0 * blend + 2.0
                h = 10.0 * blend + 1.0
                arc = QPainterPath()
                arc.moveTo(ex - w / 2, ey + h * 0.15)
                arc.quadTo(ex, ey - h, ex + w / 2, ey + h * 0.15)
                draw_stroke_eye(arc, 3.8)
            painter.restore()
            return

        eye_offsets = (-sep, sep)
        shake_x = 0.0
        shake_y = 0.0
        alpha_mult = 1.0
        width_mults = [1.0, 1.0]
        height_mults = [1.0, 1.0]
        y_shifts = [0.0, 0.0]

        if emo == "excited":
            width_mults = [1.0 + 0.22 * blend, 1.0 + 0.22 * blend]
            height_mults = [1.0 + 0.16 * blend, 1.0 + 0.16 * blend]
            hop = abs(math.sin(elapsed * 12.0)) * -4.0 * math.exp(-elapsed * 1.4)
            shake_y = hop * blend
        elif emo == "angry":
            shake_x = math.sin(elapsed * 46.0) * 2.4 * math.exp(-elapsed * 2.2) * blend
            width_mults = [1.0 + 0.08 * blend, 1.0 + 0.08 * blend]
            height_mults = [1.0 - 0.12 * blend, 1.0 - 0.12 * blend]
        elif emo == "scared":
            eye_offsets = (-_lerp(sep, sep * 0.75, blend), _lerp(sep, sep * 0.75, blend))
            width_mults = [1.0 + 0.18 * blend, 1.0 + 0.18 * blend]
            height_mults = [1.0 + 0.28 * blend, 1.0 + 0.28 * blend]
            shake_x = math.sin(elapsed * 65.0) * 1.1 * blend
            shake_y = math.cos(elapsed * 77.0) * 0.8 * blend
        elif emo == "stressed":
            width_mults = [1.0 - 0.18 * blend, 1.0 - 0.18 * blend]
            height_mults = [1.0 - 0.28 * blend, 1.0 - 0.28 * blend]
            shake_x = (math.sin(elapsed * 14.0) * 4.8 + math.sin(elapsed * 53.0) * 0.6) * blend
            shake_y = math.cos(elapsed * 47.0) * 0.5 * blend
        elif emo == "flicker":
            frame = int(elapsed / 0.06)
            pattern = (0.15, 0.92, 0.12, 0.85, 0.25, 1.0)
            factor = pattern[frame] if frame < len(pattern) else 1.0
            alpha_mult = _lerp(1.0, factor, blend)
            h_factor = _lerp(1.0, 0.28 if factor < 0.4 else 1.0, blend)
            height_mults = [h_factor, h_factor]
            shake_x = ((1.6 if frame % 2 else -1.6) if frame < 5 else 0.0) * blend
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
            eye = QRectF(x - w / 2, y - h / 2, w, h)
            painter.setBrush(QColor(245, 245, 247, int(255 * alpha_mult)))
            radius = min(w, h) / 2
            painter.drawRoundedRect(eye, radius, radius)

            if emo == "angry":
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
                painter.setBrush(bg_cut)
                painter.drawPath(cut)
            elif emo == "sleepy":
                lid = QPainterPath()
                lid_y = eye.top() + h * min(0.72, lid_drop)
                lid.moveTo(eye.left() - 2, eye.top() - 2)
                lid.lineTo(eye.right() + 2, eye.top() - 2)
                lid.lineTo(eye.right() + 2, lid_y)
                lid.quadTo(x, lid_y + 1.8 * blend, eye.left() - 2, lid_y)
                lid.closeSubpath()
                painter.setBrush(bg_cut)
                painter.drawPath(lid)

        painter.restore()

    def nativeEvent(self, eventType, message):  # noqa: N802
        if sys.platform == "win32" and eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                if message is not None:
                    addr = int(message)
                    if addr:
                        msg = wintypes.MSG.from_address(addr)
                        if msg.message == 0x0312:  # WM_HOTKEY
                            self.hotkey_triggered.emit(int(msg.wParam))
                            return True, 0
            except Exception:
                pass
        try:
            ret = super().nativeEvent(eventType, message)
            if isinstance(ret, tuple) and len(ret) == 2:
                handled, result = ret
                # PyQt6 6.12.2 / Qt 6.12.0 returns (False, None); returning None for qintptr crashes SIP.
                return bool(handled), (0 if result is None else int(result))
        except Exception:
            pass
        return False, 0
