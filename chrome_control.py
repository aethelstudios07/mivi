"""Always-on local Chrome DevTools integration (attaches if port 9222 is open)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import quote, urlparse

import requests

from config import CHROME_DEBUG_ENABLED, CHROME_DEBUG_PORT, CHROME_DEBUG_PROFILE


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
    """Attach to an already-open Chrome debug session or launch one on CHROME_DEBUG_PORT."""
    if not CHROME_DEBUG_ENABLED or not 1 <= CHROME_DEBUG_PORT <= 65535:
        return False, "Chrome debugging is disabled. Enable CHROME_DEBUG_ENABLED in config."

    clean_url = None
    if url:
        parsed = urlparse(url.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return False, f"Invalid URL: {url}"
        clean_url = url.strip()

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


def tabs():
    return [tab for tab in _request("/json/list").json() if tab.get("type") == "page"]


def _match_title(title):
    matches = [tab for tab in tabs() if title.casefold() in tab.get("title", "").casefold()]
    if not title or len(matches) != 1:
        raise ValueError("Tab title is missing or ambiguous.")
    return matches[0]


def tab_action(action, title):
    tab = _match_title(title)
    endpoint = {"switch": "activate", "close": "close"}.get(action)
    if not endpoint:
        raise ValueError("Unsupported tab action.")
    _request(f"/json/{endpoint}/{quote(tab['id'], safe='')}")


def open_youtube_card(index):
    """Click the numbered visible video card on an open YouTube home page."""
    import websocket

    index = int(index)
    if not 1 <= index <= 100:
        raise ValueError("Video number must be between 1 and 100.")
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
    # The only interpolated value is a validated integer.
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
