"""Chrome control with 3-tier priority: Extension Bridge -> Existing CDP -> Keyboard fallback."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import requests

import config as _cfg
from config import CHROME_DEBUG_ENABLED, CHROME_DEBUG_PORT, CHROME_DEBUG_PROFILE
from logger_setup import get_logger

log = get_logger("chrome")


def _bridge():
    import chrome_bridge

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
    preview = text if len(text) <= 28 else text[:25] + "..."
    return True, f"Typed: {preview}"
