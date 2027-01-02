"""Hybrid hands-free continuous auto-scrolling manager (Chrome DOM + Win32 WHEEL_DELTA)."""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable

import mivi.core.config as _cfg
from mivi.core.logger_setup import get_logger

log = get_logger("auto_scroll")

SPEED_PROFILES: dict[int, dict[str, float | int]] = {
    1: {"dom_px_per_sec": 28.0, "native_notches": 1, "native_interval": 1.6},
    2: {"dom_px_per_sec": 55.0, "native_notches": 1, "native_interval": 0.35},
    3: {"dom_px_per_sec": 95.0, "native_notches": 1, "native_interval": 0.5},
    4: {"dom_px_per_sec": 160.0, "native_notches": 1, "native_interval": 0.25},
    5: {"dom_px_per_sec": 260.0, "native_notches": 2, "native_interval": 0.22},
}

_VK_ESCAPE = 0x1B
_WATCH_POLL_S = 0.5
_NATIVE_POLL_S = 0.05
_CURSOR_EXIT_MARGIN_PX = 80
_MOUSEEVENTF_WHEEL = 0x0800
_WHEEL_DELTA = 120


def _clamp_speed(speed: Any, default: int | None = None) -> int:
    fallback = _cfg.FEATURE_AUTO_SCROLL_DEFAULT_SPEED if default is None else default
    try:
        return max(1, min(5, int(speed)))
    except (TypeError, ValueError):
        return max(1, min(5, int(fallback)))


def _normalize_direction(direction: Any) -> str:
    return "up" if str(direction or "down").strip().lower() == "up" else "down"


def _is_escape_pressed() -> bool:
    if os.name != "nt":
        return False
    try:
        import ctypes

        return bool(ctypes.windll.user32.GetAsyncKeyState(_VK_ESCAPE) & 0x8000)
    except Exception:
        return False


def _get_foreground_hwnd() -> int:
    if os.name != "nt":
        return 0
    try:
        import win32gui

        return int(win32gui.GetForegroundWindow() or 0)
    except Exception:
        return 0


def _is_mivi_hwnd(hwnd: int) -> bool:
    if os.name != "nt" or not hwnd:
        return False
    try:
        import win32gui
        import win32process

        title = (win32gui.GetWindowText(hwnd) or "").strip().lower()
        if title == "mivi":
            return True
        _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
        return bool(pid and int(pid) == os.getpid())
    except Exception:
        return False


def _cursor_far_outside_window(hwnd: int, cursor: tuple[int, int], margin: int = _CURSOR_EXIT_MARGIN_PX) -> bool:
    if os.name != "nt" or not hwnd:
        return False
    try:
        import win32gui

        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        if right <= left or bottom <= top:
            return False
        cx, cy = int(cursor[0]), int(cursor[1])
        return (
            cx < left - margin
            or cx > right + margin
            or cy < top - margin
            or cy > bottom + margin
        )
    except Exception:
        return False


def _get_cursor_pos() -> tuple[int, int] | None:
    if os.name != "nt":
        return None
    try:
        import win32api

        cx, cy = win32api.GetCursorPos()
        return int(cx), int(cy)
    except Exception:
        return None


def _select_chrome_http_tab(target_title: str = "") -> tuple[bool, int | None]:
    """Return (True, tab_id) when Chrome bridge is connected and active tab is http(s)."""
    try:
        import mivi.tools.chrome_bridge as chrome_bridge

        if not chrome_bridge.is_connected():
            return False, None
        ok, tabs = chrome_bridge.list_tabs(timeout=1.2)
        if not ok or not isinstance(tabs, list):
            return False, None
        active_tabs = [t for t in tabs if isinstance(t, dict) and t.get("active")]
        if not active_tabs:
            return False, None
        chosen = None
        if len(active_tabs) > 1 and target_title:
            title_l = target_title.lower()
            for tab in active_tabs:
                tab_title = str(tab.get("title") or "").strip().lower()
                if tab_title and tab_title in title_l:
                    chosen = tab
                    break
        if chosen is None:
            chosen = active_tabs[0]
        url = str(chosen.get("url") or "").strip().lower()
        if not url.startswith(("http://", "https://")):
            return False, None
        tab_id = int(chosen["id"]) if chosen.get("id") is not None else None
        return True, tab_id
    except Exception:
        return False, None


class AutoScrollManager:
    """Thread-safe controller managing Chrome DOM and Win32 WHEEL_DELTA auto-scrolling."""

    def __init__(
        self,
        on_state_change: Callable[[bool, str, int, bool], None] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._on_state_change = on_state_change
        self._active = False
        self._paused = False
        self._direction = "down"
        self._speed = 2
        self._backend = ""
        self._target_hwnd = 0
        self._target_title = ""
        self._tab_id: int | None = None
        self._cancel_event = threading.Event()
        self._worker: threading.Thread | None = None

    def set_state_callback(
        self,
        callback: Callable[[bool, str, int, bool], None] | None,
    ) -> None:
        with self._lock:
            self._on_state_change = callback

    def is_active(self) -> bool:
        with self._lock:
            return self._active

    def get_state_data(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active": self._active,
                "paused": self._paused,
                "direction": self._direction,
                "speed": self._speed,
                "backend": self._backend,
            }

    def _emit_state(self, active: bool, direction: str, speed: int, paused: bool) -> None:
        with self._lock:
            cb = self._on_state_change
        if cb is not None:
            try:
                cb(bool(active), str(direction), int(speed), bool(paused))
            except Exception as exc:
                log.debug("[TOOL] auto_scroll state callback error: %s", exc)

    def _result(
        self,
        ok: bool,
        message: str,
        *,
        verified: bool | None = None,
        reason: str = "",
    ):
        from mivi.tools.tools import ToolResult

        data = self.get_state_data()
        ver = ok if verified is None else bool(verified)
        return ToolResult(
            ok,
            message,
            untrusted=False,
            verified=ver,
            reason="" if (ok and ver) else (reason or message),
            data=data,
        )

    def start(self, direction: str = "down", speed: int | None = None):
        import mivi.tools.tools as tools

        if not _cfg.is_feature_enabled("auto_scroll"):
            return self._result(False, "Auto-scroll is disabled in config.yaml.", verified=False)

        if self.is_active():
            self.stop("restart")

        norm_dir = _normalize_direction(direction)
        spd = _clamp_speed(speed, default=_cfg.FEATURE_AUTO_SCROLL_DEFAULT_SPEED)
        profile = SPEED_PROFILES[spd]

        target_ctx = tools.get_active_window_context()
        target_hwnd = int(target_ctx.get("hwnd") or 0)
        target_proc = str(target_ctx.get("process") or "").strip().lower()
        target_title = str(target_ctx.get("title") or target_proc or "")

        if target_hwnd and tools._is_uipi_blocked(target_hwnd):
            msg = "Cannot scroll an Administrator window without running Mivi elevated."
            log.warning("[TOOL] auto_scroll | blocked by UIPI target='%s' hwnd=%d", target_title, target_hwnd)
            return self._result(False, msg, verified=False, reason=msg)

        use_dom = False
        tab_id: int | None = None
        if target_proc in {"chrome.exe", "chrome_proxy.exe", "msedge.exe"}:
            use_dom, tab_id = _select_chrome_http_tab(target_title)

        if use_dom:
            import mivi.tools.chrome_bridge as chrome_bridge

            ok, res = chrome_bridge.auto_scroll_start(
                direction=norm_dir,
                px_per_sec=float(profile["dom_px_per_sec"]),
                tab_id=tab_id,
            )
            if ok and isinstance(res, dict) and res.get("ok"):
                cancel = threading.Event()
                with self._lock:
                    self._active = True
                    self._paused = False
                    self._direction = norm_dir
                    self._speed = spd
                    self._backend = "chrome_dom"
                    self._target_hwnd = target_hwnd
                    self._target_title = target_title
                    self._tab_id = res.get("tabId", tab_id)
                    self._cancel_event = cancel
                    worker = threading.Thread(
                        target=self._watch_dom_loop,
                        args=(cancel, target_hwnd),
                        name="MiviAutoScrollWatch",
                        daemon=True,
                    )
                    self._worker = worker
                self._emit_state(True, norm_dir, spd, False)
                worker.start()
                container = str(res.get("container") or "page")
                log.info(
                    "[TOOL] auto_scroll started | backend=chrome_dom dir=%s speed=%d container=%s target='%s'",
                    norm_dir,
                    spd,
                    container,
                    target_title,
                )
                return self._result(True, f"Auto-scrolling {norm_dir} at speed {spd}.", verified=True)
            log.warning(
                "[TOOL] auto_scroll | chrome_dom start failed (%s); falling back to win32_wheel",
                res,
            )

        if os.name != "nt":
            return self._result(False, "Native auto-scroll is only supported on Windows.", verified=False)

        cursor_moved = False
        if target_hwnd:
            cursor_moved = tools.reposition_cursor_for_scroll(target_hwnd)

        cancel = threading.Event()
        with self._lock:
            self._active = True
            self._paused = False
            self._direction = norm_dir
            self._speed = spd
            self._backend = "win32_wheel"
            self._target_hwnd = target_hwnd
            self._target_title = target_title
            self._tab_id = None
            self._cancel_event = cancel
            worker = threading.Thread(
                target=self._native_scroll_loop,
                args=(cancel, target_hwnd),
                name="MiviAutoScrollNative",
                daemon=True,
            )
            self._worker = worker
        self._emit_state(True, norm_dir, spd, False)
        worker.start()
        log.info(
            "[TOOL] auto_scroll started | backend=win32_wheel dir=%s speed=%d target='%s' cursor_moved=%s",
            norm_dir,
            spd,
            target_title,
            cursor_moved,
        )
        return self._result(True, f"Auto-scrolling {norm_dir} at speed {spd}.", verified=True)

    def _watch_dom_loop(self, cancel: threading.Event, target_hwnd: int) -> None:
        while not cancel.wait(_WATCH_POLL_S):
            if _is_escape_pressed():
                log.info("[TOOL] auto_scroll | Escape pressed -> stopping chrome_dom")
                self.stop("escape")
                return
            if target_hwnd:
                fg = _get_foreground_hwnd()
                if fg and fg != target_hwnd and not _is_mivi_hwnd(fg):
                    log.info("[TOOL] auto_scroll | focus left target hwnd=%d -> stopping chrome_dom", target_hwnd)
                    self.stop("focus_changed")
                    return

    def _native_scroll_loop(self, cancel: threading.Event, target_hwnd: int) -> None:
        import mivi.tools.tools as tools

        last_tick = 0.0
        while not cancel.is_set():
            if _is_escape_pressed():
                log.info("[TOOL] auto_scroll | Escape pressed -> stopping win32_wheel")
                self.stop("escape")
                return
            if target_hwnd:
                fg = _get_foreground_hwnd()
                if fg and fg != target_hwnd and not _is_mivi_hwnd(fg):
                    log.info("[TOOL] auto_scroll | focus left target hwnd=%d -> stopping win32_wheel", target_hwnd)
                    self.stop("focus_changed")
                    return
                cursor = _get_cursor_pos()
                if cursor is not None and _cursor_far_outside_window(target_hwnd, cursor):
                    log.info("[TOOL] auto_scroll | cursor left target hwnd=%d -> stopping win32_wheel", target_hwnd)
                    self.stop("cursor_left_window")
                    return

            with self._lock:
                if not self._active or self._cancel_event is not cancel:
                    return
                paused = self._paused
                direction = self._direction
                speed = self._speed

            if paused:
                cancel.wait(_NATIVE_POLL_S)
                continue

            profile = SPEED_PROFILES[_clamp_speed(speed)]
            interval = float(profile["native_interval"])
            now = time.monotonic()
            if last_tick and (now - last_tick) < interval:
                cancel.wait(min(_NATIVE_POLL_S, max(0.01, interval - (now - last_tick))))
                continue

            notches = int(profile["native_notches"])
            tick_delta = _WHEEL_DELTA if direction == "up" else -_WHEEL_DELTA
            for idx in range(notches):
                if cancel.is_set():
                    return
                sent = tools._send_wheel_event(_MOUSEEVENTF_WHEEL, tick_delta)
                if sent == 0:
                    log.warning("[TOOL] auto_scroll | SendInput returned 0 -> stopping win32_wheel")
                    self.stop("sendinput_failed")
                    return
                if idx < notches - 1:
                    if cancel.wait(0.01):
                        return
            last_tick = time.monotonic()

    def _sync_dom_update(
        self,
        *,
        direction: str | None = None,
        speed: int | None = None,
        paused: bool | None = None,
    ) -> tuple[bool, str]:
        with self._lock:
            backend = self._backend
            tab_id = self._tab_id
            spd = self._speed if speed is None else speed
        if backend != "chrome_dom":
            return True, ""
        try:
            import mivi.tools.chrome_bridge as chrome_bridge

            px = float(SPEED_PROFILES[_clamp_speed(spd)]["dom_px_per_sec"]) if speed is not None else None
            ok, res = chrome_bridge.auto_scroll_update(
                direction=direction,
                px_per_sec=px,
                paused=paused,
                tab_id=tab_id,
            )
            if ok and isinstance(res, dict) and res.get("ok"):
                return True, ""
            reason = (res.get("reason") if isinstance(res, dict) else str(res)) or "Chrome DOM update failed."
            self.stop("dom_update_failed")
            return False, reason
        except Exception as exc:
            self.stop("dom_update_error")
            return False, str(exc)

    def pause(self):
        with self._lock:
            if not self._active:
                return self._result(False, "Auto-scroll is not active.", verified=False)
            self._paused = True
            direction, speed = self._direction, self._speed
        ok, reason = self._sync_dom_update(paused=True)
        if not ok:
            return self._result(False, reason, verified=False, reason=reason)
        self._emit_state(True, direction, speed, True)
        log.info("[TOOL] auto_scroll paused | dir=%s speed=%d", direction, speed)
        return self._result(True, "Scrolling paused.", verified=True)

    def resume(self):
        with self._lock:
            if not self._active:
                return self._result(False, "Auto-scroll is not active.", verified=False)
            self._paused = False
            direction, speed = self._direction, self._speed
        ok, reason = self._sync_dom_update(paused=False)
        if not ok:
            return self._result(False, reason, verified=False, reason=reason)
        self._emit_state(True, direction, speed, False)
        log.info("[TOOL] auto_scroll resumed | dir=%s speed=%d", direction, speed)
        return self._result(True, "Scrolling resumed.", verified=True)

    def set_speed(self, speed: int | None):
        with self._lock:
            if not self._active:
                return self._result(False, "Auto-scroll is not active.", verified=False)
            new_speed = _clamp_speed(speed, default=self._speed)
            self._speed = new_speed
            direction, paused = self._direction, self._paused
        ok, reason = self._sync_dom_update(speed=new_speed)
        if not ok:
            return self._result(False, reason, verified=False, reason=reason)
        self._emit_state(True, direction, new_speed, paused)
        log.info("[TOOL] auto_scroll speed=%d | dir=%s paused=%s", new_speed, direction, paused)
        return self._result(True, f"Scroll speed {new_speed}.", verified=True)

    def faster(self):
        with self._lock:
            if not self._active:
                return self._result(False, "Auto-scroll is not active.", verified=False)
            new_speed = min(5, self._speed + 1)
            self._speed = new_speed
            direction, paused = self._direction, self._paused
        ok, reason = self._sync_dom_update(speed=new_speed)
        if not ok:
            return self._result(False, reason, verified=False, reason=reason)
        self._emit_state(True, direction, new_speed, paused)
        log.info("[TOOL] auto_scroll faster -> speed=%d", new_speed)
        return self._result(True, f"Scroll speed {new_speed}.", verified=True)

    def slower(self):
        with self._lock:
            if not self._active:
                return self._result(False, "Auto-scroll is not active.", verified=False)
            new_speed = max(1, self._speed - 1)
            self._speed = new_speed
            direction, paused = self._direction, self._paused
        ok, reason = self._sync_dom_update(speed=new_speed)
        if not ok:
            return self._result(False, reason, verified=False, reason=reason)
        self._emit_state(True, direction, new_speed, paused)
        log.info("[TOOL] auto_scroll slower -> speed=%d", new_speed)
        return self._result(True, f"Scroll speed {new_speed}.", verified=True)

    def reverse(self):
        with self._lock:
            if not self._active:
                return self._result(False, "Auto-scroll is not active.", verified=False)
            new_dir = "up" if self._direction == "down" else "down"
            self._direction = new_dir
            speed, paused = self._speed, self._paused
        ok, reason = self._sync_dom_update(direction=new_dir)
        if not ok:
            return self._result(False, reason, verified=False, reason=reason)
        self._emit_state(True, new_dir, speed, paused)
        log.info("[TOOL] auto_scroll reversed -> dir=%s speed=%d", new_dir, speed)
        return self._result(True, f"Scrolling {new_dir}.", verified=True)

    def stop(self, reason: str = ""):
        with self._lock:
            was_active = self._active
            backend = self._backend
            tab_id = self._tab_id
            direction = self._direction
            speed = self._speed
            worker = self._worker
            cancel = self._cancel_event
            self._active = False
            self._paused = False
            self._backend = ""
            self._target_hwnd = 0
            self._target_title = ""
            self._tab_id = None
            self._worker = None
            cancel.set()

        if backend == "chrome_dom":
            try:
                import mivi.tools.chrome_bridge as chrome_bridge

                chrome_bridge.auto_scroll_stop(tab_id=tab_id)
            except Exception as exc:
                log.debug("[TOOL] auto_scroll chrome stop ignored: %s", exc)

        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=0.3)

        if was_active:
            log.info("[TOOL] auto_scroll stopped%s", f" ({reason})" if reason else "")
            self._emit_state(False, direction, speed, False)
        return self._result(True, "Scrolling stopped.", verified=True)

    def status(self):
        data = self.get_state_data()
        if not data["active"]:
            return self._result(True, "Auto-scroll is off.", verified=True)
        state_word = "Paused" if data["paused"] else f"Scrolling {data['direction']}"
        return self._result(True, f"{state_word} at speed {data['speed']}.", verified=True)

    def handle_action(
        self,
        action: str = "start",
        direction: str = "down",
        speed: int | None = None,
    ):
        act = str(action or "start").strip().lower()
        if act == "start":
            return self.start(direction=direction, speed=speed)
        if act == "stop":
            return self.stop("user")
        if act == "pause":
            return self.pause()
        if act == "resume":
            return self.resume()
        if act == "faster":
            return self.faster()
        if act == "slower":
            return self.slower()
        if act == "set_speed":
            return self.set_speed(speed)
        if act == "reverse":
            return self.reverse()
        if act == "status":
            return self.status()
        return self._result(
            False,
            "Choose start, stop, pause, resume, faster, slower, set_speed, reverse, or status.",
            verified=False,
        )


_manager = AutoScrollManager()


def get_manager() -> AutoScrollManager:
    return _manager


def is_active() -> bool:
    return _manager.is_active()


def stop(reason: str = "") -> Any:
    return _manager.stop(reason=reason)


def set_state_callback(callback: Callable[[bool, str, int, bool], None] | None) -> None:
    _manager.set_state_callback(callback)


def auto_scroll(
    action: str = "start",
    direction: str = "down",
    speed: int | None = None,
):
    return _manager.handle_action(action=action, direction=direction, speed=speed)
