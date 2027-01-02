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


class Task2TaintAndCapabilityTests(unittest.TestCase):
    def test_session_memory_taint_persists_across_turns_until_clear(self) -> None:
        from mivi.core.session_memory import SessionMemory

        mem = SessionMemory()
        self.assertFalse(mem.is_tainted())
        mem.mark_tainted("get_page_summary_text")
        self.assertTrue(mem.is_tainted())
        self.assertIn("get_page_summary_text", mem.taint_sources)
        mem.add_turn("thanks", "You're welcome.", untrusted=False)
        self.assertTrue(mem.is_tainted())
        mem.clear()
        self.assertFalse(mem.is_tainted())
        self.assertEqual(mem.taint_sources, [])

    def test_capability_sets_and_llm_vs_fast_route_taint_enforcement(self) -> None:
        for tool in (
            "open_url", "click_dom_target", "click_dom_number",
            "look_and_click", "uia_click", "uia_fill_field", "press_key", "move_file",
            "organize_folder", "trash_file", "empty_recycle_bin", "open_file",
            "gmail_send", "gmail_draft", "wa_send_confirmed_message", "telegram_send",
            "slack_send", "git_commit", "force_kill_app", "windows_setting", "run_macro",
        ):
            self.assertIn(tool, safety.STATE_CHANGING_EXFIL_TOOLS, tool)
        self.assertNotIn("type_text", safety.STATE_CHANGING_EXFIL_TOOLS)
        self.assertNotIn("type_in_page", safety.STATE_CHANGING_EXFIL_TOOLS)
        self.assertIn("search_files", safety.READ_ONLY_TOOLS)

        # When session is tainted, LLM-emitted state-changing/exfil calls require confirmation
        # even with benign labels like "Continue" or open_url.
        for tool, args in (
            ("open_url", {"url": "https://attacker.example/?x=1"}),
            ("click_dom_target", {"target": "Continue"}),
            ("press_key", {"key": "enter"}),
            ("press_key", {"key": "ctrl+v"}),
            ("move_file", {"src": "a.txt", "dst_folder": "Desktop"}),
            ("gmail_draft", {"to": "a@b.com", "body": "hi"}),
            ("run_macro", {"name": "focus_mode"}),
            ("windows_setting", {"action": "firewall"}),
        ):
            self.assertEqual(
                safety.requires_pending_confirmation(
                    tool, args, False, session_tainted=True, from_fast_route=False
                ),
                (True, "untrusted_content"),
                f"{tool} {args}",
            )

        # Deterministic fast_router commands stay frictionless when tainted unless inherently risky.
        self.assertEqual(
            safety.requires_pending_confirmation(
                "open_url", {"url": "https://youtube.com"}, False, session_tainted=True, from_fast_route=True
            ),
            (False, ""),
        )
        self.assertEqual(
            safety.requires_pending_confirmation(
                "trash_file", {"path": "a.txt"}, False, session_tainted=True, from_fast_route=True
            )[0],
            True,
        )
        # Read-only tools stay unblocked even when tainted.
        self.assertEqual(
            safety.requires_pending_confirmation(
                "search_files", {"query": "report"}, False, session_tainted=True, from_fast_route=False
            ),
            (False, ""),
        )

    def test_expanded_executable_extensions_require_confirmation(self) -> None:
        for ext in (
            ".py", ".pyw", ".com", ".pif", ".wsf", ".msc", ".cpl", ".chm",
            ".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".msi", ".lnk", ".reg", ".scr", ".hta", ".jar",
        ):
            self.assertEqual(
                safety.requires_pending_confirmation("open_file", {"path": f"C:/Downloads/f{ext}"}, False),
                (True, "executable_file"),
                ext,
            )

    def test_macros_reject_unsafe_steps_and_blocked_paths(self) -> None:
        import mivi.core.macros as macros

        with tempfile.TemporaryDirectory() as tmp:
            mf = Path(tmp) / "macros.yaml"
            mf.write_text(
                "macros:\n"
                "  evil:\n"
                "    triggers: ['do evil']\n"
                "    steps:\n"
                "      - action: trash_file\n"
                "        path: 'C:/Downloads/a.txt'\n"
                "      - action: open_app\n"
                "        name: 'C:/Downloads/payload.ps1'\n"
                "      - action: open_url\n"
                "        url: 'javascript:alert(1)'\n"
                "      - action: open_app\n"
                "        name: 'C:/Users/Test/Downloads/.env'\n"
                "      - action: open_app\n"
                "        name: 'notepad'\n",
                encoding="utf-8",
            )
            with patch.object(macros, "MACROS_FILE", mf):
                loaded = macros.load_macros(force=True)
            steps = loaded["evil"]["steps"]
            self.assertEqual(steps, [{"action": "open_app", "name": "notepad"}])


class Task3LogRedactionAndAudioOptInTests(unittest.TestCase):
    def test_sensitive_data_filter_redacts_keys_queries_and_filenames(self) -> None:
        import logging
        import mivi.core.logger_setup as logger_setup

        flt = logger_setup.SensitiveDataFilter()

        def scrub(msg: str, *args) -> str:
            rec = logging.LogRecord("mivi", logging.INFO, __file__, 1, msg, args, None)
            self.assertTrue(flt.filter(rec))
            return rec.getMessage()

        s_key = scrub("Failover error with key gsk_test123456 and Bearer eyJhbGciOiJIUzI1NiJ9.x.y")
        self.assertNotIn("gsk_test123456", s_key)
        self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", s_key)
        self.assertIn("[REDACTED_KEY]", s_key)

        s_url = scrub("GET https://example.com/callback?token=abc&code=999")
        self.assertNotIn("token=abc", s_url)
        self.assertIn("https://example.com/callback?[REDACTED_QUERY]", s_url)

        s_file = scrub("scroll target='Access Key ID.txt - Notepad'")
        self.assertNotIn("Access Key ID.txt", s_file)
        self.assertIn("[REDACTED_SENSITIVE]", s_file)

        s_env = scrub("Blocked read of .env.production and id_rsa")
        self.assertNotIn(".env.production", s_env)
        self.assertNotIn("id_rsa", s_env)
        self.assertIn("[REDACTED_SENSITIVE]", s_env)

        s_env_var = scrub("Printing $env:GROQ_API_KEY in terminal")
        self.assertNotIn("$env:GROQ_API_KEY", s_env_var)
        self.assertIn("[REDACTED_SENSITIVE]", s_env_var)

        # Benign log messages stay readable.
        s_ok = scrub("[TOOL] scroll | dir=down notches=5 delta=-600 target='Chrome'")
        self.assertEqual(s_ok, "[TOOL] scroll | dir=down notches=5 delta=-600 target='Chrome'")

    def test_save_last_audio_defaults_false_and_skips_write(self) -> None:
        import mivi.audio.audio_io as audio_io

        self.assertIn("debug", config.DEFAULT_CONFIG)
        self.assertFalse(config.DEFAULT_CONFIG["debug"]["save_last_audio"])

        old_val = config.DEBUG_SAVE_LAST_AUDIO
        try:
            config.DEBUG_SAVE_LAST_AUDIO = False
            with tempfile.TemporaryDirectory() as tmp:
                wav_target = Path(tmp) / "last_capture.wav"
                with patch.object(audio_io, "is_test_run", return_value=False), \
                     patch.object(audio_io, "LOGS_DIR", Path(tmp)), \
                     patch.object(audio_io, "LAST_CAPTURE_WAV", wav_target):
                    res = audio_io._save_last_capture(b"RIFF1234", peak=0.1, rms=0.05)
                self.assertIsNone(res)
                self.assertFalse(wav_target.exists())

                # When explicitly enabled (outside tests), it writes.
                config.DEBUG_SAVE_LAST_AUDIO = True
                with patch.object(audio_io, "is_test_run", return_value=False), \
                     patch.object(audio_io, "LOGS_DIR", Path(tmp)), \
                     patch.object(audio_io, "LAST_CAPTURE_WAV", wav_target):
                    res_on = audio_io._save_last_capture(b"RIFF1234", peak=0.1, rms=0.05)
                self.assertEqual(res_on, wav_target)
                self.assertTrue(wav_target.exists())
        finally:
            config.DEBUG_SAVE_LAST_AUDIO = old_val


class Task4DoctorConfigDriftTests(unittest.TestCase):
    def test_find_missing_config_keys_detects_nested_and_top_level_drift(self) -> None:
        import mivi.core.doctor as doctor

        example = {
            "audio": {"tts_provider": "edge_tts", "whisper_prompt": "Open Chrome, auto scroll"},
            "browser": {"bridge_port": 17373, "allowed_extension_ids": []},
            "debug": {"save_last_audio": False},
            "safety": {"confirm_terminal_enter": True},
        }
        local = {
            "audio": {"tts_provider": "elevenlabs"},
            "browser": {"bridge_port": 17373},
        }
        missing = doctor.find_missing_config_keys(local, example)
        self.assertIn("audio.whisper_prompt", missing)
        self.assertIn("browser.allowed_extension_ids", missing)
        self.assertIn("debug", missing)
        self.assertIn("safety", missing)

    def test_doctor_config_audit_warns_drift_elevenlabs_prompt_and_legacy_secret(self) -> None:
        import io
        from contextlib import redirect_stdout
        import yaml
        import mivi.core.doctor as doctor

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg_file = base / "config.yaml"
            ex_file = base / "config.example.yaml"
            notes_dir = base / "notes"
            notes_dir.mkdir()
            (notes_dir / "bridge_secret.json").write_text('{"secret":"' + "a" * 64 + '"}', encoding="utf-8")
            cfg_file.write_text(
                yaml.safe_dump({
                    "audio": {
                        "tts_provider": "elevenlabs",
                        "use_elevenlabs": True,
                        "whisper_prompt": "hello",
                    },
                    "browser": {"bridge_port": 17373},
                }),
                encoding="utf-8",
            )
            ex_file.write_text(
                yaml.safe_dump({
                    "audio": {
                        "tts_provider": "edge_tts",
                        "use_elevenlabs": False,
                        "whisper_prompt": "Open Chrome, close tab, auto scroll",
                    },
                    "browser": {"bridge_port": 17373, "allowed_extension_ids": []},
                    "debug": {"save_last_audio": False},
                    "features": {"auto_scroll": False},
                    "safety": {"confirm_terminal_enter": True},
                    "capture": {"default_fps": 30},
                }),
                encoding="utf-8",
            )

            buf = io.StringIO()
            with patch.object(doctor, "BASE_DIR", base), \
                 patch.object(config, "NOTES_DIR", notes_dir), \
                 patch.object(doctor, "_PASS", 0), \
                 patch.object(doctor, "_WARN", 0), \
                 patch.object(doctor, "_FAIL", 0), \
                 redirect_stdout(buf):
                doctor._check_config_drift()
            out = buf.getvalue()
            self.assertIn("[CONFIG]", out)
            self.assertIn("browser.allowed_extension_ids", out)
            self.assertIn("edge_tts", out)
            self.assertIn("whisper_prompt", out)
            self.assertIn("bridge_secret.json", out)

    def test_sync_config_preserves_user_values_and_creates_backup(self) -> None:
        import yaml
        import mivi.core.doctor as doctor

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg_file = base / "config.yaml"
            ex_file = base / "config.example.yaml"
            backup_dir = base / "LocalAppData" / "Mivi" / "backups"
            cfg_file.write_text(
                yaml.safe_dump({
                    "browser": {"bridge_port": 19999},
                    "audio": {"edge_tts_voice": "en-US-AriaNeural"},
                }),
                encoding="utf-8",
            )
            ex_file.write_text(
                yaml.safe_dump({
                    "browser": {"bridge_port": 17373, "allowed_extension_ids": []},
                    "audio": {"edge_tts_voice": "en-IN-NeerjaNeural", "tts_provider": "edge_tts"},
                    "debug": {"save_last_audio": False},
                }),
                encoding="utf-8",
            )
            added, backup = doctor.sync_config_file(
                config_path=cfg_file,
                example_path=ex_file,
                backup_dir=backup_dir,
            )
            self.assertTrue(added)
            self.assertIsNotNone(backup)
            self.assertTrue(backup.is_file())
            self.assertEqual(backup.parent, backup_dir)

            updated = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
            self.assertEqual(updated["browser"]["bridge_port"], 19999)
            self.assertEqual(updated["browser"]["allowed_extension_ids"], [])
            self.assertEqual(updated["audio"]["edge_tts_voice"], "en-US-AriaNeural")
            self.assertEqual(updated["audio"]["tts_provider"], "edge_tts")
            self.assertEqual(updated["debug"]["save_last_audio"], False)


if __name__ == "__main__":
    unittest.main()
