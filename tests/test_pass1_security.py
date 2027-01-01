"""Pass 1 security, taint tracking, log redaction, and config drift offline tests."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mivi.core.config as config
import mivi.core.safety as safety
import mivi.tools.chrome_bridge as chrome_bridge
import mivi.tools.file_reader as file_reader
import mivi.tools.tools as tools

VALID_EXT_ID = "a" * 32
VALID_EXT_ORIGIN = f"chrome-extension://{VALID_EXT_ID}"


class _FakeHeaders(dict):
    def get(self, key, default=None):
        low = str(key).lower()
        for k, v in self.items():
            if str(k).lower() == low:
                return v
        return default


class _FakeWs:
    def __init__(self, incoming, origin: str | None = None):
        self._incoming = list(incoming)
        self.sent = []
        self.closed_code = None
        headers = _FakeHeaders()
        if origin is not None:
            headers["Origin"] = origin
        self.request = type("Req", (), {"headers": headers})()

    async def send(self, data):
        self.sent.append(json.loads(data))

    async def recv(self):
        if not self._incoming:
            raise RuntimeError("eof")
        val = self._incoming.pop(0)
        return val(self) if callable(val) else json.dumps(val)

    async def close(self, code=1000, reason=""):
        self.closed_code = code

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._incoming:
            raise StopAsyncIteration
        val = self._incoming.pop(0)
        return val(self) if callable(val) else json.dumps(val)


def _fake_protect(data: bytes, *_args) -> bytes:
    return b"DPAPI:" + data[::-1]


def _fake_unprotect(blob: bytes, *_args):
    assert blob.startswith(b"DPAPI:")
    return ("MiviChromeBridgeSecret", blob[6:][::-1])


class Task1BridgeSecretAndOriginTests(unittest.TestCase):
    def test_pairing_secret_lives_under_localappdata_mivi_not_notes(self) -> None:
        with patch.dict(os.environ, {"LOCALAPPDATA": r"C:\Users\Test\AppData\Local"}, clear=False):
            path = chrome_bridge.get_pairing_secret_path()
        self.assertEqual(path, Path(r"C:\Users\Test\AppData\Local") / "Mivi" / "bridge_secret.bin")
        self.assertNotIn("notes", [p.lower() for p in path.parts])

        with patch.dict(os.environ, {"LOCALAPPDATA": ""}, clear=False):
            fallback = chrome_bridge.get_pairing_secret_path()
        self.assertEqual(fallback, Path.home() / ".mivi" / "bridge_secret.bin")

    def test_dpapi_encrypt_and_one_time_legacy_migration_deletes_plaintext(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "appdata" / "Mivi" / "bridge_secret.bin"
            legacy = base / "notes" / "bridge_secret.json"
            legacy.parent.mkdir(parents=True, exist_ok=True)
            legacy_secret = "a1b2c3d4" * 8
            legacy.write_text(json.dumps({"secret": legacy_secret}), encoding="utf-8")

            with patch("win32crypt.CryptProtectData", side_effect=_fake_protect), \
                 patch("win32crypt.CryptUnprotectData", side_effect=_fake_unprotect):
                got = chrome_bridge.load_or_create_bridge_secret(target, legacy_path=legacy)
                self.assertEqual(got, legacy_secret)
                self.assertTrue(target.is_file())
                raw_disk = target.read_bytes()
                self.assertNotIn(legacy_secret.encode("utf-8"), raw_disk)
                self.assertTrue(raw_disk.startswith(b"DPAPI:"))
                self.assertFalse(legacy.exists())

                # Subsequent loads decrypt identically.
                self.assertEqual(chrome_bridge.load_or_create_bridge_secret(target, legacy_path=legacy), legacy_secret)

    def test_secret_files_and_localappdata_mivi_hard_blocked_in_tools_and_file_reader(self) -> None:
        blocked_names = [
            ".env",
            ".env.local",
            ".env.production",
            "bridge_secret.json",
            "bridge_secret.bin",
            "credentials.json",
            "token.json",
            "google_client_secret_123.json",
            "server.pem",
            "private.key",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            allow_dir = Path(tmp) / "Downloads"
            allow_dir.mkdir()
            safe_file = allow_dir / "notes.txt"
            safe_file.write_text("hello", encoding="utf-8")
            env_example = allow_dir / ".env.example"
            env_example.write_text("GROQ_API_KEY=", encoding="utf-8")

            for name in blocked_names:
                (allow_dir / name).write_text("SECRET", encoding="utf-8")

            local_mivi = Path(tmp) / "LocalAppData" / "Mivi"
            local_mivi.mkdir(parents=True)
            (local_mivi / "anything.txt").write_text("x", encoding="utf-8")

            with patch.dict(os.environ, {"LOCALAPPDATA": str(Path(tmp) / "LocalAppData")}, clear=False), \
                 patch.object(tools, "ALLOWED_DIRS", [allow_dir]), \
                 patch.object(file_reader, "ALLOWED_DIRS", [allow_dir]):
                self.assertTrue(tools._is_path_allowed(safe_file))
                self.assertTrue(tools._is_path_allowed(env_example))
                self.assertFalse(tools._is_path_allowed(local_mivi / "anything.txt"))
                self.assertFalse(file_reader._is_path_allowed(local_mivi / "anything.txt"))

                for name in blocked_names:
                    p = allow_dir / name
                    self.assertFalse(tools._is_path_allowed(p), name)
                    self.assertFalse(file_reader._is_path_allowed(p), name)
                    ok_open, _ = tools.open_file(str(p))
                    self.assertFalse(ok_open, name)
                    ok_read, _ = file_reader.read_and_summarize_file(str(p))
                    self.assertFalse(ok_read, name)
                    ok_move, _ = tools.move_file(str(p), str(allow_dir))
                    self.assertFalse(ok_move, name)

                ok_list, list_msg = tools.list_folder(str(allow_dir))
                self.assertTrue(ok_list)
                listed_items = [x.strip() for x in list_msg.split(": ", 1)[1].split(",")]
                self.assertIn("notes.txt", listed_items)
                self.assertIn(".env.example", listed_items)
                for name in blocked_names:
                    self.assertNotIn(name, listed_items)

                ok_search, _ = tools.search_files("credentials", str(allow_dir))
                self.assertFalse(ok_search)

    def test_websocket_origin_validation_and_allowed_extension_ids(self) -> None:
        old_allowed = list(getattr(config, "BROWSER_ALLOWED_EXTENSION_IDS", []))
        try:
            config.BROWSER_ALLOWED_EXTENSION_IDS = []
            for bad in (None, "", "null", "http://localhost:3000", "https://evil.example", "chrome-extension://short", "chrome-extension://" + "z" * 32):
                ws = _FakeWs([], origin=bad)
                srv = chrome_bridge.ChromeBridgeServer()
                with self.assertLogs("mivi", level="WARNING") as cm:
                    asyncio.run(srv._handle_client(ws))
                self.assertEqual(ws.closed_code, 4001)
                self.assertEqual(ws.sent, [])
                self.assertTrue(any("[SECURITY] Rejected bridge connection from origin=" in line for line in cm.output))

            # Allowed ID whitelist enforced when non-empty.
            config.BROWSER_ALLOWED_EXTENSION_IDS = ["b" * 32]
            ok_valid, _ = chrome_bridge.is_valid_bridge_origin("chrome-extension://" + "b" * 32)
            ok_wrong, _ = chrome_bridge.is_valid_bridge_origin(VALID_EXT_ORIGIN)
            self.assertTrue(ok_valid)
            self.assertFalse(ok_wrong)
        finally:
            config.BROWSER_ALLOWED_EXTENSION_IDS = old_allowed

    def test_doctor_show_bridge_secret_prints_only_stdout(self) -> None:
        import io
        from contextlib import redirect_stdout
        import mivi.core.doctor as doctor

        secret_val = "c" * 64
        buf = io.StringIO()
        with patch.object(chrome_bridge, "load_or_create_bridge_secret", return_value=secret_val), \
             redirect_stdout(buf):
            rc = doctor.main(["--show-bridge-secret"])
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), secret_val)


if __name__ == "__main__":
    unittest.main()
