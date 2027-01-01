"""Chrome control with 3-tier priority: Extension Bridge -> Existing CDP -> Keyboard fallback."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import requests

import mivi.core.config as _cfg
from mivi.core.config import CHROME_DEBUG_ENABLED, CHROME_DEBUG_PORT, CHROME_DEBUG_PROFILE
from mivi.core.logger_setup import get_logger

log = get_logger("chrome")


def _bridge():
    import mivi.tools.chrome_bridge as chrome_bridge

    return chrome_bridge


def _request(path: str, method: str = "GET", timeout: float = 0.8):
    if not CHROME_DEBUG_ENABLED or not 1 <= CHROME_DEBUG_PORT <= 65535:
        raise RuntimeError("Chrome debugging is disabled. Enable CHROME_DEBUG_ENABLED in config.")
    with requests.Session() as session:
        session.trust_env = False
        response = session.request(
            method,
            f"http://127.0.0.1:{CHROME_DEBUG_PORT}{path}",
            timeout=timeout,
            allow_redirects=False,
        )
        response.raise_for_status()
        return response


def is_debug_port_open() -> bool:
    """Return True if a Chrome DevTools endpoint is already answering on CHROME_DEBUG_PORT."""
    if not CHROME_DEBUG_ENABLED or not 1 <= CHROME_DEBUG_PORT <= 65535:
        return False
    try:
        _request("/json/version", timeout=0.5)
        return True
    except Exception:
        return False


def find_chrome_exe() -> str | None:
    """Locate the installed Google Chrome executable on Windows."""
    prog_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    prog_x86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    candidates = (
        prog_files / "Google" / "Chrome" / "Application" / "chrome.exe",
        prog_x86 / "Google" / "Chrome" / "Application" / "chrome.exe",
        local_app / "Google" / "Chrome" / "Application" / "chrome.exe",
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return shutil.which("chrome.exe") or shutil.which("chrome")


def launch_debug_chrome(url: str | None = None, wait_seconds: float = 6.0) -> tuple[bool, str]:
    """Open Chrome using bridge -> existing CDP -> normal Chrome (separate profile opt-in only)."""
    clean_url = None
    if url:
        parsed = urlparse(url.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return False, f"Invalid URL: {url}"
        clean_url = url.strip()

    # 1. Chrome Extension Bridge (real daily profile, zero extra RAM).
    bridge = _bridge()
    if bridge.is_connected():
        if clean_url:
            ok, res = bridge.new_tab(clean_url)
            if ok:
                return True, f"Opened {urlparse(clean_url).netloc} in Chrome."
            log.debug("[TOOL] Bridge new_tab failed: %s", res)
        else:
            return True, "Connected to Chrome via extension bridge."

    # 2. Existing CDP port 9222 (attach only if already open).
    if is_debug_port_open():
        if clean_url:
            try:
                _request(f"/json/new?{quote(clean_url, safe='')}", method="PUT", timeout=1.5)
                return True, f"Opened {urlparse(clean_url).netloc} in Chrome."
            except Exception as exc:
                return False, f"Chrome debug port is open, but couldn't open tab: {exc}"
        return True, f"Attached to Chrome debug session on port {CHROME_DEBUG_PORT}."

    exe = find_chrome_exe()
    if not exe or not Path(exe).is_file():
        return False, "Chrome executable not found."

    # Only launch a separate blank MiviChromeProfile when explicitly opted in via config.yaml.
    if not _cfg.USE_SEPARATE_CDP_PROFILE:
        cmd = [exe]
        if clean_url:
            cmd.append(clean_url)
        try:
            subprocess.Popen(cmd, shell=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, "Opened Chrome."
        except OSError as exc:
            return False, f"Couldn't launch Chrome: {exc}"

    if not CHROME_DEBUG_ENABLED or not 1 <= CHROME_DEBUG_PORT <= 65535:
        return False, "Chrome debugging is disabled. Enable CHROME_DEBUG_ENABLED in config."

    profile = Path(CHROME_DEBUG_PROFILE)
    profile.mkdir(parents=True, exist_ok=True)
    cmd = [
        exe,
        f"--remote-debugging-port={CHROME_DEBUG_PORT}",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={profile}",
    ]
    if clean_url:
        cmd.append(clean_url)
    try:
        subprocess.Popen(
            cmd,
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        return False, f"Couldn't launch Chrome: {exc}"

    deadline = time.monotonic() + max(0.0, wait_seconds)
    while time.monotonic() < deadline:
        if is_debug_port_open():
            return True, f"Launched Chrome with debugging on port {CHROME_DEBUG_PORT}."
        time.sleep(0.25)
    return True, "Launched Chrome (debug port is still starting)."


def tabs() -> list[dict[str, Any]]:
    """List open Chrome tabs via Extension Bridge first, then existing CDP port 9222."""
    bridge = _bridge()
    if bridge.is_connected():
        ok, res = bridge.list_tabs()
        if ok and isinstance(res, list):
            return res
        raise RuntimeError(f"Chrome bridge error: {res}")
    return [tab for tab in _request("/json/list").json() if tab.get("type") == "page"]


def _match_title(title: str) -> dict[str, Any]:
    matches = [tab for tab in tabs() if title.casefold() in tab.get("title", "").casefold()]
    if not title or len(matches) != 1:
        raise ValueError("Tab title is missing or ambiguous.")
    return matches[0]


def tab_action(action: str, title: str) -> tuple[bool, str]:
    """Switch or close a tab via Extension Bridge first, then CDP port 9222."""
    act = (action or "").strip().lower()
    if act not in {"switch", "close"}:
        raise ValueError("Unsupported tab action.")

    bridge = _bridge()
    if bridge.is_connected():
        ok, res = bridge.switch_tab(title) if act == "switch" else bridge.close_tab(title)
        if not ok:
            raise RuntimeError(str(res))
        return True, f"{'Closed' if act == 'close' else 'Switched to'} {title} tab."

    tab = _match_title(title)
    endpoint = {"switch": "activate", "close": "close"}[act]
    _request(f"/json/{endpoint}/{quote(tab['id'], safe='')}")
    return True, f"{'Closed' if act == 'close' else 'Switched to'} {title} tab."


def open_youtube_card(index: int) -> bool:
    """Click the numbered visible video card on an open YouTube tab (Bridge -> CDP)."""
    index = int(index)
    if not 1 <= index <= 100:
        raise ValueError("Video number must be between 1 and 100.")

    bridge = _bridge()
    if bridge.is_connected():
        ok, res = bridge.click_dom_target(index=index)
        return bool(ok and isinstance(res, dict) and res.get("ok"))

    import websocket

    pages = [
        tab
        for tab in tabs()
        if urlparse(tab.get("url", "")).hostname in {"youtube.com", "www.youtube.com"}
        and urlparse(tab.get("url", "")).path in {"", "/"}
    ]
    if len(pages) != 1:
        raise ValueError("Open one YouTube home tab in the debug profile first.")
    tab = pages[0]
    address = tab.get("webSocketDebuggerUrl", "")
    parsed = urlparse(address)
    if (
        parsed.scheme != "ws"
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or parsed.port != CHROME_DEBUG_PORT
        or not parsed.path.startswith("/devtools/page/")
    ):
        raise ValueError("Invalid local debugger address.")
    expression = """(() => {
      if (!['youtube.com','www.youtube.com'].includes(location.hostname) || location.pathname !== '/') return false;
      const links = [...document.querySelectorAll('ytd-rich-grid-media a#video-title-link, ytd-rich-grid-media a#video-title')];
      const unique = [...new Map(links.filter(a => a.href && a.getClientRects().length).map(a => [a.href, a])).values()];
      if (!unique[INDEX]) return false;
      unique[INDEX].click(); return true;
    })()""".replace("INDEX", str(index - 1))
    socket = websocket.create_connection(
        address,
        timeout=2,
        suppress_origin=True,
        http_no_proxy=["127.0.0.1", "localhost"],
        redirect_limit=0,
    )
    try:
        socket.send(
            json.dumps(
                {
                    "id": 1,
                    "method": "Runtime.evaluate",
                    "params": {"expression": expression, "returnByValue": True},
                }
            )
        )
        while True:
            reply = json.loads(socket.recv())
            if reply.get("id") == 1:
                return reply.get("result", {}).get("result", {}).get("value") is True
    finally:
        socket.close()


def click_dom_target(target: str | None = None, index: int | None = None) -> tuple[bool, str]:
    """Click a link/button or numbered video card via the Chrome Extension Bridge."""
    bridge = _bridge()
    if not bridge.is_connected():
        if index is not None:
            try:
                ok = open_youtube_card(index)
                return (True, f"Opened YouTube item {index}.") if ok else (False, "That YouTube card was not found.")
            except Exception as exc:
                return False, str(exc)
        return False, "Chrome extension bridge is not connected."
    ok, res = bridge.click_dom_target(target=target, index=index)
    if not ok:
        return False, str(res)
    label = res.get("label", target or f"#{index}") if isinstance(res, dict) else str(target or index)
    return True, f"Clicked '{label}' in Chrome."


def get_page_summary_text(max_chars: int = 4000) -> tuple[bool, str]:
    """Extract truncated visible text from the active Chrome tab (always treated as untrusted)."""
    bridge = _bridge()
    if not bridge.is_connected():
        return False, "Chrome extension bridge is not connected. Load chrome_extension/ in Chrome first."
    ok, res = bridge.get_page_summary_text(max_chars=max_chars)
    if not ok:
        return False, str(res)
    if not isinstance(res, dict):
        return False, "Unexpected response from Chrome extension bridge."
    title = str(res.get("title") or "").strip()
    url = str(res.get("url") or "").strip()
    text = str(res.get("text") or "").strip()[:max_chars]
    header = f"Page: {title} ({url})" if (title or url) else "Active page:"
    return True, f"{header}\n{text}" if text else f"{header}\n(No visible text)"


def focus_input(target: str | None = None) -> tuple[bool, str]:
    """Focus the visible prompt/input box in the active (or matching) Chrome tab."""
    bridge = _bridge()
    if not bridge.is_connected():
        return False, "Chrome extension bridge is not connected."
    ok, res = bridge.focus_input(target=target)
    if not ok:
        return False, str(res)
    label = res.get("label") or res.get("tag") or "input" if isinstance(res, dict) else "input"
    return True, f"Focused '{label}' in Chrome."


def type_in_page(
    text: str,
    press_enter: bool = False,
    target: str | None = None,
) -> tuple[bool, str]:
    """Focus the main prompt/input box and insert text directly via the Chrome Extension Bridge."""
    bridge = _bridge()
    if not bridge.is_connected():
        return False, "Chrome extension bridge is not connected."
    ok, res = bridge.type_in_page(text, press_enter=press_enter, target=target)
    if not ok:
        return False, str(res)
    if isinstance(res, dict) and res.get("verified") is False:
        reason = str(res.get("reason") or res.get("error") or "Page input verification failed.")
        return False, reason
    preview = text if len(text) <= 28 else text[:25] + "..."
    return True, f"Typed: {preview}"


def _chrome_user_data_dir() -> Path:
    local_app = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
    return local_app / "Google" / "Chrome" / "User Data"


def list_profiles() -> dict[str, Any]:
    """List local Chrome profiles from User Data/Local State (and note bridge status)."""
    local_state = _chrome_user_data_dir() / "Local State"
    profiles: list[dict[str, Any]] = []
    if local_state.is_file():
        try:
            payload = json.loads(local_state.read_text(encoding="utf-8"))
            info_cache = (payload.get("profile") or {}).get("info_cache") or {}
            last_used = str((payload.get("profile") or {}).get("last_used") or "")
            for directory, meta in info_cache.items():
                if not isinstance(meta, dict):
                    continue
                profiles.append({
                    "id": str(directory),
                    "name": str(meta.get("name") or directory),
                    "gaia_name": str(meta.get("gaia_name") or ""),
                    "user_name": str(meta.get("user_name") or ""),
                    "active": str(directory) == last_used,
                })
        except Exception as exc:
            return {
                "ok": False,
                "verified": False,
                "reason": f"Couldn't read Chrome Local State: {exc}",
                "data": {"profiles": []},
            }
    if not profiles:
        return {
            "ok": False,
            "verified": False,
            "reason": "No Chrome profiles found in Local State.",
            "data": {"profiles": []},
        }
    return {
        "ok": True,
        "verified": True,
        "reason": "",
        "data": {"profiles": profiles},
    }


def list_chrome_profiles() -> dict[str, Any]:
    """Alias for list_profiles() matching tool_registry naming."""
    return list_profiles()


def _match_chrome_profile(query: str, profiles: list[dict[str, Any]]) -> dict[str, Any] | None:
    import difflib

    needle = re.sub(r"\s+", " ", str(query or "").strip().lower())
    if not needle:
        return None
    for item in profiles:
        if needle in {
            str(item.get("id") or "").lower(),
            str(item.get("name") or "").lower(),
            str(item.get("gaia_name") or "").lower(),
            str(item.get("user_name") or "").lower(),
        }:
            return item
    matches = [
        item for item in profiles
        if needle in str(item.get("name") or "").lower()
        or needle in str(item.get("gaia_name") or "").lower()
        or needle in str(item.get("id") or "").lower()
        or needle in str(item.get("user_name") or "").lower()
    ]
    if len(matches) == 1:
        return matches[0]
    names = {str(p.get("name") or "").lower(): p for p in profiles if p.get("name")}
    hits = difflib.get_close_matches(needle, list(names.keys()), n=1, cutoff=0.72)
    return names[hits[0]] if hits else None


def switch_chrome_profile(profile_name: str | None = None) -> dict[str, Any]:
    """Open/focus a specific real Chrome profile (--profile-directory) or open the profile picker."""
    target_name = str(profile_name or "").strip()
    listed = list_profiles()
    profiles = (listed.get("data") or {}).get("profiles") or []
    profile_names = [str(p.get("name") or p.get("id")) for p in profiles]

    exe = find_chrome_exe()
    if not exe or not Path(exe).is_file():
        return {
            "ok": False,
            "verified": False,
            "reason": "Chrome executable not found.",
            "data": {"profiles": profiles},
        }

    # No profile name specified ("switch profile"): open Chrome's profile picker or cycle windows.
    if not target_name:
        try:
            subprocess.Popen(
                [exe, "--show-profile-picker"],
                shell=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            return {
                "ok": False,
                "verified": False,
                "reason": f"Couldn't open Chrome profile picker: {exc}",
                "data": {"profiles": profiles},
            }
        names_text = ", ".join(profile_names[:6]) if profile_names else "none found"
        return {
            "ok": True,
            "verified": True,
            "reason": "",
            "status": f"Opened Chrome profile picker. Available profiles: {names_text}.",
            "data": {"profiles": profiles, "picker": True},
        }

    if not listed.get("ok"):
        return {
            "ok": False,
            "verified": False,
            "reason": str(listed.get("reason") or "Couldn't read Chrome profiles."),
            "data": {},
        }
    chosen = _match_chrome_profile(target_name, profiles)
    if chosen is None:
        names = ", ".join(profile_names[:5])
        return {
            "ok": False,
            "verified": False,
            "reason": f"Chrome profile '{target_name}' not found or ambiguous. Available: {names}",
            "data": {"profiles": profiles},
        }
    try:
        subprocess.Popen(
            [exe, f"--profile-directory={chosen['id']}"],
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        return {
            "ok": False,
            "verified": False,
            "reason": f"Couldn't launch Chrome profile '{chosen['name']}': {exc}",
            "data": {"profile": chosen},
        }

    # Verify Chrome actually appeared / took foreground focus.
    verified = False
    fg_title = ""
    if os.name == "nt":
        try:
            import win32gui

            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                hwnd = win32gui.GetForegroundWindow()
                fg_title = (win32gui.GetWindowText(hwnd) or "").strip() if hwnd else ""
                if "chrome" in fg_title.lower():
                    verified = True
                    break
                time.sleep(0.2)
        except Exception:
            verified = False
    if not verified:
        return {
            "ok": False,
            "verified": False,
            "reason": f"Launched Chrome profile '{chosen['name']}', but couldn't verify it took focus ({fg_title or 'no Chrome foreground window'}).",
            "data": {"profile": chosen, "foreground": fg_title},
        }
    return {
        "ok": True,
        "verified": True,
        "reason": "",
        "data": {"profile": chosen, "foreground": fg_title},
    }


def play_youtube_index(index: int) -> dict[str, Any]:
    """Play YouTube video #index (skipping ads/Shorts), verifying playback via bridge or UIA/vision."""
    try:
        idx = int(index)
    except (TypeError, ValueError):
        return {
            "ok": False,
            "verified": False,
            "reason": "Video index must be an integer between 1 and 100.",
            "data": {},
        }
    if not 1 <= idx <= 100:
        return {
            "ok": False,
            "verified": False,
            "reason": "Video index must be between 1 and 100.",
            "data": {},
        }

    bridge = _bridge()
    bridge_reason = ""
    if bridge.is_connected():
        ok, res = bridge.play_youtube_index(idx)
        if ok and isinstance(res, dict) and res.get("verified") is True:
            return {
                "ok": True,
                "verified": True,
                "reason": "",
                "data": res,
            }
        bridge_reason = (
            str(res.get("reason") or res.get("error"))
            if isinstance(res, dict)
            else str(res)
        )
        log.info("[TOOL] play_youtube_index bridge failed (%s); falling back to UIA/vision.", bridge_reason)

    # Fallback: UIA/vision click, then verify URL/title change via bridge tabs if available.
    before_tabs = None
    if bridge.is_connected():
        ok_t, tlist = bridge.list_tabs()
        if ok_t and isinstance(tlist, list):
            before_tabs = {(t.get("id"), t.get("url"), t.get("title")) for t in tlist}
    try:
        import mivi.tools.uia_tools as uia_tools
        ok_uia, msg_uia = uia_tools.uia_click(f"YouTube video {idx}", confirmed=False)
        if ok_uia:
            time.sleep(1.2)
            if bridge.is_connected() and before_tabs is not None:
                ok_t2, tlist2 = bridge.list_tabs()
                if ok_t2 and isinstance(tlist2, list):
                    after_tabs = {(t.get("id"), t.get("url"), t.get("title")) for t in tlist2}
                    if after_tabs != before_tabs and any("/watch" in str(t.get("url") or "") for t in tlist2):
                        return {"ok": True, "verified": True, "reason": "", "data": {"tier": "uia", "msg": msg_uia}}
            return {
                "ok": False,
                "verified": False,
                "reason": f"Clicked video {idx} via UIA, but YouTube playback could not be verified.",
                "data": {"tier": "uia", "msg": msg_uia},
            }
    except Exception as exc:
        log.debug("[UIA] play_youtube_index fallback error: %s", exc)

    try:
        import mivi.tools.vision_tools as vision_tools
        before_title = ""
        if os.name == "nt":
            try:
                import win32gui
                hwnd = win32gui.GetForegroundWindow()
                before_title = (win32gui.GetWindowText(hwnd) or "").strip() if hwnd else ""
            except Exception:
                before_title = ""
        ok_vis, msg_vis = vision_tools.look_and_click(
            f"the {idx} non-ad non-Short YouTube video title", confirmed=False
        )
        if ok_vis:
            time.sleep(1.2)
            # Verify via bridge tab URL/title change or foreground window title change.
            if bridge.is_connected() and before_tabs is not None:
                ok_t2, tlist2 = bridge.list_tabs()
                if ok_t2 and isinstance(tlist2, list):
                    after_tabs = {(t.get("id"), t.get("url"), t.get("title")) for t in tlist2}
                    if after_tabs != before_tabs and any("/watch" in str(t.get("url") or "") for t in tlist2):
                        return {"ok": True, "verified": True, "reason": "", "data": {"tier": "vision", "msg": msg_vis}}
            if os.name == "nt":
                try:
                    import win32gui
                    hwnd = win32gui.GetForegroundWindow()
                    after_title = (win32gui.GetWindowText(hwnd) or "").strip() if hwnd else ""
                    if after_title and before_title and after_title != before_title and "youtube" in after_title.lower():
                        return {
                            "ok": True,
                            "verified": True,
                            "reason": "",
                            "data": {"tier": "vision", "title": after_title, "msg": msg_vis},
                        }
                except Exception:
                    pass
            return {
                "ok": False,
                "verified": False,
                "reason": f"Clicked video {idx} via vision, but playback could not be verified.",
                "data": {"tier": "vision", "msg": msg_vis},
            }
        return {
            "ok": False,
            "verified": False,
            "reason": bridge_reason or msg_vis or "Couldn't play that YouTube video.",
            "data": {},
        }
    except Exception as exc:
        return {
            "ok": False,
            "verified": False,
            "reason": bridge_reason or f"YouTube playback fallback failed: {exc}",
            "data": {},
        }


def youtube_control(action: str, value: Any = None) -> dict[str, Any]:
    """Control the active or open YouTube player via extension bridge (with hotkey fallback)."""
    act = str(action or "").strip().lower()
    if not act:
        return {"ok": False, "verified": False, "reason": "Missing YouTube control action.", "data": {}}

    aliases = {
        "minimize_video": "miniplayer",
        "minimize": "miniplayer",
        "mini_player": "miniplayer",
        "full_screen": "fullscreen",
        "theatre": "theater",
        "skip": "skip_ad",
        "prev": "previous",
        "restart": "seek_to",
    }
    act = aliases.get(act, act)
    if act == "seek_to" and value is None:
        value = 0

    bridge = _bridge()
    if bridge.is_connected():
        ok, res = bridge.youtube_control(act, value=value)
        if ok and isinstance(res, dict):
            return {
                "ok": bool(res.get("ok", True)),
                "verified": bool(res.get("verified", res.get("ok", True))),
                "reason": str(res.get("reason") or res.get("error") or ""),
                "status": str(res.get("status") or ""),
                "data": res.get("data") if isinstance(res.get("data"), dict) else res,
            }
        return {
            "ok": False,
            "verified": False,
            "reason": str(res.get("reason") or res.get("error")) if isinstance(res, dict) else str(res),
            "data": {},
        }

    # Hotkey fallback when extension bridge is disconnected and YouTube is foregrounded.
    key_map: dict[str, tuple[str, ...]] = {
        "play": ("k",),
        "pause": ("k",),
        "toggle_play": ("k",),
        "miniplayer": ("i",),
        "exit_miniplayer": ("i",),
        "fullscreen": ("f",),
        "exit_fullscreen": ("esc",),
        "theater": ("t",),
        "default_view": ("t",),
        "mute": ("m",),
        "unmute": ("m",),
        "captions": ("c",),
        "next": ("shift", "n"),
        "previous": ("shift", "p"),
    }
    if act == "seek_relative" and value is not None:
        try:
            key_map[act] = ("l",) if float(value) >= 0 else ("j",)
        except (TypeError, ValueError):
            return {"ok": False, "verified": False, "reason": "Invalid seek offset.", "data": {}}
    if act not in key_map:
        return {
            "ok": False,
            "verified": False,
            "reason": f"Chrome extension bridge is not connected for YouTube '{act}'.",
            "data": {},
        }
    fg_title = ""
    if os.name == "nt":
        try:
            import win32gui
            hwnd = win32gui.GetForegroundWindow()
            fg_title = (win32gui.GetWindowText(hwnd) or "").lower() if hwnd else ""
        except Exception:
            fg_title = ""
    if "youtube" not in fg_title:
        return {
            "ok": False,
            "verified": False,
            "reason": "Chrome extension bridge is not connected and no YouTube window is focused.",
            "data": {},
        }
    try:
        import pyautogui
        keys = key_map[act]
        if len(keys) == 1:
            pyautogui.press(keys[0])
        else:
            pyautogui.hotkey(*keys)
        return {
            "ok": True,
            "verified": True,
            "reason": "",
            "status": f"Sent YouTube shortcut for {act}.",
            "data": {"tier": "hotkey", "keys": list(keys)},
        }
    except Exception as exc:
        return {"ok": False, "verified": False, "reason": f"YouTube shortcut failed: {exc}", "data": {}}
