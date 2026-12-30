"""Click-through, non-activating PyQt6 Show Numbers overlay with DPI-aware multi-monitor mapping.

All QWidget creation, show, hide, update, and watcher timer operations execute
strictly on the main Qt GUI thread via Qt signals.
"""

from __future__ import annotations

import ctypes
import os
import threading
from typing import Any

from PyQt6.QtCore import QObject, QRect, QRectF, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QWidget

from logger_setup import get_logger

log = get_logger("overlay")

DEFAULT_OVERLAY_LIMIT = 40
DEFAULT_WALK_TIMEOUT_SECONDS = 1.5

_state_lock = threading.Lock()
_overlay_visible = False
_overlay_hwnd = 0
_overlay_entries: dict[int, dict[str, Any]] = {}


def is_overlay_visible() -> bool:
    """Thread-safe visibility check (safe to call from fast_router / worker threads)."""
    with _state_lock:
        return _overlay_visible


def get_overlay_entry(index: int) -> dict[str, Any] | None:
    """Return a copy of numbered element ``index`` if the overlay is active."""
    with _state_lock:
        if not _overlay_visible:
            return None
        entry = _overlay_entries.get(int(index))
        return dict(entry) if entry is not None else None


def _set_overlay_state(visible: bool, hwnd: int = 0, entries: list[dict[str, Any]] | None = None) -> None:
    global _overlay_visible, _overlay_hwnd
    with _state_lock:
        _overlay_visible = bool(visible)
        _overlay_hwnd = int(hwnd or 0) if visible else 0
        _overlay_entries.clear()
        if visible and entries:
            for item in entries:
                idx = int(item.get("index") or 0)
                if idx > 0:
                    _overlay_entries[idx] = dict(item)


def physical_to_logical_point(
    px: float,
    py: float,
    monitors: list[dict[str, Any]],
) -> tuple[float, float]:
    """Map a physical Win32 screen point to PyQt6 logical coordinates across DPI/monitors.

    Each monitor entry expects ``phys_rect=(left, top, right, bottom)``,
    ``log_origin=(lx, ly)``, and ``dpr=float``.
    """
    chosen = None
    for mon in monitors:
        pl, pt, pr, pb = mon["phys_rect"]
        if pl <= px < pr and pt <= py < pb:
            chosen = mon
            break
    if chosen is None and monitors:
        # Clamp to nearest monitor if element slightly overhangs a monitor edge.
        chosen = min(
            monitors,
            key=lambda m: (
                max(m["phys_rect"][0] - px, 0.0, px - m["phys_rect"][2])
                + max(m["phys_rect"][1] - py, 0.0, py - m["phys_rect"][3])
            ),
        )
    if chosen is None:
        return float(px), float(py)
    pl, pt, _pr, _pb = chosen["phys_rect"]
    lx, ly = chosen["log_origin"]
    dpr = max(0.5, float(chosen.get("dpr") or 1.0))
    return lx + (px - pl) / dpr, ly + (py - pt) / dpr


def _query_qt_monitors() -> list[dict[str, Any]]:
    """Collect physical/logical monitor bounds from PyQt6 (paired with Win32 when available)."""
    screens = QApplication.screens()
    win_monitors: dict[str, tuple[int, int, int, int]] = {}
    if os.name == "nt":
        try:
            import win32api

            for hmon, _hdc, _rc in win32api.EnumDisplayMonitors():
                info = win32api.GetMonitorInfo(hmon)
                dev = str(info.get("Device") or "").strip().lower()
                rc = info.get("Monitor")
                if dev and rc:
                    win_monitors[dev] = (int(rc[0]), int(rc[1]), int(rc[2]), int(rc[3]))
        except Exception:
            pass

    result: list[dict[str, Any]] = []
    for screen in screens:
        geo = screen.geometry()
        dpr = float(screen.devicePixelRatio() or 1.0)
        dev_key = str(screen.name() or "").strip().lower()
        phys_rect = win_monitors.get(dev_key)
        if phys_rect is None:
            phys_rect = (
                int(round(geo.x() * dpr)),
                int(round(geo.y() * dpr)),
                int(round((geo.x() + geo.width()) * dpr)),
                int(round((geo.y() + geo.height()) * dpr)),
            )
        result.append({
            "phys_rect": phys_rect,
            "log_origin": (float(geo.x()), float(geo.y())),
            "dpr": dpr,
        })
    return result


def compute_badge_entries(
    elements: list[dict[str, Any]],
    monitors: list[dict[str, Any]] | None = None,
    limit: int = DEFAULT_OVERLAY_LIMIT,
) -> list[dict[str, Any]]:
    """Build numbered badge metadata (1..N) with logical coordinates for display."""
    mon_list = monitors if monitors is not None else _query_qt_monitors()
    entries: list[dict[str, Any]] = []
    for raw in (elements or [])[: max(1, int(limit))]:
        rect = raw.get("rect")
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            continue
        left, top, right, bottom = (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
        if right <= left or bottom <= top:
            continue
        lx, ly = physical_to_logical_point(left, top, mon_list)
        lrx, lry = physical_to_logical_point(right, bottom, mon_list)
        entries.append({
            "index": len(entries) + 1,
            "name": str(raw.get("name") or "").strip(),
            "automation_id": str(raw.get("automation_id") or "").strip(),
            "control_type": str(raw.get("control_type") or "").strip(),
            "rect": [left, top, right, bottom],
            "log_pos": (float(lx), float(ly)),
            "log_rect": (float(lx), float(ly), float(lrx), float(lry)),
        })
    return entries


def apply_click_through_exstyle(hwnd: int) -> bool:
    """Apply Win32 WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE to an overlay HWND."""
    if os.name != "nt" or not hwnd:
        return False
    GWL_EXSTYLE = -20
    WS_EX_LAYERED = 0x00080000
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_NOACTIVATE = 0x08000000
    flags = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
    try:
        user32 = ctypes.windll.user32
        get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        get_long.argtypes = (ctypes.c_void_p, ctypes.c_int)
        get_long.restype = ctypes.c_ssize_t
        set_long.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t)
        set_long.restype = ctypes.c_ssize_t
        cur = int(get_long(ctypes.c_void_p(int(hwnd)), GWL_EXSTYLE))
        set_long(ctypes.c_void_p(int(hwnd)), GWL_EXSTYLE, cur | flags)
        return True
    except Exception as exc:
        log.debug("[OVERLAY] Failed to set click-through exstyle: %s", exc)
        return False


class NumberOverlayWidget(QWidget):
    """Frameless, transparent, click-through PyQt6 widget painting numbered monochrome badges."""

    def __init__(self) -> None:
        super().__init__()
        self._entries: list[dict[str, Any]] = []
        self._badge_font = QFont("Segoe UI", 8, QFont.Weight.DemiBold)
        self.setWindowTitle("Mivi Numbers Overlay")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        try:
            apply_click_through_exstyle(int(self.winId()))
        except Exception:
            pass

    def show_badges(self, entries: list[dict[str, Any]]) -> None:
        self._entries = list(entries)
        if not self._entries:
            self.hide()
            return
        min_x = min(e["log_pos"][0] for e in self._entries) - 8
        min_y = min(e["log_pos"][1] for e in self._entries) - 8
        max_x = max(e["log_rect"][2] for e in self._entries) + 34
        max_y = max(e["log_rect"][3] for e in self._entries) + 28
        bounds = QRect(
            int(round(min_x)),
            int(round(min_y)),
            max(40, int(round(max_x - min_x))),
            max(30, int(round(max_y - min_y))),
        )
        self.setGeometry(bounds)
        self.show()
        self.raise_()
        try:
            apply_click_through_exstyle(int(self.winId()))
        except Exception:
            pass
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        if not self._entries:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        painter.setFont(self._badge_font)
        fm = QFontMetrics(self._badge_font)
        origin_x = float(self.x())
        origin_y = float(self.y())

        for entry in self._entries:
            label = str(entry["index"])
            tw = fm.horizontalAdvance(label)
            bw = max(18.0, float(tw + 10))
            bh = 18.0
            bx = max(1.0, min(self.width() - bw - 1.0, entry["log_pos"][0] - origin_x))
            by = max(1.0, min(self.height() - bh - 1.0, entry["log_pos"][1] - origin_y))
            rect = QRectF(bx, by, bw, bh)
            painter.setBrush(QColor(12, 13, 16, 232))
            painter.setPen(QPen(QColor(255, 255, 255, 92), 1.0))
            painter.drawRoundedRect(rect, 6.0, 6.0)
            painter.setPen(QColor("#F5F5F7"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)
        painter.end()


class NumberOverlayController(QObject):
    """Thread-safe signal bridge ensuring all overlay Qt calls stay on the GUI thread."""

    show_requested = pyqtSignal(int, object)
    hide_requested = pyqtSignal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._widget: NumberOverlayWidget | None = None
        self._target_hwnd = 0
        self._target_rect: tuple[int, int, int, int] | None = None
        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(120)
        self._watch_timer.timeout.connect(self._check_window_and_escape)
        self.show_requested.connect(self._show_on_gui)
        self.hide_requested.connect(self._hide_on_gui)

    def request_show(self, hwnd: int, elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Thread-safe entry point callable from voice worker threads."""
        entries = compute_badge_entries(elements, limit=DEFAULT_OVERLAY_LIMIT)
        if not entries:
            self.request_hide()
            return []
        _set_overlay_state(True, hwnd=hwnd, entries=entries)
        self.show_requested.emit(int(hwnd or 0), entries)
        return entries

    def request_hide(self) -> None:
        """Thread-safe hide entry point callable from any thread."""
        _set_overlay_state(False)
        self.hide_requested.emit()

    def get_entry(self, index: int) -> dict[str, Any] | None:
        return get_overlay_entry(index)

    def is_visible(self) -> bool:
        return is_overlay_visible()

    def _snapshot_window_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        if os.name != "nt" or not hwnd:
            return None
        try:
            import win32gui

            rc = win32gui.GetWindowRect(int(hwnd))
            return (int(rc[0]), int(rc[1]), int(rc[2]), int(rc[3]))
        except Exception:
            return None

    @pyqtSlot(int, object)
    def _show_on_gui(self, hwnd: int, entries: object) -> None:
        items = list(entries) if isinstance(entries, (list, tuple)) else []
        if not items:
            self._hide_on_gui()
            return
        if self._widget is None:
            self._widget = NumberOverlayWidget()
        self._target_hwnd = int(hwnd or 0)
        self._target_rect = self._snapshot_window_rect(self._target_hwnd)
        self._widget.show_badges(items)
        self._watch_timer.start()
        log.info("[OVERLAY] Showing %d numbered badge(s) for hwnd=%s", len(items), self._target_hwnd)

    @pyqtSlot()
    def _hide_on_gui(self) -> None:
        self._watch_timer.stop()
        self._target_hwnd = 0
        self._target_rect = None
        _set_overlay_state(False)
        if self._widget is not None:
            self._widget.hide()

    def _check_window_and_escape(self) -> None:
        if not is_overlay_visible():
            self._hide_on_gui()
            return
        if os.name != "nt":
            return
        try:
            if ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000:
                log.info("[OVERLAY] Esc pressed -> hiding numbers overlay.")
                self._hide_on_gui()
                return
        except Exception:
            pass
        if not self._target_hwnd:
            return
        try:
            import win32gui
            import win32process

            fg = int(win32gui.GetForegroundWindow() or 0)
            if fg and fg != self._target_hwnd:
                _tid, fg_pid = win32process.GetWindowThreadProcessId(fg)
                if int(fg_pid or 0) != os.getpid():
                    log.info("[OVERLAY] Target window lost focus -> hiding numbers overlay.")
                    self._hide_on_gui()
                    return
            cur_rect = self._snapshot_window_rect(self._target_hwnd)
            if self._target_rect is not None and cur_rect != self._target_rect:
                log.info("[OVERLAY] Target window moved/resized -> hiding numbers overlay.")
                self._hide_on_gui()
                return
        except Exception:
            self._hide_on_gui()
