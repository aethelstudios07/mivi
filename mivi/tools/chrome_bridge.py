"""Lightweight local WebSocket RPC server for the Mivi Chrome Extension Bridge.

Binds strictly to 127.0.0.1:<browser.bridge_port> (default 17373) and accepts
connections only from chrome-extension:// origins (or originless local clients).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import Any

import mivi.core.config as _cfg
from mivi.core.logger_setup import get_logger

log = get_logger("chrome_bridge")

_STRICT_EXTENSION_ORIGIN_RE = re.compile(r"^chrome-extension://([a-p]{32})$")
_BROWSER_PROCESSES: frozenset[str] = frozenset({"chrome.exe", "chrome_proxy.exe", "msedge.exe"})
AUTH_TIMEOUT_SECONDS = 5.0
AUTH_CLOSE_CODE = 4001


def _active_browser_foreground_title(explicit_title: str = "") -> str:
    """Return explicit title, or current foreground browser window title if Chrome/PWA/Edge."""
    clean = str(explicit_title or "").strip()
    if clean:
        return clean
    try:
        import mivi.tools.tools as _tools

        ctx = _tools.get_active_window_context()
        if str(ctx.get("process") or "").strip().lower() in _BROWSER_PROCESSES:
            return str(ctx.get("title") or "").strip()
    except Exception:
        pass
    return ""


def get_mivi_appdata_dir() -> Path:
    """Return %LOCALAPPDATA%\\Mivi (or ~/.mivi fallback if LOCALAPPDATA is unset)."""
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    return (Path(local_app) / "Mivi") if local_app else (Path.home() / ".mivi")


def get_pairing_secret_path() -> Path:
    """Return the DPAPI-encrypted Chrome bridge secret path outside notes/."""
    return get_mivi_appdata_dir() / "bridge_secret.bin"


def get_legacy_pairing_secret_path() -> Path:
    """Return the legacy plaintext secret path inside notes/ for one-time migration."""
    return Path(_cfg.NOTES_DIR) / "bridge_secret.json"


def _dpapi_encrypt(plaintext: str) -> bytes:
    if os.name != "nt":
        raise RuntimeError("DPAPI encryption is only available on Windows.")
    import win32crypt

    return bytes(
        win32crypt.CryptProtectData(
            plaintext.encode("utf-8"),
            "MiviChromeBridgeSecret",
            None,
            None,
            None,
            0,
        )
    )


def _dpapi_decrypt(blob: bytes) -> str:
    if os.name != "nt":
        raise RuntimeError("DPAPI decryption is only available on Windows.")
    import win32crypt

    _desc, raw = win32crypt.CryptUnprotectData(blob, None, None, None, 0)
    return bytes(raw).decode("utf-8")


def _write_encrypted_secret(target: Path, secret: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(_dpapi_encrypt(secret))
    try:
        target.chmod(0o600)
    except OSError:
        pass


def migrate_legacy_bridge_secret(
    target: Path | None = None,
    legacy_path: Path | None = None,
) -> bool:
    """One-time migration from plaintext notes/bridge_secret.json to DPAPI-encrypted store."""
    dst = Path(target) if target is not None else get_pairing_secret_path()
    legacy = Path(legacy_path) if legacy_path is not None else get_legacy_pairing_secret_path()
    if dst.is_file() or not legacy.is_file():
        return False
    try:
        payload = json.loads(legacy.read_text(encoding="utf-8"))
        secret = str((payload or {}).get("secret") or "").strip()
    except Exception as exc:
        log.warning("[SECURITY] Failed to read legacy bridge secret for migration: %s", type(exc).__name__)
        return False
    if len(secret) < 32:
        return False
    _write_encrypted_secret(dst, secret)
    verified = _dpapi_decrypt(dst.read_bytes()).strip()
    if not hmac.compare_digest(verified, secret):
        dst.unlink(missing_ok=True)
        raise RuntimeError("DPAPI round-trip verification failed during bridge secret migration.")
    legacy.unlink(missing_ok=True)
    log.info("[SECURITY] Migrated Chrome bridge secret to DPAPI store and removed legacy plaintext file.")
    return True


def is_valid_bridge_origin(origin: str | None) -> tuple[bool, str]:
    """Validate WebSocket Origin header strictly against chrome-extension://[a-p]{32} and optional whitelist."""
    if origin is None or not str(origin).strip():
        return False, "missing"
    raw = str(origin).strip()
    match = _STRICT_EXTENSION_ORIGIN_RE.fullmatch(raw)
    if not match:
        return False, raw
    ext_id = match.group(1)
    allowed = [
        str(item).strip().lower()
        for item in (getattr(_cfg, "BROWSER_ALLOWED_EXTENSION_IDS", None) or [])
        if str(item).strip()
    ]
    if allowed and ext_id not in allowed:
        return False, raw
    return True, raw


def _extract_ws_origin(ws) -> str | None:
    req = getattr(ws, "request", None)
    headers = getattr(req, "headers", None) if req is not None else getattr(ws, "request_headers", None)
    if headers is None:
        return None
    try:
        return headers.get("Origin")
    except Exception:
        return None


def load_or_create_bridge_secret(
    path: Path | None = None,
    *,
    legacy_path: Path | None = None,
) -> str:
    """Load/decrypt the DPAPI-protected pairing secret (migrating legacy plaintext once) or create one."""
    if path is None:
        target = get_pairing_secret_path()
        legacy = get_legacy_pairing_secret_path() if legacy_path is None else Path(legacy_path)
    else:
        target = Path(path)
        legacy = Path(legacy_path) if legacy_path is not None else None

    if legacy is not None:
        migrate_legacy_bridge_secret(target, legacy)

    if target.is_file():
        try:
            decrypted = _dpapi_decrypt(target.read_bytes()).strip()
            if len(decrypted) >= 32:
                return decrypted
        except Exception as exc:
            log.warning("[SECURITY] Failed to decrypt bridge secret at %s: %s", target.name, type(exc).__name__)
            raise
    secret = secrets.token_hex(32)
    _write_encrypted_secret(target, secret)
    log.info("[TOOL] Generated DPAPI-protected Chrome bridge pairing secret at %s", target.name)
    return secret


def compute_client_proof(secret: str, server_nonce: str, client_nonce: str) -> str:
    """Compute HMAC-SHA256 hex proof for client -> server authentication."""
    msg = f"client:{server_nonce}:{client_nonce}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def compute_server_proof(secret: str, client_nonce: str, server_nonce: str) -> str:
    """Compute HMAC-SHA256 hex proof for server -> client authentication."""
    msg = f"server:{client_nonce}:{server_nonce}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def verify_client_proof(secret: str, server_nonce: str, client_nonce: str, proof: str) -> bool:
    """Constant-time verification of client HMAC proof."""
    if not secret or not server_nonce or not client_nonce or not proof:
        return False
    expected = compute_client_proof(secret, server_nonce, client_nonce)
    return hmac.compare_digest(expected, str(proof).strip().lower())


@dataclass
class _BridgeConn:
    conn_id: int
    ws: Any
    last_active_at: float = field(default_factory=time.monotonic)
    pending: dict[str, asyncio.Future[Any]] = field(default_factory=dict)
    tab_titles: list[str] = field(default_factory=list)


class ChromeBridgeServer:
    """Thread-safe background asyncio WebSocket server talking to chrome_extension/."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int | None = None,
        secret_path: Path | None = None,
    ) -> None:
        self._host = host
        self._port = int(port if port is not None else _cfg.BROWSER_BRIDGE_PORT)
        self._secret_path = Path(secret_path) if secret_path is not None else None
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._started = threading.Event()
        self._client = None
        self._client_conn_id = 0
        self._next_conn_id = 0
        self._clients: dict[int, _BridgeConn] = {}
        self._pending: dict[str, asyncio.Future[Any]] = {}
        self._lock = threading.Lock()
        self._last_error = ""

    def connection_count(self) -> int:
        with self._lock:
            return len(self._clients) if self._clients else (1 if self._client is not None else 0)

    def _select_connection(self, target_title: str = "") -> _BridgeConn | None:
        title_hint = _active_browser_foreground_title(target_title).lower()
        with self._lock:
            if self._clients:
                conns = list(self._clients.values())
                if len(conns) == 1:
                    return conns[0]
                if title_hint:
                    for conn in sorted(conns, key=lambda c: c.last_active_at, reverse=True):
                        if any(t and t in title_hint for t in conn.tab_titles):
                            return conn
                return max(conns, key=lambda c: c.last_active_at)
            if self._client is not None:
                return _BridgeConn(
                    conn_id=self._client_conn_id,
                    ws=self._client,
                    pending=self._pending,
                )
            return None

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        return self._port

    @property
    def last_error(self) -> str:
        return self._last_error

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def is_connected(self) -> bool:
        with self._lock:
            return bool(self._clients) or self._client is not None

    def start(self, port: int | None = None) -> bool:
        if self.is_running():
            return True
        if port is not None:
            self._port = int(port)
        else:
            self._port = int(_cfg.BROWSER_BRIDGE_PORT)
        self._started.clear()
        self._last_error = ""
        self._thread = threading.Thread(
            target=self._thread_main,
            name="MiviChromeBridge",
            daemon=True,
        )
        self._thread.start()
        self._started.wait(timeout=2.5)
        return self.is_running() and not self._last_error

    def stop(self) -> None:
        loop = self._loop
        stop_ev = self._stop_event
        if loop is not None and stop_ev is not None and not loop.is_closed():
            loop.call_soon_threadsafe(stop_ev.set)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.5)
        with self._lock:
            for conn in list(self._clients.values()):
                for req_id, fut in list(conn.pending.items()):
                    if not fut.done():
                        fut.set_exception(RuntimeError("Chrome extension stopped."))
                    conn.pending.pop(req_id, None)
            self._clients.clear()
            self._client = None
            self._client_conn_id = 0
            self._pending.clear()
        self._thread = None

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._serve())
        except Exception as exc:
            self._last_error = str(exc)
            log.warning("[ERROR] Chrome bridge stopped: %s", exc)
            self._started.set()

    def _process_origin_request(self, connection, request):
        headers = getattr(request, "headers", None)
        origin = headers.get("Origin") if headers is not None else None
        ok, shown = is_valid_bridge_origin(origin)
        if not ok:
            log.warning("[SECURITY] Rejected bridge connection from origin=%s", shown)
            return connection.respond(HTTPStatus.FORBIDDEN, "Forbidden Origin\n")
        return None

    async def _serve(self) -> None:
        from websockets.asyncio.server import serve

        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        try:
            async with serve(
                self._handle_client,
                self._host,
                self._port,
                process_request=self._process_origin_request,
                max_size=2_000_000,
                ping_interval=20,
                ping_timeout=20,
            ):
                log.info("[TOOL] Chrome bridge listening on ws://%s:%d", self._host, self._port)
                self._started.set()
                await self._stop_event.wait()
        except OSError as exc:
            self._last_error = str(exc)
            log.warning("[ERROR] Chrome bridge port %d unavailable: %s", self._port, exc)
            self._started.set()

    def _release_client(self, ws, conn_id: int) -> None:
        """Remove disconnected socket from pool and fail only its pending futures immediately."""
        released = False
        with self._lock:
            conn = self._clients.get(conn_id)
            if conn is not None and conn.ws is ws:
                self._clients.pop(conn_id, None)
                for req_id, fut in list(conn.pending.items()):
                    if not fut.done():
                        fut.set_exception(RuntimeError("Chrome extension disconnected."))
                    conn.pending.pop(req_id, None)
                released = True
            if self._client is ws and self._client_conn_id == conn_id:
                for req_id, fut in list(self._pending.items()):
                    if not fut.done():
                        fut.set_exception(RuntimeError("Chrome extension disconnected."))
                    self._pending.pop(req_id, None)
                if self._clients:
                    newest = max(self._clients.values(), key=lambda c: c.last_active_at)
                    self._client = newest.ws
                    self._client_conn_id = newest.conn_id
                else:
                    self._client = None
                    self._client_conn_id = 0
                released = True
        if released:
            log.info("[TOOL] Chrome extension disconnected (conn=%d).", conn_id)

    async def _authenticate_client(self, ws) -> bool:
        """Perform mutual HMAC-SHA256 challenge-response handshake before accepting RPCs."""
        secret = load_or_create_bridge_secret(self._secret_path)
        server_nonce = secrets.token_hex(16)
        await ws.send(json.dumps({"type": "auth_challenge", "server_nonce": server_nonce}))
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=AUTH_TIMEOUT_SECONDS)
            msg = json.loads(raw)
        except Exception:
            await ws.send(json.dumps({"type": "auth_failed", "reason": "Authentication timeout or invalid payload."}))
            await ws.close(code=AUTH_CLOSE_CODE, reason="Unauthorized")
            return False
        if not isinstance(msg, dict) or msg.get("type") != "auth_response":
            await ws.send(json.dumps({"type": "auth_failed", "reason": "Expected auth_response."}))
            await ws.close(code=AUTH_CLOSE_CODE, reason="Unauthorized")
            return False
        client_nonce = str(msg.get("client_nonce") or "").strip()
        client_proof = str(msg.get("client_proof") or "").strip().lower()
        if not client_nonce or not verify_client_proof(secret, server_nonce, client_nonce, client_proof):
            log.warning("[TOOL] Rejected unauthenticated Chrome bridge client.")
            await ws.send(json.dumps({"type": "auth_failed", "reason": "Invalid pairing proof."}))
            await ws.close(code=AUTH_CLOSE_CODE, reason="Unauthorized")
            return False
        server_proof = compute_server_proof(secret, client_nonce, server_nonce)
        await ws.send(json.dumps({"type": "auth_ok", "server_proof": server_proof}))
        return True

    async def _handle_client(self, ws) -> None:
        origin = _extract_ws_origin(ws)
        ok_origin, shown_origin = is_valid_bridge_origin(origin)
        if not ok_origin:
            log.warning("[SECURITY] Rejected bridge connection from origin=%s", shown_origin)
            await ws.close(code=AUTH_CLOSE_CODE, reason="Forbidden Origin")
            return
        if not await self._authenticate_client(ws):
            return
        with self._lock:
            self._next_conn_id += 1
            conn_id = self._next_conn_id
            conn = _BridgeConn(conn_id=conn_id, ws=ws, last_active_at=time.monotonic())
            self._clients[conn_id] = conn
            self._client = ws
            self._client_conn_id = conn_id
        log.info("[TOOL] Chrome extension authenticated and connected (conn=%d, total=%d).", conn_id, self.connection_count())
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                with self._lock:
                    conn.last_active_at = time.monotonic()
                msg_type = msg.get("type")
                if msg_type == "ping":
                    try:
                        await ws.send(json.dumps({"type": "pong"}))
                    except Exception:
                        break
                    continue
                if msg_type == "pong":
                    continue
                req_id = msg.get("id")
                if req_id is None:
                    continue
                with self._lock:
                    fut = conn.pending.pop(str(req_id), None)
                    if fut is None:
                        fut = self._pending.pop(str(req_id), None)
                if fut is not None and not fut.done():
                    if msg.get("ok"):
                        res_val = msg.get("result")
                        if isinstance(res_val, list) and res_val and isinstance(res_val[0], dict) and "url" in res_val[0]:
                            titles = [str(t.get("title") or "").strip().lower() for t in res_val if str(t.get("title") or "").strip()]
                            with self._lock:
                                conn.tab_titles = titles
                        fut.set_result(res_val)
                    else:
                        fut.set_exception(RuntimeError(str(msg.get("error") or "Bridge error")))
        finally:
            self._release_client(ws, conn_id)

    async def _send_rpc(self, method: str, params: dict[str, Any], timeout: float) -> Any:
        conn = self._select_connection(target_title=str(params.get("foreground_title") or ""))
        if conn is None or conn.ws is None:
            raise RuntimeError("Chrome extension bridge is not connected.")
        ws = conn.ws
        conn_id = conn.conn_id
        ws_state = getattr(ws, "state", None)
        ws_state_name = getattr(ws_state, "name", "")
        if ws_state_name and ws_state_name.upper() != "OPEN":
            self._release_client(ws, conn_id)
            raise RuntimeError(f"Chrome extension socket not open (state={ws_state_name}).")
        req_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        t0 = time.monotonic()
        with self._lock:
            conn.pending[req_id] = fut
            if conn.pending is not self._pending:
                self._pending[req_id] = fut
        ok_rpc = False
        try:
            try:
                await ws.send(json.dumps({"id": req_id, "method": method, "params": params}))
            except Exception as send_exc:
                log.warning(
                    "[TOOL] Chrome bridge RPC send failed | method=%s id=%s reason=%s",
                    method,
                    req_id[:8],
                    send_exc or type(send_exc).__name__,
                )
                self._release_client(ws, conn_id)
                raise
            result = await asyncio.wait_for(fut, timeout=timeout)
            ok_rpc = not (isinstance(result, dict) and result.get("ok") is False)
            return result
        except asyncio.TimeoutError:
            log.warning(
                "[TOOL] Chrome bridge RPC timeout | method=%s id=%s timeout=%.1fs conn=%d",
                method,
                req_id[:8],
                float(timeout),
                conn_id,
            )
            raise
        except Exception as exc:
            log.warning(
                "[TOOL] Chrome bridge RPC failed | method=%s id=%s timeout=%.1fs reason=%s",
                method,
                req_id[:8],
                float(timeout),
                exc or type(exc).__name__,
            )
            raise
        finally:
            elapsed_ms = int((time.monotonic() - t0) * 1000)
            with self._lock:
                conn.pending.pop(req_id, None)
                self._pending.pop(req_id, None)
            log.info(
                "[BRIDGE] rpc method=%s id=%s conn=%d elapsed_ms=%d ok=%s",
                method,
                req_id[:8],
                conn_id,
                elapsed_ms,
                ok_rpc,
            )

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float = 3.0,
    ) -> tuple[bool, Any]:
        """Synchronously invoke a JSON-RPC method on the connected Chrome extension."""
        loop = self._loop
        if not self.is_connected() or loop is None or loop.is_closed():
            return False, "Chrome extension bridge is not connected."
        try:
            future = asyncio.run_coroutine_threadsafe(
                self._send_rpc(method, params or {}, timeout),
                loop,
            )
            result = future.result(timeout=timeout + 0.5)
            if isinstance(result, dict) and result.get("ok") is False:
                reason = str(result.get("reason") or result.get("error") or "Chrome bridge action failed.")
                log.info("[TOOL] Chrome bridge RPC returned ok=False | method=%s reason=%s", method, reason)
                return False, reason
            return True, result
        except Exception as exc:
            reason = str(exc) or type(exc).__name__
            return False, reason


_bridge_instance = ChromeBridgeServer()


def get_bridge() -> ChromeBridgeServer:
    return _bridge_instance


def start_bridge(port: int | None = None) -> bool:
    return _bridge_instance.start(port=port)


def stop_bridge() -> None:
    _bridge_instance.stop()


def is_connected() -> bool:
    return _bridge_instance.is_connected()


def list_tabs(timeout: float = 2.5) -> tuple[bool, Any]:
    return _bridge_instance.call("list_tabs", {}, timeout=timeout)


def switch_tab(target_or_id: str | int, timeout: float = 2.5) -> tuple[bool, Any]:
    params = {"id": target_or_id} if isinstance(target_or_id, int) else {"target": str(target_or_id)}
    return _bridge_instance.call("switch_tab", params, timeout=timeout)


def close_all_tabs(
    foreground_title: str = "",
    timeout: float = 3.0,
) -> tuple[bool, Any]:
    params: dict[str, Any] = {}
    fg = _active_browser_foreground_title(foreground_title)
    if fg:
        params["foreground_title"] = fg
    return _bridge_instance.call("close_all_tabs", params, timeout=timeout)


def close_tab(
    target_or_id: str | int | None = None,
    timeout: float = 2.5,
    *,
    current: bool = False,
    foreground_title: str = "",
) -> tuple[bool, Any]:
    if current or target_or_id is None:
        params: dict[str, Any] = {"current": True}
        fg = _active_browser_foreground_title(foreground_title)
        if fg:
            params["foreground_title"] = fg
        return _bridge_instance.call("close_tab", params, timeout=timeout)
    params = {"id": target_or_id} if isinstance(target_or_id, int) else {"target": str(target_or_id)}
    return _bridge_instance.call("close_tab", params, timeout=timeout)


def new_tab(url: str = "", timeout: float = 2.5) -> tuple[bool, Any]:
    return _bridge_instance.call("new_tab", {"url": str(url or "")}, timeout=timeout)


def click_dom_target(
    target: str | None = None,
    index: int | None = None,
    timeout: float = 3.0,
) -> tuple[bool, Any]:
    params: dict[str, Any] = {}
    if target is not None:
        params["target"] = str(target)
    if index is not None:
        params["index"] = int(index)
    return _bridge_instance.call("click_dom_target", params, timeout=timeout)


def get_page_summary_text(max_chars: int = 4000, timeout: float = 3.5) -> tuple[bool, Any]:
    return _bridge_instance.call(
        "get_page_summary_text",
        {"max_chars": int(max_chars)},
        timeout=timeout,
    )


def focus_input(
    target: str | None = None,
    timeout: float = 3.0,
    foreground_title: str = "",
) -> tuple[bool, Any]:
    params: dict[str, Any] = {}
    if target:
        params["target"] = str(target)
    fg = str(foreground_title or "").strip() or ("" if target else _active_browser_foreground_title())
    if fg:
        params["foreground_title"] = fg
    return _bridge_instance.call("focus_input", params, timeout=timeout)


def type_in_page(
    text: str,
    press_enter: bool = False,
    target: str | None = None,
    timeout: float = 4.0,
    foreground_title: str = "",
) -> tuple[bool, Any]:
    params: dict[str, Any] = {
        "text": str(text or ""),
        "press_enter": bool(press_enter),
    }
    if target:
        params["target"] = str(target)
    fg = str(foreground_title or "").strip() or ("" if target else _active_browser_foreground_title())
    if fg:
        params["foreground_title"] = fg
    return _bridge_instance.call("type_in_page", params, timeout=timeout)


def list_profiles(timeout: float = 2.5) -> tuple[bool, Any]:
    return _bridge_instance.call("list_profiles", {}, timeout=timeout)


def switch_chrome_profile(profile: str, timeout: float = 3.0) -> tuple[bool, Any]:
    return _bridge_instance.call(
        "switch_chrome_profile",
        {"profile": str(profile or "").strip()},
        timeout=timeout,
    )


def play_youtube_index(
    index: int,
    tab_id: int | None = None,
    timeout: float = 6.0,
) -> tuple[bool, Any]:
    params: dict[str, Any] = {"index": int(index)}
    if tab_id is not None:
        params["id"] = int(tab_id)
    return _bridge_instance.call("play_youtube_index", params, timeout=timeout)


def youtube_control(
    action: str,
    value: Any = None,
    tab_id: int | None = None,
    timeout: float = 5.0,
) -> tuple[bool, Any]:
    params: dict[str, Any] = {"action": str(action or "").strip().lower()}
    if value is not None:
        params["value"] = value
    if tab_id is not None:
        params["id"] = int(tab_id)
    return _bridge_instance.call("youtube_control", params, timeout=timeout)


def show_dom_numbers(
    limit: int = 40,
    tab_id: int | None = None,
    timeout: float = 3.5,
    foreground_title: str = "",
) -> tuple[bool, Any]:
    params: dict[str, Any] = {"limit": max(1, min(80, int(limit)))}
    if tab_id is not None:
        params["id"] = int(tab_id)
    fg = _active_browser_foreground_title(foreground_title)
    if fg:
        params["foreground_title"] = fg
    return _bridge_instance.call("show_dom_numbers", params, timeout=timeout)


def click_dom_number(
    index: int,
    tab_id: int | None = None,
    timeout: float = 3.5,
    foreground_title: str = "",
) -> tuple[bool, Any]:
    params: dict[str, Any] = {"index": int(index)}
    if tab_id is not None:
        params["id"] = int(tab_id)
    fg = _active_browser_foreground_title(foreground_title)
    if fg:
        params["foreground_title"] = fg
    return _bridge_instance.call("click_dom_number", params, timeout=timeout)


def hide_dom_numbers(
    tab_id: int | None = None,
    timeout: float = 2.0,
    foreground_title: str = "",
) -> tuple[bool, Any]:
    params: dict[str, Any] = {}
    if tab_id is not None:
        params["id"] = int(tab_id)
    fg = _active_browser_foreground_title(foreground_title)
    if fg:
        params["foreground_title"] = fg
    return _bridge_instance.call("hide_dom_numbers", params, timeout=timeout)


def auto_scroll_start(
    direction: str = "down",
    px_per_sec: float = 55,
    tab_id: int | None = None,
    timeout: float = 2.5,
) -> tuple[bool, Any]:
    params: dict[str, Any] = {
        "direction": "up" if str(direction or "down").strip().lower() == "up" else "down",
        "px_per_sec": float(px_per_sec),
    }
    if tab_id is not None:
        params["id"] = int(tab_id)
    return _bridge_instance.call("auto_scroll_start", params, timeout=timeout)


def auto_scroll_update(
    direction: str | None = None,
    px_per_sec: float | None = None,
    paused: bool | None = None,
    tab_id: int | None = None,
    timeout: float = 2.5,
) -> tuple[bool, Any]:
    params: dict[str, Any] = {}
    if direction is not None:
        params["direction"] = "up" if str(direction).strip().lower() == "up" else "down"
    if px_per_sec is not None:
        params["px_per_sec"] = float(px_per_sec)
    if paused is not None:
        params["paused"] = bool(paused)
    if tab_id is not None:
        params["id"] = int(tab_id)
    return _bridge_instance.call("auto_scroll_update", params, timeout=timeout)


def auto_scroll_stop(
    tab_id: int | None = None,
    timeout: float = 2.0,
) -> tuple[bool, Any]:
    params: dict[str, Any] = {}
    if tab_id is not None:
        params["id"] = int(tab_id)
    return _bridge_instance.call("auto_scroll_stop", params, timeout=timeout)
