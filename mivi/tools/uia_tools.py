"""Tier-2 local Windows UI Automation (UIA) control ladder (~50ms, zero API calls).

Operates on the last non-Mivi foreground window using ``uiautomation`` while
respecting Per-Monitor DPI awareness configured by ``main.py``.
"""

from __future__ import annotations

import difflib
import math
import os
import re
import time
from collections import deque
from typing import Any

import pyautogui
import pyperclip

from mivi.core.logger_setup import get_logger
import mivi.core.safety as _safety

log = get_logger("uia")

INTERACTIVE_CONTROL_TYPES: tuple[str, ...] = (
    "ButtonControl",
    "HyperlinkControl",
    "TabItemControl",
    "MenuItemControl",
    "EditControl",
    "ComboBoxControl",
    "CheckBoxControl",
    "ListItemControl",
    "TreeItemControl",
)
_INTERACTIVE_SET = frozenset(INTERACTIVE_CONTROL_TYPES)
_TITLEBAR_AUTO_IDS = frozenset({"Minimize", "Maximize", "Restore", "Close", "SystemMenuBar"})
_CAPTION_NAMES = frozenset({"minimize", "maximize", "restore", "close"})
_CHROMIUM_CLASSES = frozenset({"Chrome_WidgetWin_1", "Chrome_RenderWidgetHostHWND"})
_WM_GETOBJECT = 0x003D
_OBJID_CLIENT = -4
_SMTO_ABORTIFHUNG = 0x0002

RISKY_TARGET_RE = _safety.RISKY_TARGET_RE
SENSITIVE_FIELD_RE = re.compile(
    r"\b(?:password|passwd|passcode|pin|cvv|cvc|otp|2fa|verification code|card number|secret)\b",
    re.IGNORECASE,
)
_FILLER_SUFFIX_RE = re.compile(
    r"\s+\b(?:button|btn|field|input|box|textbox|tab|link|checkbox|menu|item|icon|control)\b$",
    re.IGNORECASE,
)

DEFAULT_MIN_CONFIDENCE = 0.72


is_risky_target = _safety.is_risky_target


def is_sensitive_field(field_name: str) -> bool:
    return bool(SENSITIVE_FIELD_RE.search(str(field_name or "")))


def _normalize_label(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip().lower())
    cleaned = re.sub(r"^(?:the|my|a|an)\s+", "", cleaned)
    cleaned = _FILLER_SUFFIX_RE.sub("", cleaned).strip()
    return cleaned


def _score_match(target: str, candidate: str) -> float:
    t = _normalize_label(target)
    c = _normalize_label(candidate)
    if not t or not c:
        return 0.0
    if t == c:
        return 1.0
    if len(t) >= 3 and t in c:
        coverage = len(t) / max(len(c), 1)
        return min(0.96, 0.80 + 0.16 * coverage)
    if len(c) >= 3 and c in t:
        coverage = len(c) / max(len(t), 1)
        return min(0.92, 0.74 + 0.18 * coverage)
    return difflib.SequenceMatcher(None, t, c).ratio()


def _get_target_hwnd(hwnd: int | None = None) -> int:
    if hwnd is not None:
        return int(hwnd or 0)
    try:
        import mivi.tools.tools as tools

        ctx = tools.get_active_window_context()
        return int(ctx.get("hwnd") or 0)
    except Exception:
        return 0


def _rect_to_list(rect: Any) -> list[int] | None:
    if rect is None:
        return None
    try:
        left = int(rect.left)
        top = int(rect.top)
        right = int(rect.right)
        bottom = int(rect.bottom)
    except Exception:
        return None
    if right <= left or bottom <= top:
        return None
    return [left, top, right, bottom]


def _is_duplicate_rect(rect: list[int], existing_rects: list[list[int]], min_dist_px: float) -> bool:
    if min_dist_px <= 0.0:
        return False
    cx = (rect[0] + rect[2]) / 2.0
    cy = (rect[1] + rect[3]) / 2.0
    for other in existing_rects:
        if math.hypot(rect[0] - other[0], rect[1] - other[1]) < min_dist_px:
            return True
        ocx = (other[0] + other[2]) / 2.0
        ocy = (other[1] + other[3]) / 2.0
        if math.hypot(cx - ocx, cy - ocy) < min_dist_px:
            return True
    return False


_last_chromium_blocked = False


def last_walk_was_chromium_blocked() -> bool:
    """Return True if the most recent uia_list_elements walk woke Chromium but found 0 client controls."""
    return bool(_last_chromium_blocked)


def _wake_chromium_uia(hwnd: int) -> tuple[int | None, list[str]]:
    """Locate the deepest Chromium/WebView2 renderer child HWND and send WM_GETOBJECT(OBJID_CLIENT)."""
    if os.name != "nt" or not hwnd:
        return None, []
    try:
        import ctypes
        from ctypes import wintypes
        import win32gui

        cls_name = str(win32gui.GetClassName(hwnd) or "")
        renderers: list[int] = []
        nested_widgets: list[int] = []
        child_classes: list[str] = []

        def _enum_child(child_hwnd: int, _param: Any) -> bool:
            try:
                c_cls = str(win32gui.GetClassName(child_hwnd) or "")
                if c_cls and c_cls not in child_classes and len(child_classes) < 20:
                    child_classes.append(c_cls)
                if c_cls == "Chrome_RenderWidgetHostHWND":
                    renderers.append(int(child_hwnd))
                elif c_cls == "Chrome_WidgetWin_1":
                    nested_widgets.append(int(child_hwnd))
            except Exception:
                pass
            return (len(renderers) + len(nested_widgets)) < 16

        try:
            win32gui.EnumChildWindows(hwnd, _enum_child, None)
        except Exception:
            pass

        def _depth_of(target_hwnd: int) -> int:
            d = 0
            cur = target_hwnd
            while cur and cur != hwnd and d < 16:
                try:
                    cur = int(win32gui.GetParent(cur) or 0)
                except Exception:
                    break
                d += 1
            return d

        candidates = renderers if renderers else nested_widgets
        best_child: int | None = None
        if candidates:
            best_child = max(candidates, key=lambda h: (_depth_of(h), candidates.index(h)))

        targets: list[int] = []
        if best_child is not None:
            targets.append(best_child)
        if cls_name in _CHROMIUM_CLASSES and int(hwnd) not in targets:
            targets.append(int(hwnd))
        if not targets:
            return None, child_classes

        send_msg = ctypes.windll.user32.SendMessageTimeoutW
        send_msg.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        send_msg.restype = ctypes.c_ssize_t
        for target_hwnd in targets:
            res = ctypes.c_size_t(0)
            send_msg(
                target_hwnd,
                _WM_GETOBJECT,
                0,
                _OBJID_CLIENT,
                _SMTO_ABORTIFHUNG,
                250,
                ctypes.byref(res),
            )
        log.debug(
            "[UIA] Sent WM_GETOBJECT wake to %s under hwnd=%s (best_child=%s classes=%s)",
            targets,
            hwnd,
            best_child,
            child_classes,
        )
        return best_child, child_classes
    except Exception as exc:
        log.debug("[UIA] Chromium UIA wake skipped for hwnd=%s: %s", hwnd, exc)
        return None, []


def _is_caption_button(name: str, auto_id: str) -> bool:
    return (
        auto_id in {"Minimize", "Maximize", "Restore", "Close"}
        or (name or "").strip().lower() in _CAPTION_NAMES
    )


def _is_titlebar_chrome(rect: list[int], name: str, auto_id: str, win_top: int | None) -> bool:
    if auto_id in _TITLEBAR_AUTO_IDS:
        return True
    if win_top is not None and rect[1] <= win_top + 42:
        low_name = (name or "").strip().lower()
        if low_name in {"minimize", "maximize", "restore", "close", "system"}:
            return True
    return False


def _walk_controls(
    hwnd: int,
    max_depth: int = 10,
    limit: int = 60,
    allowed_types: frozenset[str] | None = None,
    timeout_seconds: float | None = None,
    dedupe_px: float = 0.0,
    prioritize_client: bool = False,
    wake_chromium: bool = False,
    include_titlebar: bool = False,
) -> list[tuple[dict[str, Any], Any]]:
    """Inspect visible interactive controls beneath ``hwnd`` via BFS up to ``max_depth``."""
    global _last_chromium_blocked
    if wake_chromium:
        _last_chromium_blocked = False
    if os.name != "nt" or not hwnd:
        return []
    renderer_hwnd: int | None = None
    child_classes: list[str] = []
    if wake_chromium:
        renderer_hwnd, child_classes = _wake_chromium_uia(hwnd)
    try:
        import uiautomation as auto
    except ImportError:
        return []

    wanted = allowed_types if allowed_types is not None else _INTERACTIVE_SET
    client_results: list[tuple[dict[str, Any], Any]] = []
    other_chrome_results: list[tuple[dict[str, Any], Any]] = []
    titlebar_caption_results: list[tuple[dict[str, Any], Any]] = []
    seen_rects: list[list[int]] = []
    max_d = max(1, min(10, int(max_depth)))
    max_items = max(1, min(250, int(limit)))
    deadline = (
        time.monotonic() + max(0.05, float(timeout_seconds))
        if timeout_seconds is not None
        else None
    )

    def _run_from(start_hwnd: int) -> None:
        root = auto.ControlFromHandle(start_hwnd)
        if root is None:
            return
        root_rect = _rect_to_list(getattr(root, "BoundingRectangle", None))
        win_top = root_rect[1] if root_rect is not None else None
        # Drain client-area containers completely before inspecting TitleBarControl chrome.
        client_queue: deque[tuple[Any, int, bool]] = deque([(root, 0, False)])
        titlebar_queue: deque[tuple[Any, int, bool]] = deque()
        while (client_queue or titlebar_queue) and (len(client_results) < max_items):
            if not prioritize_client and (len(client_results) + len(other_chrome_results) + len(titlebar_caption_results)) >= max_items:
                break
            if deadline is not None and time.monotonic() >= deadline:
                log.info(
                    "[UIA] BFS walk hit timeout (%.2fs) on hwnd=%s after %d client / %d chrome element(s)",
                    float(timeout_seconds or 0.0),
                    start_hwnd,
                    len(client_results),
                    len(other_chrome_results) + len(titlebar_caption_results),
                )
                break
            if client_queue:
                node, depth, in_titlebar = client_queue.popleft()
            else:
                node, depth, in_titlebar = titlebar_queue.popleft()
            is_tb_node = in_titlebar
            try:
                ctype = str(node.ControlTypeName or "")
                if ctype == "TitleBarControl":
                    is_tb_node = True
                if depth > 0 and ctype in wanted:
                    if not getattr(node, "IsOffscreen", False) and getattr(node, "IsEnabled", True) is not False:
                        rect = _rect_to_list(getattr(node, "BoundingRectangle", None))
                        if rect is not None:
                            name = str(getattr(node, "Name", "") or "").strip()
                            auto_id = str(getattr(node, "AutomationId", "") or "").strip()
                            if (name or auto_id) and not _is_duplicate_rect(rect, seen_rects, dedupe_px):
                                item = (
                                    {
                                        "name": name,
                                        "automation_id": auto_id,
                                        "control_type": ctype,
                                        "rect": rect,
                                    },
                                    node,
                                )
                                seen_rects.append(rect)
                                if prioritize_client and (is_tb_node and _is_caption_button(name, auto_id)):
                                    titlebar_caption_results.append(item)
                                elif prioritize_client and (is_tb_node or _is_titlebar_chrome(rect, name, auto_id, win_top)):
                                    other_chrome_results.append(item)
                                else:
                                    client_results.append(item)
            except Exception:
                pass
            if depth >= max_d:
                continue
            try:
                children = node.GetChildren() or []
            except Exception:
                children = []
            for child in children:
                try:
                    child_ctype = str(getattr(child, "ControlTypeName", "") or "")
                except Exception:
                    child_ctype = ""
                child_tb = is_tb_node or (child_ctype == "TitleBarControl")
                if prioritize_client and child_tb:
                    titlebar_queue.append((child, depth + 1, True))
                else:
                    client_queue.append((child, depth + 1, child_tb))

    try:
        with auto.UIAutomationInitializerInThread():
            if renderer_hwnd is not None and renderer_hwnd != hwnd:
                # Walk the Chromium/WebView2 renderer child HWND directly first.
                _run_from(renderer_hwnd)
                if not client_results and (deadline is None or time.monotonic() < deadline):
                    _run_from(hwnd)
            else:
                _run_from(hwnd)
    except Exception as exc:
        log.debug("[UIA] Walk failed on hwnd=%s: %s", hwnd, exc)
    is_chromium_window = renderer_hwnd is not None or any(c in _CHROMIUM_CLASSES for c in child_classes)
    if prioritize_client and not include_titlebar and not client_results:
        if is_chromium_window or titlebar_caption_results or other_chrome_results:
            _last_chromium_blocked = bool(is_chromium_window)
            log.info(
                "[UIA] No real client controls found on hwnd=%s (renderer=%s child_classes=%s); skipping titlebar-only fallback",
                hwnd,
                renderer_hwnd,
                child_classes,
            )
            return []
    # Exclude system caption buttons inside TitleBarControl whenever >=1 client control exists.
    if prioritize_client and (client_results or not include_titlebar):
        if is_chromium_window:
            return client_results[:max_items]
        combined = client_results + other_chrome_results
    else:
        combined = client_results + other_chrome_results + titlebar_caption_results
    return combined[:max_items]


def uia_list_elements(
    max_depth: int = 10,
    limit: int = 60,
    hwnd: int | None = None,
    timeout_seconds: float | None = None,
    dedupe_px: float = 18.0,
    include_titlebar: bool = False,
) -> list[dict[str, Any]]:
    """Return visible deduplicated interactive controls in the last non-Mivi foreground window."""
    target_hwnd = _get_target_hwnd(hwnd)
    if not target_hwnd:
        return []
    items = _walk_controls(
        target_hwnd,
        max_depth=max_depth,
        limit=limit,
        timeout_seconds=timeout_seconds,
        dedupe_px=dedupe_px,
        prioritize_client=True,
        wake_chromium=True,
        include_titlebar=include_titlebar,
    )
    return [meta for meta, _ctrl in items]


def _find_element_with_control(
    target: str,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    control_types: frozenset[str] | None = None,
    max_depth: int = 5,
    limit: int = 120,
    hwnd: int | None = None,
) -> tuple[dict[str, Any] | None, Any]:
    needle = (target or "").strip()
    if not needle:
        return None, None
    target_hwnd = _get_target_hwnd(hwnd)
    if not target_hwnd:
        return None, None

    best_score = 0.0
    best_meta: dict[str, Any] | None = None
    best_ctrl: Any = None
    for meta, ctrl in _walk_controls(
        target_hwnd,
        max_depth=max_depth,
        limit=limit,
        allowed_types=control_types,
    ):
        score = max(
            _score_match(needle, meta.get("name", "")),
            _score_match(needle, meta.get("automation_id", "")),
        )
        if score > best_score:
            best_score = score
            best_meta = dict(meta)
            best_meta["confidence"] = round(score, 3)
            best_ctrl = ctrl

    if best_meta is None or best_score < float(min_confidence):
        return None, None
    return best_meta, best_ctrl


def uia_find_element(
    target: str,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    max_depth: int = 5,
    hwnd: int | None = None,
) -> dict[str, Any] | None:
    """Fuzzy-match ``target`` against UIA Name and AutomationId (>= min_confidence)."""
    meta, _ctrl = _find_element_with_control(
        target,
        min_confidence=min_confidence,
        max_depth=max_depth,
        hwnd=hwnd,
    )
    return meta


def _click_rect_center(
    rect: list[int],
    double_click: bool = False,
    right_click: bool = False,
) -> tuple[int, int]:
    cx = (int(rect[0]) + int(rect[2])) // 2
    cy = (int(rect[1]) + int(rect[3])) // 2
    pyautogui.moveTo(cx, cy, duration=0.12)
    if double_click:
        pyautogui.doubleClick(cx, cy)
    elif right_click:
        pyautogui.rightClick(cx, cy)
    else:
        pyautogui.click(cx, cy)
    return cx, cy


def uia_click(
    target: str,
    double_click: bool = False,
    right_click: bool = False,
    confirmed: bool = False,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    hwnd: int | None = None,
) -> tuple[bool, str]:
    """Locate and click/invoke a control locally via UIA (enforces risky-word guardrail)."""
    clean_target = (target or "").strip()
    if not clean_target:
        return False, "Please specify what to click."
    if is_risky_target(clean_target) and confirmed is not True:
        return False, (
            f"Confirmation required before clicking '{clean_target}'. "
            "Confirm to proceed."
        )

    meta, ctrl = _find_element_with_control(
        clean_target,
        min_confidence=min_confidence,
        hwnd=hwnd,
    )
    if meta is None:
        return False, f"No confident UIA match for '{clean_target}'."

    label = meta.get("name") or meta.get("automation_id") or clean_target
    if is_risky_target(label) and confirmed is not True:
        return False, (
            f"Confirmation required before clicking '{label}'. "
            "Confirm to proceed."
        )

    # Prefer InvokePattern for clean single-left clicks on buttons/links/menu items.
    if not double_click and not right_click and ctrl is not None and meta.get("control_type") in {
        "ButtonControl",
        "HyperlinkControl",
        "MenuItemControl",
    }:
        try:
            pattern = ctrl.GetInvokePattern()
            if pattern is not None:
                pattern.Invoke()
                log.info(
                    "[UIA] Invoked %s '%s' (conf=%.2f)",
                    meta.get("control_type"),
                    label,
                    meta.get("confidence", 0.0),
                )
                return True, f"Clicked '{label}'."
        except Exception:
            pass

    rect = meta.get("rect")
    if not rect:
        return False, f"Control '{label}' has no clickable bounds."

    _click_rect_center(rect, double_click=double_click, right_click=right_click)
    action_label = "Double-clicked" if double_click else "Right-clicked" if right_click else "Clicked"
    log.info(
        "[UIA] %s %s '%s' at %s (conf=%.2f)",
        action_label,
        meta.get("control_type"),
        label,
        rect,
        meta.get("confidence", 0.0),
    )
    return True, f"{action_label} '{label}'."


def uia_fill_field(
    field_name: str,
    value: Any,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    hwnd: int | None = None,
) -> tuple[bool, str]:
    """Find an EditControl via UIA, focus/click it, and paste ``value`` via Ctrl+V."""
    clean_name = (field_name or "").strip()
    if not clean_name:
        return False, "Specify a field name."
    if is_sensitive_field(clean_name):
        return False, (
            f"Paused: refusing to type into sensitive field '{clean_name}'. "
            "Please enter passwords, OTPs, or payment details manually."
        )

    meta, ctrl = _find_element_with_control(
        clean_name,
        min_confidence=min_confidence,
        control_types=frozenset({"EditControl"}),
        hwnd=hwnd,
    )
    if meta is None:
        return False, f"No confident UIA EditControl match for '{clean_name}'."

    text = "" if value is None else str(value)
    label = meta.get("name") or meta.get("automation_id") or clean_name
    try:
        prev_clip = pyperclip.paste()
    except Exception:
        prev_clip = None

    try:
        if ctrl is not None:
            try:
                ctrl.SetFocus()
            except Exception:
                pass
        rect = meta.get("rect")
        if rect:
            _click_rect_center(rect)
            time.sleep(0.06)
        pyautogui.hotkey("ctrl", "a")
        pyperclip.copy(text)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(0.08)
    finally:
        if prev_clip is not None:
            try:
                pyperclip.copy(prev_clip)
            except Exception:
                pass

    log.info(
        "[UIA] Filled EditControl '%s' (conf=%.2f)",
        label,
        meta.get("confidence", 0.0),
    )
    return True, f"Filled '{label}'."
