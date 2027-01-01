"""Click-through, non-activating PyQt6 Show Numbers overlay with DPI-aware multi-monitor mapping.

All QWidget creation, show, hide, update, and watcher timer operations execute
strictly on the main Qt GUI thread via Qt signals.
"""

from __future__ import annotations

import ctypes
import math
import os
import threading
from typing import Any, Callable

from PyQt6.QtCore import QObject, QRect, QRectF, Qt, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QWidget

from mivi.core.logger_setup import get_logger

log = get_logger("overlay")

DEFAULT_OVERLAY_LIMIT = 40
DEFAULT_WALK_TIMEOUT_SECONDS = 1.5
MIN_BADGE_W = 24.0
MIN_BADGE_H = 20.0
EDGE_PAD = 4.0
MIN_BADGE_SEPARATION_PX = 18.0

_state_lock = threading.Lock()
_overlay_visible = False
_overlay_mode = ""
_overlay_hwnd = 0
_overlay_tab_id: int | None = None
_overlay_entries: dict[int, dict[str, Any]] = {}


def is_overlay_visible() -> bool:
    """Thread-safe visibility check covering both native PyQt6 and Chrome DOM overlays."""
    with _state_lock:
        return _overlay_visible


def get_overlay_mode() -> str:
    """Return 'native', 'dom', or '' when hidden."""
    with _state_lock:
        return _overlay_mode if _overlay_visible else ""


def get_overlay_entry(index: int) -> dict[str, Any] | None:
    """Return a copy of numbered element ``index`` if the overlay is active."""
    with _state_lock:
        if not _overlay_visible:
            return None
        entry = _overlay_entries.get(int(index))
        return dict(entry) if entry is not None else None


def _set_overlay_state(
    visible: bool,
    hwnd: int = 0,
    entries: list[dict[str, Any]] | None = None,
    *,
    mode: str = "native",
    tab_id: int | None = None,
) -> tuple[str, int | None]:
    """Update shared overlay state and return previous (mode, tab_id)."""
    global _overlay_visible, _overlay_mode, _overlay_hwnd, _overlay_tab_id
    with _state_lock:
        prev = (_overlay_mode if _overlay_visible else "", _overlay_tab_id)
        _overlay_visible = bool(visible)
        _overlay_mode = str(mode or "native") if visible else ""
        _overlay_hwnd = int(hwnd or 0) if visible else 0
        _overlay_tab_id = int(tab_id) if (visible and tab_id is not None) else None
        _overlay_entries.clear()
        if visible and entries:
            for item in entries:
                idx = int(item.get("index") or 0)
                if idx > 0:
                    _overlay_entries[idx] = dict(item)
        return prev


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(float(value), max(low, float(high))))


def _select_monitor_for_point(px: float, py: float, monitors: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not monitors:
        return None
    for mon in monitors:
        pl, pt, pr, pb = mon["phys_rect"]
        if pl <= px < pr and pt <= py < pb:
            return mon
    return min(
        monitors,
        key=lambda m: (
            max(m["phys_rect"][0] - px, 0.0, px - m["phys_rect"][2])
            + max(m["phys_rect"][1] - py, 0.0, py - m["phys_rect"][3])
        ),
    )


def physical_to_logical_point(
    px: float,
    py: float,
    monitors: list[dict[str, Any]],
) -> tuple[float, float]:
    """Map a physical Win32 screen point to PyQt6 logical coordinates across DPI/monitors.

    Each monitor entry expects ``phys_rect=(left, top, right, bottom)``,
    ``log_origin=(lx, ly)``, and ``dpr=float`` (plus optional ``log_size=(lw, lh)``).
    """
    chosen = _select_monitor_for_point(px, py, monitors)
    if chosen is None:
        return float(px), float(py)
    pl, pt, _pr, _pb = chosen["phys_rect"]
    lx, ly = chosen["log_origin"]
    dpr = max(0.5, float(chosen.get("dpr") or 1.0))
    return lx + (px - pl) / dpr, ly + (py - pt) / dpr


def _monitor_logical_geom(mon: dict[str, Any]) -> tuple[float, float, float, float]:
    lx, ly = mon["log_origin"]
    dpr = max(0.5, float(mon.get("dpr") or 1.0))
    if "log_size" in mon and mon["log_size"] is not None:
        lw, lh = mon["log_size"]
        return float(lx), float(ly), max(1.0, float(lw)), max(1.0, float(lh))
    pl, pt, pr, pb = mon["phys_rect"]
    return float(lx), float(ly), max(1.0, (pr - pl) / dpr), max(1.0, (pb - pt) / dpr)


def _query_qt_monitors() -> list[dict[str, Any]]:
    """Collect physical/logical monitor bounds from PyQt6 paired with Win32 monitor rects."""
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
            "name": str(screen.name() or ""),
            "phys_rect": phys_rect,
            "log_origin": (float(geo.x()), float(geo.y())),
            "log_size": (float(geo.width()), float(geo.height())),
            "dpr": dpr,
            "screen": screen,
        })
    return result


def compute_overlay_layout(
    elements: list[dict[str, Any]],
    monitors: list[dict[str, Any]] | None = None,
    *,
    target_window_rect: tuple[int, int, int, int] | None = None,
    limit: int = DEFAULT_OVERLAY_LIMIT,
) -> tuple[tuple[int, int, int, int], float, list[dict[str, Any]], Any]:
    """Compute target monitor logical overlay geometry and clamped overlay-local badge positions.

    Returns ``(overlay_geom, dpr, entries, qt_screen)`` where ``overlay_geom=(x, y, w, h)``.
    """
    mon_list = monitors if monitors is not None else _query_qt_monitors()
    chosen_mon: dict[str, Any] | None = None

    if target_window_rect is not None:
        wl, wt, wr, wb = target_window_rect
        chosen_mon = _select_monitor_for_point((wl + wr) / 2.0, (wt + wb) / 2.0, mon_list)

    valid_raw: list[tuple[dict[str, Any], tuple[int, int, int, int]]] = []
    for raw in (elements or [])[: max(1, int(limit))]:
        rect = raw.get("rect")
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            continue
        left, top, right, bottom = (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
        if right <= left or bottom <= top:
            continue
        valid_raw.append((raw, (left, top, right, bottom)))

    if chosen_mon is None and valid_raw:
        _r, (fl, ft, fr, fb) = valid_raw[0]
        chosen_mon = _select_monitor_for_point((fl + fr) / 2.0, (ft + fb) / 2.0, mon_list)
    if chosen_mon is None and mon_list:
        chosen_mon = mon_list[0]

    if chosen_mon is not None:
        ox, oy, ow, oh = _monitor_logical_geom(chosen_mon)
        dpr = max(0.5, float(chosen_mon.get("dpr") or 1.0))
        qt_screen = chosen_mon.get("screen")
    elif valid_raw:
        ox = float(min(r[0] for _raw, r in valid_raw))
        oy = float(min(r[1] for _raw, r in valid_raw))
        ow = max(64.0, float(max(r[2] for _raw, r in valid_raw)) - ox)
        oh = max(48.0, float(max(r[3] for _raw, r in valid_raw)) - oy)
        dpr = 1.0
        qt_screen = None
    else:
        return (0, 0, 0, 0), 1.0, [], None

    overlay_geom = (int(round(ox)), int(round(oy)), max(1, int(round(ow))), max(1, int(round(oh))))
    gx, gy, gw, gh = overlay_geom

    entries: list[dict[str, Any]] = []
    placed_points: list[tuple[float, float]] = []
    for raw, (left, top, right, bottom) in valid_raw:
        lx, ly = physical_to_logical_point(left, top, mon_list)
        lrx, lry = physical_to_logical_point(right, bottom, mon_list)
        next_idx = len(entries) + 1
        est_bw = max(MIN_BADGE_W, 12.0 + 7.5 * len(str(next_idx)))
        local_x = _clamp(lx - gx, EDGE_PAD, gw - est_bw - EDGE_PAD)
        local_y = _clamp(ly - gy, EDGE_PAD, gh - MIN_BADGE_H - EDGE_PAD)
        # Final 18px spatial collision filter so two badges never stack on top of each other.
        if any(math.hypot(local_x - px, local_y - py) < MIN_BADGE_SEPARATION_PX for px, py in placed_points):
            continue
        placed_points.append((local_x, local_y))
        entries.append({
            "index": next_idx,
            "name": str(raw.get("name") or "").strip(),
            "automation_id": str(raw.get("automation_id") or "").strip(),
            "control_type": str(raw.get("control_type") or "").strip(),
            "rect": [left, top, right, bottom],
            "log_pos": (float(lx), float(ly)),
            "log_rect": (float(lx), float(ly), float(lrx), float(lry)),
            "local_pos": (float(local_x), float(local_y)),
        })
    return overlay_geom, dpr, entries, qt_screen


def compute_badge_entries(
    elements: list[dict[str, Any]],
    monitors: list[dict[str, Any]] | None = None,
    limit: int = DEFAULT_OVERLAY_LIMIT,
) -> list[dict[str, Any]]:
    """Backwards-compatible wrapper returning numbered badge entries with local/logical coords."""
    _geom, _dpr, entries, _screen = compute_overlay_layout(
        elements, monitors=monitors, limit=limit
    )
    return entries


def apply_click_through_exstyle(hwnd: int) -> bool:
    """Preserve Qt's existing GWL_EXSTYLE bits and only ensure click-through/no-activate/tool bits.

    Never manually force WS_EX_LAYERED or alter alpha on a WA_TranslucentBackground Qt window.
    """
    if os.name != "nt" or not hwnd:
        return False
    GWL_EXSTYLE = -20
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_NOACTIVATE = 0x08000000
    add_bits = WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
    try:
        user32 = ctypes.windll.user32
        get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        get_long.argtypes = (ctypes.c_void_p, ctypes.c_int)
        get_long.restype = ctypes.c_ssize_t
        set_long.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t)
        set_long.restype = ctypes.c_ssize_t
        cur = int(get_long(ctypes.c_void_p(int(hwnd)), GWL_EXSTYLE))
        set_long(ctypes.c_void_p(int(hwnd)), GWL_EXSTYLE, cur | add_bits)
        return True
    except Exception as exc:
        log.debug("[OVERLAY] Failed to set click-through exstyle: %s", exc)
        return False


def enforce_topmost_no_activate(hwnd: int) -> bool:
    """Place the overlay HWND explicitly at HWND_TOPMOST without stealing foreground focus."""
    if os.name != "nt" or not hwnd:
        return False
    try:
        import win32con
        import win32gui

        win32gui.SetWindowPos(
            int(hwnd),
            win32con.HWND_TOPMOST,
            0,
            0,
            0,
            0,
            win32con.SWP_NOMOVE
            | win32con.SWP_NOSIZE
            | win32con.SWP_NOACTIVATE
            | win32con.SWP_SHOWWINDOW,
        )
        return True
    except Exception as exc:
        log.debug("[OVERLAY] SetWindowPos HWND_TOPMOST failed: %s", exc)
        return False


class NumberOverlayWidget(QWidget):
    """Frameless, transparent, click-through PyQt6 widget painting high-contrast badges."""

    def __init__(self) -> None:
        super().__init__()
        self._entries: list[dict[str, Any]] = []
        self._badge_font = QFont("Segoe UI", 9, QFont.Weight.Bold)
        self.setWindowTitle("Mivi Numbers Overlay")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        try:
            hwnd = int(self.winId())
            apply_click_through_exstyle(hwnd)
            enforce_topmost_no_activate(hwnd)
        except Exception:
            pass

    def show_badges(
        self,
        entries: list[dict[str, Any]],
        overlay_geom: tuple[int, int, int, int],
        qt_screen: Any = None,
    ) -> QRect:
        self._entries = list(entries)
        if not self._entries:
            self.hide()
            return QRect()
        ox, oy, ow, oh = overlay_geom
        bounds = QRect(int(ox), int(oy), max(1, int(ow)), max(1, int(oh)))
        if qt_screen is not None and hasattr(self, "windowHandle"):
            try:
                if self.windowHandle() is not None:
                    self.windowHandle().setScreen(qt_screen)
            except Exception:
                pass
        self.setGeometry(bounds)
        self.show()
        try:
            hwnd = int(self.winId())
            apply_click_through_exstyle(hwnd)
            enforce_topmost_no_activate(hwnd)
        except Exception:
            pass
        self.repaint()
        return self.geometry()

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        painter = QPainter(self)
        # Clear translucent backing cleanly before drawing badges with SourceOver.
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        if not self._entries:
            painter.end()
            return

        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        painter.setFont(self._badge_font)
        fm = QFontMetrics(self._badge_font)
        w = float(max(1, self.width()))
        h = float(max(1, self.height()))

        drawn_points: list[tuple[float, float]] = []
        for entry in self._entries:
            label = str(entry["index"])
            tw = fm.horizontalAdvance(label)
            bw = max(MIN_BADGE_W, float(tw + 12))
            bh = MIN_BADGE_H
            raw_x, raw_y = entry["local_pos"]
            bx = _clamp(raw_x, EDGE_PAD, w - bw - EDGE_PAD)
            by = _clamp(raw_y, EDGE_PAD, h - bh - EDGE_PAD)
            if any(math.hypot(bx - px, by - py) < MIN_BADGE_SEPARATION_PX for px, py in drawn_points):
                continue
            drawn_points.append((bx, by))
            rect = QRectF(bx, by, bw, bh)
            painter.setBrush(QColor(13, 14, 18, 235))  # #0D0E12 @ 235 alpha
            painter.setPen(QPen(QColor("#F5F7FA"), 1.5))
            painter.drawRoundedRect(rect, 6.0, 6.0)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, label)
        painter.end()


class NumberOverlayController(QObject):
    """Thread-safe signal bridge ensuring all overlay Qt calls stay on the GUI thread."""

    show_requested = pyqtSignal(int, object)
    watch_dom_requested = pyqtSignal(int)
    hide_requested = pyqtSignal()

    def __init__(
        self,
        parent: QObject | None = None,
        dom_hide_callback: Callable[[int | None], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._widget: NumberOverlayWidget | None = None
        self._dom_hide_callback = dom_hide_callback
        self._target_hwnd = 0
        self._target_rect: tuple[int, int, int, int] | None = None
        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(120)
        self._watch_timer.timeout.connect(self._check_window_and_escape)
        self.show_requested.connect(self._show_on_gui)
        self.watch_dom_requested.connect(self._watch_dom_on_gui)
        self.hide_requested.connect(self._hide_on_gui)

    def set_dom_hide_callback(self, callback: Callable[[int | None], None] | None) -> None:
        self._dom_hide_callback = callback

    def _dispatch_dom_hide(self, tab_id: int | None) -> None:
        cb = self._dom_hide_callback
        if cb is None:
            return
        threading.Thread(
            target=cb,
            args=(tab_id,),
            name="MiviHideDomNumbers",
            daemon=True,
        ).start()

    def _snapshot_window_rect(self, hwnd: int) -> tuple[int, int, int, int] | None:
        if os.name != "nt" or not hwnd:
            return None
        try:
            import win32gui

            rc = win32gui.GetWindowRect(int(hwnd))
            return (int(rc[0]), int(rc[1]), int(rc[2]), int(rc[3]))
        except Exception:
            return None

    def request_show(self, hwnd: int, elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Thread-safe entry point for the native PyQt6 UIA overlay."""
        win_rect = self._snapshot_window_rect(int(hwnd or 0))
        geom, dpr, entries, _qt_screen = compute_overlay_layout(
            elements, target_window_rect=win_rect, limit=DEFAULT_OVERLAY_LIMIT
        )
        if not entries:
            self.request_hide()
            return []
        prev_mode, prev_tab_id = _set_overlay_state(True, hwnd=hwnd, entries=entries, mode="native")
        if prev_mode == "dom":
            self._dispatch_dom_hide(prev_tab_id)
        self.show_requested.emit(int(hwnd or 0), {"entries": entries, "geom": geom, "dpr": dpr})
        return entries

    def set_dom_overlay(
        self,
        hwnd: int,
        items: list[dict[str, Any]],
        tab_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Track an active Chrome DOM overlay so fast_router and Escape/focus watchers stay in sync."""
        normalized: list[dict[str, Any]] = []
        for raw in items or []:
            idx = int(raw.get("index") or 0)
            if idx <= 0:
                continue
            label = str(raw.get("label") or raw.get("name") or raw.get("tag") or f"element {idx}").strip()
            normalized.append({
                "index": idx,
                "name": label,
                "label": label,
                "tag": str(raw.get("tag") or "").strip(),
                "href": str(raw.get("href") or "").strip(),
                "tab_id": int(tab_id) if tab_id is not None else None,
            })
        if not normalized:
            self.request_hide()
            return []
        _set_overlay_state(True, hwnd=hwnd, entries=normalized, mode="dom", tab_id=tab_id)
        self.watch_dom_requested.emit(int(hwnd or 0))
        return normalized

    def request_hide(self, *, send_dom_hide: bool = True) -> None:
        """Thread-safe hide entry point clearing native and/or Chrome DOM overlays."""
        prev_mode, prev_tab_id = _set_overlay_state(False)
        if send_dom_hide and prev_mode == "dom":
            self._dispatch_dom_hide(prev_tab_id)
        self.hide_requested.emit()

    def get_entry(self, index: int) -> dict[str, Any] | None:
        return get_overlay_entry(index)

    def get_mode(self) -> str:
        return get_overlay_mode()

    def is_visible(self) -> bool:
        return is_overlay_visible()

    @pyqtSlot(int)
    def _watch_dom_on_gui(self, hwnd: int) -> None:
        if self._widget is not None:
            self._widget.hide()
        self._target_hwnd = int(hwnd or 0)
        self._target_rect = self._snapshot_window_rect(self._target_hwnd)
        self._watch_timer.start()

    @pyqtSlot(int, object)
    def _show_on_gui(self, hwnd: int, payload: object) -> None:
        if isinstance(payload, dict):
            items = list(payload.get("entries") or [])
            geom = payload.get("geom")
            dpr = float(payload.get("dpr") or 1.0)
        else:
            items = list(payload) if isinstance(payload, (list, tuple)) else []
            geom = None
            dpr = 1.0
        if not items:
            self._hide_on_gui()
            return

        win_rect = self._snapshot_window_rect(int(hwnd or 0))
        monitors = _query_qt_monitors()
        recomputed_geom, recomputed_dpr, recomputed_items, qt_screen = compute_overlay_layout(
            items, monitors=monitors, target_window_rect=win_rect, limit=DEFAULT_OVERLAY_LIMIT
        )
        if recomputed_items:
            geom, dpr, items = recomputed_geom, recomputed_dpr, recomputed_items
        elif geom is None:
            self._hide_on_gui()
            return

        if self._widget is None:
            self._widget = NumberOverlayWidget()
        self._target_hwnd = int(hwnd or 0)
        self._target_rect = win_rect
        final_rect = self._widget.show_badges(items, geom, qt_screen=qt_screen)
        self._watch_timer.start()
        sample_local = [
            (int(e["index"]), round(e["local_pos"][0]), round(e["local_pos"][1]))
            for e in items[:3]
        ]
        log.info(
            "[OVERLAY] Rendered %d badge(s) | overlay_geom=(%d,%d,%d,%d) dpr=%.2f visible=%s sample_local=%s",
            len(items),
            final_rect.x(),
            final_rect.y(),
            final_rect.width(),
            final_rect.height(),
            dpr,
            bool(self._widget.isVisible()),
            sample_local,
        )

    @pyqtSlot()
    def _hide_on_gui(self) -> None:
        self._watch_timer.stop()
        self._target_hwnd = 0
        self._target_rect = None
        prev_mode, prev_tab_id = _set_overlay_state(False)
        if prev_mode == "dom":
            self._dispatch_dom_hide(prev_tab_id)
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
