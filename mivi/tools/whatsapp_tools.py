"""On-demand WhatsApp Web automation over local Chrome DevTools Protocol.

Zero extra Python packages and zero idle RAM: Chrome/Edge is launched only when
a WhatsApp command runs, using the persistent profile in ``WA_PROFILE_DIR`` so
the QR code only needs to be scanned once.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pygetwindow as gw
import requests

from mivi.core.config import CHROME_DEBUG_PORT, WA_CHROME_PATH, WA_DEBUG_PORT, WA_PROFILE_DIR

WA_URL = "https://web.whatsapp.com"
_WA_HOST = "web.whatsapp.com"
_LAUNCH_TIMEOUT_SECONDS = 25.0
_READY_TIMEOUT_SECONDS = 20.0
_SEARCH_TIMEOUT_SECONDS = 5.0
_HEADER_TIMEOUT_SECONDS = 4.0
_MAX_TEXT_LENGTH = 4000

_wa_lock = threading.RLock()
_last_draft: dict[str, str] | None = None

# ---------------------------------------------------------------------------
# Public draft state helpers (used by tools.py for "send that WhatsApp message")
# ---------------------------------------------------------------------------


def get_last_draft() -> dict[str, str] | None:
    """Return a copy of the most recent successful draft, or None."""
    with _wa_lock:
        return dict(_last_draft) if _last_draft else None


def clear_last_draft() -> None:
    """Forget the cached draft."""
    global _last_draft
    with _wa_lock:
        _last_draft = None


def _set_last_draft(contact: str, text: str) -> None:
    global _last_draft
    with _wa_lock:
        _last_draft = {"contact": contact, "text": text}


# ---------------------------------------------------------------------------
# Browser discovery, launch & window focus
# ---------------------------------------------------------------------------


def _find_browser_exe() -> tuple[str | None, str | None]:
    """Return (executable_path, error_message)."""
    override = (WA_CHROME_PATH or "").strip()
    if override:
        path = Path(os.path.expandvars(os.path.expanduser(override)))
        if path.is_file():
            return str(path), None
        return None, f"WA_CHROME_PATH does not exist: {override}"

    prog_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    prog_x86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    candidates = (
        prog_files / "Google" / "Chrome" / "Application" / "chrome.exe",
        prog_x86 / "Google" / "Chrome" / "Application" / "chrome.exe",
        local_app / "Google" / "Chrome" / "Application" / "chrome.exe",
        prog_x86 / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        prog_files / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate), None
    return None, "Chrome or Edge executable not found. Set WA_CHROME_PATH in .env."


def _cdp_request(path: str, timeout: float = 1.0) -> requests.Response:
    if not 1 <= WA_DEBUG_PORT <= 65535:
        raise RuntimeError(f"Invalid WA_DEBUG_PORT: {WA_DEBUG_PORT}")
    with requests.Session() as session:
        session.trust_env = False
        response = session.get(
            f"http://127.0.0.1:{WA_DEBUG_PORT}{path}",
            timeout=timeout,
            allow_redirects=False,
        )
        response.raise_for_status()
        return response


def _find_wa_tab() -> dict[str, Any] | None:
    """Return the WhatsApp Web CDP page target on WA_DEBUG_PORT, or None."""
    tabs = [t for t in _cdp_request("/json/list").json() if t.get("type") == "page"]
    for tab in tabs:
        parsed = urlparse(tab.get("url", ""))
        if parsed.hostname == _WA_HOST:
            return tab
    return None


def _is_cdp_listening() -> bool:
    try:
        _cdp_request("/json/version", timeout=0.6)
        return True
    except Exception:
        return False


def _validate_ws_url(address: str) -> str:
    parsed = urlparse(address or "")
    if (
        parsed.scheme != "ws"
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or parsed.port != WA_DEBUG_PORT
        or not parsed.path.startswith("/devtools/page/")
    ):
        raise RuntimeError("Invalid local WhatsApp debugger address.")
    return address


def _force_foreground(win: Any) -> None:
    """Bring a window cleanly to the foreground on Windows."""
    hwnd = getattr(win, "_hWnd", None)
    try:
        if win.isMinimized:
            win.restore()
            time.sleep(0.08)
    except Exception:
        pass
    if hwnd and os.name == "nt":
        user32 = ctypes.windll.user32
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        try:
            win.activate()
            return
        except Exception:
            pass
        try:
            user32.keybd_event(0x12, 0, 0, 0)  # VK_MENU
            user32.SetForegroundWindow(hwnd)
            user32.keybd_event(0x12, 0, 0x0002, 0)  # KEYEVENTF_KEYUP
            return
        except Exception:
            pass
    try:
        win.activate()
    except Exception:
        pass


def _focus_wa_web_window() -> bool:
    """Focus the WhatsApp Web browser window if present."""
    try:
        for win in gw.getAllWindows():
            title = (win.title or "").strip().lower()
            if not title or title == "mivi":
                continue
            if "whatsapp web" in title or (
                "whatsapp" in title and ("chrome" in title or "edge" in title)
            ):
                _force_foreground(win)
                return True
            if title == "whatsapp":
                _force_foreground(win)
                return True
    except Exception:
        pass
    return False


def _launch_wa_browser() -> tuple[bool, str]:
    """Launch Chrome/Edge in lightweight app mode with the persistent WhatsApp profile."""
    if WA_DEBUG_PORT == CHROME_DEBUG_PORT:
        return False, (
            f"WA_DEBUG_PORT ({WA_DEBUG_PORT}) matches CHROME_DEBUG_PORT; "
            "set a separate WA_DEBUG_PORT in .env."
        )
    exe, err = _find_browser_exe()
    if err or not exe:
        return False, err or "Browser executable not found."

    WA_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [
        exe,
        f"--app={WA_URL}",
        f"--user-data-dir={WA_PROFILE_DIR.resolve()}",
        "--remote-debugging-address=127.0.0.1",
        f"--remote-debugging-port={WA_DEBUG_PORT}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-sync",
        "--disable-default-apps",
        "--disable-component-update",
        "--disable-features=Translate",
    ]
    try:
        subprocess.Popen(
            cmd,
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True, "Launched WhatsApp Web."
    except OSError as exc:
        return False, f"Couldn't launch browser for WhatsApp Web: {exc}"


def _ensure_wa_target() -> tuple[dict[str, Any] | None, bool, str | None]:
    """Ensure WhatsApp Web is running and return (cdp_tab, freshly_launched, error)."""
    if _is_cdp_listening():
        try:
            tab = _find_wa_tab()
        except Exception as exc:
            return None, False, f"Couldn't inspect WhatsApp Web debugger: {exc}"
        if tab is not None:
            return tab, False, None
        return None, False, (
            f"Port {WA_DEBUG_PORT} is already used by another browser session "
            "without WhatsApp Web open."
        )

    ok, msg = _launch_wa_browser()
    if not ok:
        return None, False, msg

    deadline = time.monotonic() + _LAUNCH_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        try:
            tab = _find_wa_tab()
            if tab is not None:
                return tab, True, None
        except Exception:
            pass
        time.sleep(0.35)
    return None, True, (
        "WhatsApp Web did not finish starting. If another window is using "
        f"{WA_PROFILE_DIR.name}, close it and try again."
    )


# ---------------------------------------------------------------------------
# Minimal Chrome DevTools Protocol client (websocket-client)
# ---------------------------------------------------------------------------


class _CDPClient:
    """Short-lived CDP session closed immediately after each tool call."""

    def __init__(self, ws_url: str, timeout: float = 8.0) -> None:
        import websocket

        self._ws = websocket.create_connection(
            _validate_ws_url(ws_url),
            timeout=timeout,
            suppress_origin=True,
            http_no_proxy=["127.0.0.1", "localhost"],
            redirect_limit=0,
        )
        self._next_id = 0

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self._next_id += 1
        req_id = self._next_id
        payload: dict[str, Any] = {"id": req_id, "method": method}
        if params:
            payload["params"] = params
        self._ws.send(json.dumps(payload))
        while True:
            reply = json.loads(self._ws.recv())
            if reply.get("id") != req_id:
                continue
            if "error" in reply:
                err = reply["error"]
                detail = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                raise RuntimeError(f"CDP {method} failed: {detail}")
            return reply.get("result") or {}

    def evaluate(self, expression: str, await_promise: bool = False) -> Any:
        result = self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": await_promise,
            },
        )
        if result.get("exceptionDetails"):
            exc = result["exceptionDetails"]
            text = exc.get("text") or "JavaScript evaluation error"
            raise RuntimeError(text)
        return result.get("result", {}).get("value")

    def press_backspace(self) -> None:
        self.call(
            "Input.dispatchKeyEvent",
            {"type": "keyDown", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8},
        )
        self.call(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "key": "Backspace", "code": "Backspace", "windowsVirtualKeyCode": 8},
        )

    def press_escape(self) -> None:
        self.call(
            "Input.dispatchKeyEvent",
            {"type": "keyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27},
        )
        self.call(
            "Input.dispatchKeyEvent",
            {"type": "keyUp", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27},
        )

    def insert_text(self, text: str, multiline_shift_enter: bool = False) -> None:
        if not multiline_shift_enter or "\n" not in text:
            self.call("Input.insertText", {"text": text.replace("\r\n", " ").replace("\n", " ")})
            return
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        for idx, line in enumerate(lines):
            if line:
                self.call("Input.insertText", {"text": line})
            if idx < len(lines) - 1:
                # Shift+Enter inserts a newline inside WhatsApp Web without sending.
                self.call(
                    "Input.dispatchKeyEvent",
                    {
                        "type": "keyDown",
                        "key": "Shift",
                        "code": "ShiftLeft",
                        "windowsVirtualKeyCode": 16,
                        "modifiers": 8,
                    },
                )
                self.call(
                    "Input.dispatchKeyEvent",
                    {
                        "type": "keyDown",
                        "key": "Enter",
                        "code": "Enter",
                        "windowsVirtualKeyCode": 13,
                        "modifiers": 8,
                    },
                )
                self.call(
                    "Input.dispatchKeyEvent",
                    {
                        "type": "keyUp",
                        "key": "Enter",
                        "code": "Enter",
                        "windowsVirtualKeyCode": 13,
                        "modifiers": 8,
                    },
                )
                self.call(
                    "Input.dispatchKeyEvent",
                    {
                        "type": "keyUp",
                        "key": "Shift",
                        "code": "ShiftLeft",
                        "windowsVirtualKeyCode": 16,
                        "modifiers": 0,
                    },
                )

    def close(self) -> None:
        try:
            self._ws.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Semantic DOM scripts (no obfuscated WhatsApp CSS class names)
# ---------------------------------------------------------------------------

_JS_CHECK_STATE = r"""(() => {
  const isVisible = (el) => !!el && el.getClientRects().length > 0;
  const searchBox = document.querySelector(
    'input[aria-label*="search" i], [role="textbox"][aria-label*="search" i], ' +
    '[title*="search input" i], input[placeholder*="search" i]'
  );
  const chatList = document.querySelector('[aria-label*="chat list" i], #pane-side, [role="grid"]');
  const composer = document.querySelector(
    'footer [contenteditable="true"][role="textbox"], footer [aria-label*="type a message" i]'
  );
  if (isVisible(chatList) || isVisible(composer) || isVisible(searchBox)) {
    return "ready";
  }
  const qrCanvas = document.querySelector(
    'canvas[aria-label*="scan" i], canvas[aria-label*="qr" i], [data-ref] canvas'
  );
  const bodyText = (document.body ? document.body.innerText : "") || "";
  if (
    isVisible(qrCanvas) ||
    /scan (?:this )?qr code|link a device|steps to log in|log in to whatsapp web|use whatsapp on your computer/i.test(bodyText)
  ) {
    return "qr_required";
  }
  if (
    document.querySelector('[role="progressbar"]') ||
    /loading your chats|downloading messages|organizing messages/i.test(bodyText)
  ) {
    return "loading";
  }
  return "loading";
})()"""


def _js_get_active_header() -> str:
    return r"""(() => {
  const main = document.querySelector('main, #main');
  if (!main) return "";
  const header = main.querySelector('header');
  if (!header) return "";
  const titleEl =
    header.querySelector('span[dir="auto"][title]') ||
    header.querySelector('[role="button"] span[dir="auto"]') ||
    header.querySelector('span[dir="auto"]') ||
    header.querySelector('h1, h2');
  return titleEl ? (titleEl.getAttribute('title') || titleEl.textContent || "").trim() : "";
})()"""


def _js_focus_search_box() -> str:
    return r"""(() => {
  const isVisible = (el) => !!el && el.getClientRects().length > 0;
  const inMain = (el) => !!el.closest('main, #main');
  const selectors = [
    '[aria-label*="search input textbox" i]',
    '[aria-label*="search or start" i]',
    'input[aria-label*="search" i]',
    '[role="textbox"][aria-label*="search" i]',
    '[title*="search input" i]',
    'input[placeholder*="search" i]',
    '#side [contenteditable="true"][role="textbox"]',
    '#side input[type="text"]',
    'aside [contenteditable="true"][role="textbox"]',
  ];
  for (const sel of selectors) {
    const matches = [...document.querySelectorAll(sel)].filter((el) => isVisible(el) && !inMain(el));
    if (matches.length) {
      const box = matches[0];
      box.focus();
      if (box.isContentEditable) {
        const range = document.createRange();
        range.selectNodeContents(box);
        const selObj = window.getSelection();
        selObj.removeAllRanges();
        selObj.addRange(range);
      } else if (typeof box.select === 'function') {
        box.select();
      }
      return { ok: true, isContentEditable: !!box.isContentEditable };
    }
  }
  const searchBtn = [...document.querySelectorAll('button[aria-label*="search" i], [role="button"][aria-label*="search" i]')]
    .find((el) => isVisible(el) && !inMain(el));
  if (searchBtn) {
    searchBtn.click();
    return { ok: false, clickedButton: true };
  }
  return { ok: false, clickedButton: false };
})()"""


def _js_click_matching_chat(query: str) -> str:
    args = json.dumps({"query": query})
    return f"""(() => {{
  const ARGS = {args};
  const norm = (s) => (s || "").replace(/\\s+/g, " ").trim().toLowerCase();
  const target = norm(ARGS.query);
  if (!target) return {{ status: "empty" }};
  const isVisible = (el) => !!el && el.getClientRects().length > 0;
  const sideRoot =
    document.querySelector('[aria-label*="search results" i]') ||
    document.querySelector('[aria-label*="chat list" i]') ||
    document.querySelector('#pane-side') ||
    document.querySelector('#side') ||
    document.querySelector('aside') ||
    document.body;

  const rows = [...sideRoot.querySelectorAll('[role="listitem"], [role="row"]')]
    .filter((el) => isVisible(el) && !el.closest('main, #main'));

  const skipHeaders = new Set(["chats", "messages", "contacts", "groups", "channels", "archived"]);
  const seen = new Set();
  const exact = [];
  const partial = [];

  for (const row of rows) {{
    const candidates = [
      ...row.querySelectorAll('span[dir="auto"][title], [role="gridcell"] span[title], span[title], [role="gridcell"] span[dir="auto"]'),
    ];
    let title = "";
    for (const el of candidates) {{
      const t = (el.getAttribute('title') || el.textContent || "").replace(/\\s+/g, " ").trim();
      if (!t || skipHeaders.has(t.toLowerCase())) continue;
      if (/^\\d{{1,2}}:\\d{{2}}(?:\\s*[ap]m)?$/i.test(t) || t === "Yesterday" || t === "Today") continue;
      title = t;
      break;
    }}
    if (!title) continue;
    const nt = norm(title);
    if (seen.has(nt)) continue;
    const clickTarget = row.querySelector('[role="gridcell"], [tabindex="0"], [tabindex="-1"]') || row;
    if (nt === target) {{
      exact.push({{ title, el: clickTarget }});
      seen.add(nt);
    }} else if (nt.includes(target)) {{
      partial.push({{ title, el: clickTarget }});
      seen.add(nt);
    }}
  }}

  if (exact.length === 1) {{
    exact[0].el.scrollIntoView({{ block: "nearest" }});
    exact[0].el.click();
    return {{ status: "clicked", title: exact[0].title }};
  }}
  if (exact.length > 1) {{
    return {{ status: "ambiguous", matches: exact.slice(0, 5).map((m) => m.title) }};
  }}
  if (partial.length === 1) {{
    partial[0].el.scrollIntoView({{ block: "nearest" }});
    partial[0].el.click();
    return {{ status: "clicked", title: partial[0].title }};
  }}
  if (partial.length > 1) {{
    return {{ status: "ambiguous", matches: partial.slice(0, 5).map((m) => m.title) }};
  }}
  return {{ status: "not_found" }};
}})()"""


def _js_clear_search_box() -> str:
    return r"""(() => {
  const btn = [...document.querySelectorAll(
    'button[aria-label*="cancel search" i], [role="button"][aria-label*="cancel search" i], ' +
    'button[aria-label*="clear search" i], [role="button"][aria-label*="clear search" i]'
  )].find((el) => el.getClientRects().length > 0 && !el.closest('main, #main'));
  if (btn) {
    btn.click();
    return true;
  }
  return false;
})()"""


def _js_read_messages(count: int) -> str:
    args = json.dumps({"count": count})
    return f"""(() => {{
  const ARGS = {args};
  const main = document.querySelector('main, #main');
  if (!main) return {{ ok: false, error: "No WhatsApp chat is currently open." }};

  const header = main.querySelector('header');
  const titleEl = header && (
    header.querySelector('span[dir="auto"][title]') ||
    header.querySelector('[role="button"] span[dir="auto"]') ||
    header.querySelector('span[dir="auto"]')
  );
  const chatTitle = titleEl ? (titleEl.getAttribute('title') || titleEl.textContent || "").trim() : "Chat";

  const parsePrePlain = (raw) => {{
    const m = /^\\[([^\\]]+)\\]\\s*([^:]+):\\s*$/.exec(raw || "");
    return m ? {{ time: m[1].trim(), sender: m[2].trim() }} : {{ time: "", sender: "" }};
  }};

  const mediaLabel = (node) => {{
    const tagged = node.querySelector(
      '[aria-label*="voice message" i], [aria-label*="audio" i], [aria-label*="video" i], ' +
      '[aria-label*="picture" i], [aria-label*="photo" i], [aria-label*="sticker" i], ' +
      '[aria-label*="document" i], img[alt]'
    );
    if (!tagged) return "";
    const label = (tagged.getAttribute('aria-label') || tagged.getAttribute('alt') || "").trim();
    return label ? `[${{label}}]` : "";
  }};

  const isOutgoing = (row) => {{
    if (!row) return false;
    if (row.querySelector('[aria-label^="You:" i]')) return true;
    const statusIcon = row.querySelector(
      'span[aria-label="Sent" i], span[aria-label="Delivered" i], ' +
      'span[aria-label="Read" i], span[aria-label="Pending" i], ' +
      'span[aria-label^="Sent " i], span[aria-label^="Delivered " i], ' +
      'span[aria-label^="Read " i], span[aria-label^="Pending " i], ' +
      '[data-icon^="msg-check"], [data-icon^="msg-dblcheck"]'
    );
    return !!statusIcon;
  }};

  const rows = [...main.querySelectorAll('[role="row"]')];
  const entries = [];
  const candidates = rows.length ? rows : [...main.querySelectorAll('[data-pre-plain-text]')];

  for (const row of candidates) {{
    const preNode = row.matches('[data-pre-plain-text]')
      ? row
      : row.querySelector('[data-pre-plain-text]');
    let sender = "";
    let time = "";
    let text = "";

    if (preNode) {{
      const meta = parsePrePlain(preNode.getAttribute('data-pre-plain-text'));
      sender = meta.sender;
      time = meta.time;
      const textParts = [...preNode.querySelectorAll('span[dir="auto"], span[dir="ltr"], span[dir="rtl"]')]
        .filter((s) => !s.closest('[aria-hidden="true"]'))
        .map((s) => (s.innerText || s.textContent || "").trim())
        .filter(Boolean);
      text = textParts.length ? textParts[0] : (preNode.innerText || "").trim();
    }} else {{
      const ariaLead = row.querySelector('[aria-label$=":"]');
      if (ariaLead) {{
        sender = (ariaLead.getAttribute('aria-label') || "").replace(/:$/, "").trim();
      }}
      const textEl = row.querySelector('span[dir="auto"], span[dir="ltr"], span[dir="rtl"]');
      text = textEl ? (textEl.innerText || textEl.textContent || "").trim() : "";
    }}

    if (!text) {{
      text = mediaLabel(row);
    }}
    if (!text) continue;
    if (/^(today|yesterday|monday|tuesday|wednesday|thursday|friday|saturday|sunday)$/i.test(text)) continue;

    if (!sender) {{
      sender = isOutgoing(row) ? "You" : chatTitle;
    }} else if (isOutgoing(row) && sender.toLowerCase() !== "you") {{
      sender = "You";
    }}
    text = text.replace(/\\s+/g, " ").trim();
    entries.push({{ sender, text, time }});
  }}

  const last = entries.slice(-ARGS.count);
  return {{ ok: true, chat: chatTitle, messages: last }};
}})()"""


def _js_focus_composer(select_all: bool = True) -> str:
    flag = "true" if select_all else "false"
    return f"""(() => {{
  const isVisible = (el) => !!el && el.getClientRects().length > 0;
  const main = document.querySelector('main, #main');
  if (!main) return {{ ok: false, error: "No WhatsApp chat is currently open." }};
  const selectors = [
    'footer [contenteditable="true"][role="textbox"]',
    'footer [aria-label*="type a message" i]',
    'footer [aria-label*="type to" i]',
    'footer [aria-placeholder*="type a message" i]',
    'footer [contenteditable="true"]',
  ];
  for (const sel of selectors) {{
    const box = [...main.querySelectorAll(sel)].find(isVisible);
    if (box) {{
      box.focus();
      if ({flag}) {{
        const range = document.createRange();
        range.selectNodeContents(box);
        const selObj = window.getSelection();
        selObj.removeAllRanges();
        selObj.addRange(range);
      }}
      return {{ ok: true, text: (box.innerText || box.textContent || "").trim() }};
    }}
  }}
  return {{ ok: false, error: "Message input box was not found in the open chat." }};
}})()"""


def _js_read_composer() -> str:
    return r"""(() => {
  const main = document.querySelector('main, #main');
  if (!main) return null;
  const box = main.querySelector('footer [contenteditable="true"][role="textbox"], footer [contenteditable="true"]');
  if (!box) return null;
  return (box.innerText || box.textContent || "").replace(/\r\n/g, "\n").trim();
})()"""


def _js_click_send_button() -> str:
    return r"""(() => {
  const isVisible = (el) => !!el && el.getClientRects().length > 0;
  const main = document.querySelector('main, #main');
  if (!main) return false;
  const selectors = [
    'footer button[aria-label="Send"]',
    'footer [role="button"][aria-label="Send"]',
    'footer button[aria-label*="send" i]',
    'footer [role="button"][aria-label*="send" i]',
  ];
  for (const sel of selectors) {
    const btn = [...main.querySelectorAll(sel)].find((el) => {
      if (!isVisible(el)) return false;
      const label = (el.getAttribute('aria-label') || "").toLowerCase();
      return !label.includes('voice') && !label.includes('audio') && !label.includes('sticker');
    });
    if (btn) {
      btn.click();
      return true;
    }
  }
  return false;
})()"""


def _js_click_call_button(video: bool) -> str:
    args = json.dumps({"video": bool(video)})
    return f"""(() => {{
  const ARGS = {args};
  const isVisible = (el) => !!el && el.getClientRects().length > 0;
  const main = document.querySelector('main, #main');
  if (!main) return {{ ok: false, reason: "no_chat" }};
  const header = main.querySelector('header');
  if (!header) return {{ ok: false, reason: "no_header" }};
  const buttons = [...header.querySelectorAll('button[aria-label], [role="button"][aria-label]')]
    .filter(isVisible);
  for (const btn of buttons) {{
    const label = (btn.getAttribute('aria-label') || "").trim().toLowerCase();
    if (ARGS.video) {{
      if (label.includes("video call") || label === "video") {{
        btn.click();
        return {{ ok: true, label }};
      }}
    }} else {{
      if (
        (label.includes("voice call") || label.includes("audio call") || label === "call") &&
        !label.includes("video")
      ) {{
        btn.click();
        return {{ ok: true, label }};
      }}
    }}
  }}
  return {{ ok: false, reason: "button_not_found" }};
}})()"""


# ---------------------------------------------------------------------------
# Internal session & matching helpers
# ---------------------------------------------------------------------------


def _header_matches(header_title: str, query: str) -> bool:
    h = re.sub(r"\s+", " ", (header_title or "")).strip().casefold()
    q = re.sub(r"\s+", " ", (query or "")).strip().casefold()
    return bool(h and q and (h == q or q in h))


def _normalize_text_for_compare(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "")).strip()


def _wait_until_ready(cdp: _CDPClient, freshly_launched: bool) -> tuple[bool, str]:
    timeout = _READY_TIMEOUT_SECONDS if freshly_launched else 4.0
    deadline = time.monotonic() + timeout
    last_state = "loading"
    while time.monotonic() < deadline:
        last_state = cdp.evaluate(_JS_CHECK_STATE) or "loading"
        if last_state == "ready":
            return True, "ready"
        if last_state == "qr_required":
            _focus_wa_web_window()
            return False, (
                "WhatsApp Web needs QR login. Scan the QR code in the WhatsApp Web "
                "window, then try again."
            )
        time.sleep(0.4)
    _focus_wa_web_window()
    if last_state == "qr_required":
        return False, (
            "WhatsApp Web needs QR login. Scan the QR code in the WhatsApp Web "
            "window, then try again."
        )
    return False, (
        "WhatsApp Web is still loading. Wait a moment for chats to appear "
        "(or scan the QR code if shown), then try again."
    )


def _open_chat_on_cdp(cdp: _CDPClient, contact_or_group: str) -> tuple[bool, str]:
    """Open the requested contact/group thread; returns (ok, resolved_title_or_error)."""
    query = re.sub(r"\s+", " ", (contact_or_group or "")).strip()
    if not query:
        return False, "Please specify a contact or group name."

    current_header = (cdp.evaluate(_js_get_active_header()) or "").strip()
    if current_header and _normalize_text_for_compare(current_header).casefold() == query.casefold():
        return True, current_header

    focused = cdp.evaluate(_js_focus_search_box()) or {}
    if not focused.get("ok") and focused.get("clickedButton"):
        time.sleep(0.25)
        focused = cdp.evaluate(_js_focus_search_box()) or {}
    if not focused.get("ok"):
        return False, "Couldn't find the WhatsApp Web search box. UI may have changed."

    cdp.press_backspace()
    cdp.insert_text(query, multiline_shift_enter=False)

    deadline = time.monotonic() + _SEARCH_TIMEOUT_SECONDS
    outcome: dict[str, Any] = {"status": "not_found"}
    while time.monotonic() < deadline:
        outcome = cdp.evaluate(_js_click_matching_chat(query)) or {"status": "not_found"}
        if outcome.get("status") in {"clicked", "ambiguous"}:
            break
        time.sleep(0.25)

    status = outcome.get("status")
    if status == "ambiguous":
        choices = ", ".join(outcome.get("matches") or [])
        cdp.evaluate(_js_clear_search_box())
        return False, f"Multiple chats match '{query}': {choices}. Please be more specific."
    if status != "clicked":
        cdp.evaluate(_js_clear_search_box())
        return False, f"No WhatsApp chat found matching '{query}'."

    expected_title = (outcome.get("title") or query).strip()
    header_deadline = time.monotonic() + _HEADER_TIMEOUT_SECONDS
    resolved_header = ""
    while time.monotonic() < header_deadline:
        resolved_header = (cdp.evaluate(_js_get_active_header()) or "").strip()
        if _header_matches(resolved_header, expected_title) or _header_matches(resolved_header, query):
            break
        time.sleep(0.2)

    cdp.evaluate(_js_clear_search_box())
    if not resolved_header or not (
        _header_matches(resolved_header, expected_title) or _header_matches(resolved_header, query)
    ):
        return False, f"Opened search result for '{query}', but couldn't confirm the active chat header."
    return True, resolved_header


def _with_wa_session(callback):
    """Acquire lock, ensure WhatsApp Web is open & logged in, run callback(cdp), close socket."""
    with _wa_lock:
        tab, freshly_launched, err = _ensure_wa_target()
        if err or not tab:
            return False, err or "WhatsApp Web is unavailable."
        _focus_wa_web_window()
        ws_url = tab.get("webSocketDebuggerUrl", "")
        if not ws_url:
            return False, "WhatsApp Web debugger URL is unavailable."
        cdp = _CDPClient(ws_url)
        try:
            ready, msg = _wait_until_ready(cdp, freshly_launched)
            if not ready:
                return False, msg
            return callback(cdp)
        except Exception as exc:
            return False, f"WhatsApp Web error: {exc}"
        finally:
            cdp.close()


def _fill_composer(cdp: _CDPClient, text: str) -> tuple[bool, str]:
    focused = cdp.evaluate(_js_focus_composer(select_all=True)) or {}
    if not focused.get("ok"):
        return False, focused.get("error") or "Message input box was not found."
    if focused.get("text"):
        cdp.press_backspace()
    cdp.insert_text(text, multiline_shift_enter=True)
    time.sleep(0.15)
    actual = cdp.evaluate(_js_read_composer())
    if actual is None or _normalize_text_for_compare(actual) != _normalize_text_for_compare(text):
        return False, "Couldn't verify the text inside the WhatsApp message box."
    return True, actual


def _has_native_whatsapp_app() -> bool:
    """Return True if a standalone WhatsApp Desktop window or Store package exists."""
    try:
        for win in gw.getAllWindows():
            title = (win.title or "").strip().lower()
            if title == "whatsapp":
                return True
    except Exception:
        pass
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        packages = Path(local_app) / "Packages"
        if packages.is_dir():
            try:
                return any(
                    entry.is_dir() and "whatsapp" in entry.name.lower()
                    for entry in packages.iterdir()
                )
            except OSError:
                return False
    return False


def _focus_native_whatsapp_app() -> tuple[bool, str]:
    """Focus an open WhatsApp Desktop window or launch it via whatsapp: URI."""
    try:
        for win in gw.getAllWindows():
            title = (win.title or "").strip().lower()
            if title == "whatsapp":
                _force_foreground(win)
                return True, "Focused WhatsApp desktop app."
    except Exception:
        pass

    if not _has_native_whatsapp_app():
        return False, "WhatsApp desktop app is not installed."

    try:
        os.startfile("whatsapp:")
    except OSError as exc:
        return False, f"Couldn't launch WhatsApp desktop app: {exc}"

    deadline = time.monotonic() + 4.0
    while time.monotonic() < deadline:
        try:
            for win in gw.getAllWindows():
                if (win.title or "").strip().lower() == "whatsapp":
                    _force_foreground(win)
                    return True, "Focused WhatsApp desktop app."
        except Exception:
            pass
        time.sleep(0.25)
    return True, "Launched WhatsApp desktop app."


# ---------------------------------------------------------------------------
# Public Tool Functions
# ---------------------------------------------------------------------------


def wa_open_chat(contact_or_group: str) -> tuple[bool, str]:
    """Focus WhatsApp Web, search the contact or group, and open its thread."""
    if not (contact_or_group or "").strip():
        return False, "Please specify a contact or group name."

    def run(cdp: _CDPClient) -> tuple[bool, str]:
        ok, info = _open_chat_on_cdp(cdp, contact_or_group)
        if not ok:
            return False, info
        return True, f"Opened WhatsApp chat with {info}."

    return _with_wa_session(run)


def wa_read_messages(contact_or_group: str, count: int = 10) -> tuple[bool, str]:
    """Open the chat and return the last ``count`` messages with sender labels."""
    if not (contact_or_group or "").strip():
        return False, "Please specify a contact or group name."
    try:
        limit = int(count)
    except (TypeError, ValueError):
        return False, "Message count must be a whole number."
    if not 1 <= limit <= 50:
        return False, "Message count must be between 1 and 50."

    def run(cdp: _CDPClient) -> tuple[bool, str]:
        ok, info = _open_chat_on_cdp(cdp, contact_or_group)
        if not ok:
            return False, info
        time.sleep(0.35)
        result = cdp.evaluate(_js_read_messages(limit)) or {}
        if not result.get("ok"):
            return False, result.get("error") or "Couldn't read messages."
        messages = result.get("messages") or []
        chat = result.get("chat") or info
        if not messages:
            return True, f"No readable messages found in {chat}."
        lines = [
            f"{m.get('sender') or 'Unknown'}: {m.get('text') or ''}".strip()
            for m in messages
        ]
        return True, f"Last {len(lines)} message(s) from {chat}:\n" + "\n".join(lines)

    return _with_wa_session(run)


def wa_draft_message(contact_or_group: str, text: str) -> tuple[bool, str]:
    """Open the chat and fill the message box WITHOUT pressing Send."""
    contact = (contact_or_group or "").strip()
    body = (text or "").strip()
    if not contact:
        return False, "Please specify a recipient for the WhatsApp draft."
    if not body:
        return False, "Draft message text is empty."
    if len(body) > _MAX_TEXT_LENGTH:
        return False, f"Draft message is too long (max {_MAX_TEXT_LENGTH} characters)."

    def run(cdp: _CDPClient) -> tuple[bool, str]:
        ok, info = _open_chat_on_cdp(cdp, contact)
        if not ok:
            return False, info
        filled, fill_info = _fill_composer(cdp, body)
        if not filled:
            return False, fill_info
        _set_last_draft(info, body)
        return True, f"Draft ready for {info} (not sent): {body}"

    return _with_wa_session(run)


def wa_send_confirmed_message(
    contact_or_group: str, text: str, confirmed: bool = False
) -> tuple[bool, str]:
    """Send a WhatsApp message ONLY when ``confirmed`` is strictly ``True``."""
    if confirmed is not True:
        return False, "Refused to send WhatsApp message: explicit confirmation is required."
    contact = (contact_or_group or "").strip()
    body = (text or "").strip()
    if not contact:
        return False, "Please specify a recipient."
    if not body:
        return False, "Message text is empty."
    if len(body) > _MAX_TEXT_LENGTH:
        return False, f"Message is too long (max {_MAX_TEXT_LENGTH} characters)."

    def run(cdp: _CDPClient) -> tuple[bool, str]:
        ok, info = _open_chat_on_cdp(cdp, contact)
        if not ok:
            return False, info
        active_header = (cdp.evaluate(_js_get_active_header()) or "").strip()
        if not _header_matches(active_header, info):
            return False, "Active WhatsApp chat changed; refused to send."
        filled, fill_info = _fill_composer(cdp, body)
        if not filled:
            return False, fill_info
        sent = cdp.evaluate(_js_click_send_button())
        if not sent:
            return False, (
                f"Filled message for {info}, but couldn't find the Send button. "
                "Nothing was sent."
            )
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            remaining = cdp.evaluate(_js_read_composer())
            if remaining == "":
                break
            time.sleep(0.15)
        draft = get_last_draft()
        if draft and _header_matches(info, draft.get("contact", "")) and draft.get("text") == body:
            clear_last_draft()
        return True, f"Sent WhatsApp message to {info}."

    return _with_wa_session(run)


def wa_start_call(contact_or_group: str, video: bool = False) -> tuple[bool, str]:
    """Open the chat and trigger the call button, falling back to the WhatsApp app."""
    contact = (contact_or_group or "").strip()
    if not contact:
        return False, "Please specify who to call on WhatsApp."
    kind = "video" if video else "voice"

    def run(cdp: _CDPClient) -> tuple[bool, str]:
        ok, info = _open_chat_on_cdp(cdp, contact)
        if not ok:
            return False, info
        clicked = cdp.evaluate(_js_click_call_button(video=bool(video))) or {}
        if clicked.get("ok"):
            return True, f"Starting WhatsApp {kind} call with {info}."
        focused, focus_msg = _focus_native_whatsapp_app()
        if focused:
            return True, (
                f"WhatsApp Web has no {kind} call button here. "
                f"{focus_msg} Place the {kind} call to {info} from the app."
            )
        return False, (
            f"Opened {info} on WhatsApp Web, but {kind} calling is unavailable on "
            "WhatsApp Web and the WhatsApp desktop app is not installed."
        )

    ok, msg = _with_wa_session(run)
    if not ok and "QR login" in msg and _has_native_whatsapp_app():
        focused, focus_msg = _focus_native_whatsapp_app()
        if focused:
            return True, (
                f"{msg} {focus_msg} Place the {kind} call to {contact} from the app."
            )
    return ok, msg
