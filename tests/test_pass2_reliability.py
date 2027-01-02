"""Pass 2 runtime reliability offline tests (types, VAD/settle, STT, TTS, Chrome bridge, Win32)."""

from __future__ import annotations

import ast
import sys
import typing
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mivi.audio.audio_io as audio_io


class Task1TypingAndImportsTests(unittest.TestCase):
    def test_audio_io_edge_tts_loop_type_hints_resolve(self) -> None:
        # Evaluating get_type_hints() fails with NameError if Any is missing from module globals.
        hints = typing.get_type_hints(audio_io._EdgeTTSLoop.run_coro)
        self.assertIn("coro", hints)
        self.assertIn("return", hints)
        self.assertIs(hints["coro"], typing.Any)
        self.assertIs(hints["return"], typing.Any)

    def test_no_missing_typing_names_across_mivi(self) -> None:
        typing_names = {
            "Any", "Callable", "Optional", "Union", "Literal", "Sequence",
            "Mapping", "Iterable", "Iterator", "TypedDict", "Protocol",
        }
        files = [ROOT / "main.py", ROOT / "doctor.py"] + sorted((ROOT / "mivi").rglob("*.py"))
        missing_all: list[str] = []
        for path in files:
            src = path.read_text(encoding="utf-8")
            tree = ast.parse(src, str(path))
            defined: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        defined.add((a.asname or a.name).split(".")[0])
                elif isinstance(node, ast.ImportFrom):
                    for a in node.names:
                        defined.add(a.asname or a.name)
                elif isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    defined.add(node.name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and node.id in typing_names and node.id not in defined:
                    missing_all.append(f"{path.name}:{node.lineno}:{node.id}")
        self.assertEqual(missing_all, [])


class Task2PostTtsSettleAndAdaptiveVadTests(unittest.TestCase):
    def test_session_continue_uses_flush_preroll_and_post_tts_settle_ms(self) -> None:
        import threading
        from unittest.mock import patch
        import mivi.app as app_mod
        import mivi.core.config as config

        ctrl = object.__new__(app_mod.MiviController)
        ctrl._lock = threading.Lock()
        ctrl._shutting_down = False
        ctrl._live_active = False
        ctrl._active_mode = False
        ctrl._active_deadline = 0.0
        ctrl._busy = False
        ctrl._audio_manager = None
        ctrl._wake = type("W", (), {"take_preroll": lambda self: None, "pause": lambda self: None})()
        ctrl._active_cancel = threading.Event()
        ctrl._sleep_after_this_turn = False
        ctrl._session_id = 0
        ctrl._recording_ready = threading.Event()
        ctrl._last_wake_start_at = 0.0
        ctrl._wake_cooldown_seconds = 1.5

        captured_kwargs: dict = {}
        started = threading.Event()

        def fake_begin(*_args, **kwargs):
            captured_kwargs.update(kwargs)
            started.set()

        old_settle = getattr(config, "POST_TTS_SETTLE_MS", 300)
        try:
            config.POST_TTS_SETTLE_MS = 300
            with patch.object(ctrl, "_begin_listening", side_effect=fake_begin):
                ok = ctrl._start_active_listen(reset_timer=False)
            self.assertTrue(ok)
            self.assertTrue(started.wait(timeout=1.0))
        finally:
            config.POST_TTS_SETTLE_MS = old_settle

        self.assertTrue(captured_kwargs.get("flush_preroll"))
        self.assertEqual(captured_kwargs.get("settle_ms"), 300)
        self.assertEqual(captured_kwargs.get("source"), "session_continue")

    def test_adaptive_ambient_ema_no_rigid_0006_cap_and_low_speech_enters_vad(self) -> None:
        import mivi.core.config as config

        old_amb = audio_io.get_ambient_rms()
        old_min = config.MIN_VOICE_RMS
        old_mult = config.AMBIENT_MULTIPLIER
        try:
            config.MIN_VOICE_RMS = 0.0012
            config.AMBIENT_MULTIPLIER = 1.4
            audio_io.set_ambient_rms(0.0010)
            # Low speech rms=0.005 clearly exceeds floor=max(0.0012, 0.0014)=0.0014
            self.assertLessEqual(audio_io.get_proximity_floor(), 0.005)
            self.assertAlmostEqual(audio_io.get_proximity_floor(), 0.0014, places=4)

            # Higher ambient (e.g. loud AC / fan at 0.010) is NOT capped at rigid 0.0060.
            audio_io.set_ambient_rms(0.010)
            self.assertGreater(audio_io.get_proximity_floor(), 0.0060)
            self.assertAlmostEqual(audio_io.get_proximity_floor(), 0.014, places=4)

            # Verified quiet non-speech EMA (alpha=0.02) adapts ambient downward cleanly.
            before = audio_io.get_ambient_rms()
            audio_io.update_idle_ambient_ema(0.002, vad_prob=0.05)
            after = audio_io.get_ambient_rms()
            self.assertLess(after, before)
            self.assertAlmostEqual(after, before * 0.98 + 0.002 * 0.02, places=6)

            # Speech frame (vad_prob >= 0.25) MUST NOT pull ambient upward.
            audio_io.update_idle_ambient_ema(0.05, vad_prob=0.80)
            self.assertAlmostEqual(audio_io.get_ambient_rms(), after, places=6)
        finally:
            config.MIN_VOICE_RMS = old_min
            config.AMBIENT_MULTIPLIER = old_mult
            audio_io.set_ambient_rms(old_amb)


class Task3GeminiTranscribeAndDoctorCheckSttTests(unittest.TestCase):
    def test_config_exposes_stt_language_codes_and_custom_vocabulary(self) -> None:
        import mivi.core.config as config

        stt_cfg = config.DEFAULT_CONFIG["models"]["stt"]
        self.assertEqual(stt_cfg["language_codes"], [])
        self.assertIsInstance(stt_cfg["custom_vocabulary"], list)
        for term in ("show numbers", "hide numbers", "start dictation", "auto scroll"):
            self.assertIn(term, stt_cfg["custom_vocabulary"])

    def test_gemini_transcribe_uses_cached_client_vocab_and_interactions_fallback(self) -> None:
        import types as py_types
        from unittest.mock import Mock, patch
        import mivi.core.config as config

        audio_io._gemini_stt_clients.clear()
        calls: list[dict] = []

        class _FakeModels:
            def generate_content(self, **kwargs):
                calls.append({"path": "generate_content", **kwargs})
                if kwargs.get("model") == "gemini-transcribe-1":
                    raise RuntimeError("unsupported audio_transcription_config")
                return py_types.SimpleNamespace(text="hello from backup")

        class _FakeInteractions:
            def create(self, **kwargs):
                calls.append({"path": "interactions", **kwargs})
                return py_types.SimpleNamespace(output_text="hello from interactions")

        fake_client = py_types.SimpleNamespace(models=_FakeModels(), interactions=_FakeInteractions())
        factory = Mock(return_value=fake_client)

        with patch.object(config, "GEMINI_API_KEY", "AIzaFakeKeyForUnitTest123456"), \
             patch.object(config, "STT_GEMINI_MODEL", "gemini-transcribe-1"), \
             patch.object(config, "STT_GEMINI_BACKUP_MODEL", "gemini-3.8-flash"), \
             patch.object(config, "STT_LANGUAGE_CODES", ["en", "hi"]), \
             patch.object(config, "STT_CUSTOM_VOCABULARY", ["auto scroll", "miniplayer"]), \
             patch("google.genai.Client", factory):
            out1 = audio_io._transcribe_gemini_provider(b"RIFF\x00\x00\x00\x00WAVEfmt ")
            out2 = audio_io._transcribe_gemini_provider(b"RIFF\x00\x00\x00\x00WAVEfmt ")

        self.assertEqual(out1, "hello from interactions")
        self.assertEqual(out2, "hello from interactions")
        self.assertEqual(factory.call_count, 1)  # persistent client reused
        inter_call = next(c for c in calls if c["path"] == "interactions")
        tc = inter_call["generation_config"]["transcription_config"]
        self.assertEqual(tc["language_codes"], ["en", "hi"])
        self.assertEqual(tc["custom_vocabulary"], ["auto scroll", "miniplayer"])

    def test_doctor_check_stt_runs_all_configured_providers(self) -> None:
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        import mivi.core.config as config
        import mivi.core.doctor as doctor

        buf = io.StringIO()
        with patch.object(config, "STT_ORDER", ["groq_turbo", "gemini_transcribe"]), \
             patch.object(audio_io, "_transcribe_groq_provider", return_value=""), \
             patch.object(audio_io, "_transcribe_gemini_provider", side_effect=RuntimeError("HTTP 429")), \
             redirect_stdout(buf):
            rc = doctor.main(["--check-stt"])
        out = buf.getvalue()
        self.assertIn("groq_turbo", out)
        self.assertIn("gemini_transcribe", out)
        self.assertIn("HTTP 429", out)
        self.assertEqual(rc, 1)


class Task4ReliableTtsPlaybackTests(unittest.TestCase):
    def test_tts_never_passes_bytesio_to_pygame_music_load(self) -> None:
        import inspect
        import numpy as np
        from unittest.mock import patch

        src = inspect.getsource(audio_io.TTSPlayer._play_audio_bytes)
        self.assertNotIn("pygame.mixer.music.load(stream", src)

        player = audio_io.TTSPlayer()
        loaded_args: list = []

        class _FakeMusic:
            @staticmethod
            def load(target, *rest):
                loaded_args.append((target, rest))
                assert not hasattr(target, "read"), "Must never pass BytesIO to pygame.mixer.music.load"

            @staticmethod
            def play():
                pass

            @staticmethod
            def get_busy():
                return False

            @staticmethod
            def stop():
                pass

            @staticmethod
            def unload():
                pass

        # When PCM decode returns samples, sounddevice.OutputStream path is used directly.
        played_pcm = []
        with patch.object(audio_io, "_decode_audio_pcm", return_value=(np.zeros((1000, 1), dtype=np.float32), 24000)), \
             patch.object(player, "_play_pcm_sounddevice", side_effect=lambda s, sr, *a, **kw: (played_pcm.append((s.shape, sr)), True)[1]):
            player._play_audio_bytes(b"ID3fake", "mp3", None)
        self.assertEqual(played_pcm, [((1000, 1), 24000)])

        # When PCM decode is unavailable, fallback writes temp file path (NOT BytesIO) to pygame.
        with patch.object(audio_io, "_decode_audio_pcm", return_value=None), \
             patch.object(player, "_ensure_mixer", return_value=True), \
             patch.object(audio_io.pygame.mixer, "get_init", return_value=True), \
             patch.object(audio_io.pygame.mixer, "music", _FakeMusic):
            player._play_audio_bytes(b"ID3fake", "mp3", None)
        self.assertEqual(len(loaded_args), 1)
        self.assertIsInstance(loaded_args[0][0], str)
        self.assertTrue(loaded_args[0][0].endswith(".mp3"))


class Task5ChromeBridgeAndContentJsTests(unittest.TestCase):
    def test_manifest_and_content_js_guards_and_shadow_dom_helper(self) -> None:
        import json

        manifest = json.loads((ROOT / "chrome_extension" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("minimum_chrome_version"), "116")

        content_src = (ROOT / "chrome_extension" / "content.js").read_text(encoding="utf-8")
        self.assertIn("window.__miviContentLoaded", content_src)
        self.assertIn("function querySelectorAllDeep(", content_src)
        self.assertIn(".shadowRoot", content_src)

        bg_src = (ROOT / "chrome_extension" / "background.js").read_text(encoding="utf-8")
        self.assertIn("HEARTBEAT_MS = 20000", bg_src)
        self.assertIn('type: "ping"', bg_src)
        self.assertIn("chrome.alarms", bg_src)

    def test_bridge_multi_profile_pool_routing_ping_pong_and_fast_fail_disconnect(self) -> None:
        import asyncio
        import json
        import tempfile
        from unittest.mock import patch
        import mivi.tools.chrome_bridge as chrome_bridge

        valid_origin = "chrome-extension://" + "a" * 32

        class _PoolWs:
            def __init__(self, label: str):
                self.label = label
                self.sent: list[dict] = []
                self.incoming: asyncio.Queue = asyncio.Queue()
                self.closed_code = None
                self.state = type("S", (), {"name": "OPEN"})()
                self.request = type("Req", (), {"headers": {"Origin": valid_origin}})()

            async def send(self, data: str):
                msg = json.loads(data)
                self.sent.append(msg)
                # Auto-respond to RPCs when authenticated.
                if "method" in msg and msg["method"] == "list_tabs":
                    await self.incoming.put(json.dumps({
                        "id": msg["id"],
                        "ok": True,
                        "result": [{"id": 1, "active": True, "title": f"{self.label} Tab", "url": "https://example.com"}],
                    }))

            async def recv(self):
                return await self.incoming.get()

            async def close(self, code=1000, reason=""):
                self.closed_code = code
                self.state = type("S", (), {"name": "CLOSED"})()
                await self.incoming.put(None)

            def __aiter__(self):
                return self

            async def __anext__(self):
                item = await self.incoming.get()
                if item is None:
                    raise StopAsyncIteration
                return item

        async def scenario():
            with tempfile.TemporaryDirectory() as tmp:
                sp = Path(tmp) / "bridge_secret.bin"
                with patch("win32crypt.CryptProtectData", side_effect=lambda d, *_: b"DPAPI:" + d), \
                     patch("win32crypt.CryptUnprotectData", side_effect=lambda b, *_: ("desc", b[6:])):
                    secret = chrome_bridge.load_or_create_bridge_secret(sp)
                    srv = chrome_bridge.ChromeBridgeServer(secret_path=sp)

                    ws1 = _PoolWs("Work")
                    ws2 = _PoolWs("Personal")

                    t1 = asyncio.create_task(srv._handle_client(ws1))
                    await asyncio.sleep(0.02)
                    p1 = chrome_bridge.compute_client_proof(secret, ws1.sent[0]["server_nonce"], "c1")
                    await ws1.incoming.put(json.dumps({"type": "auth_response", "client_nonce": "c1", "client_proof": p1}))
                    await asyncio.sleep(0.02)

                    t2 = asyncio.create_task(srv._handle_client(ws2))
                    await asyncio.sleep(0.02)
                    p2 = chrome_bridge.compute_client_proof(secret, ws2.sent[0]["server_nonce"], "c2")
                    await ws2.incoming.put(json.dumps({"type": "auth_response", "client_nonce": "c2", "client_proof": p2}))
                    await asyncio.sleep(0.02)

                    # BOTH connections stay alive simultaneously (no overwrite/disconnect).
                    self.assertIsNone(ws1.closed_code)
                    self.assertIsNone(ws2.closed_code)
                    self.assertEqual(srv.connection_count(), 2)

                    # Ping/pong works on ws1.
                    await ws1.incoming.put(json.dumps({"type": "ping"}))
                    await asyncio.sleep(0.02)
                    self.assertIn({"type": "pong"}, ws1.sent)

                    # Populate cached titles and verify routing by foreground Chrome title.
                    srv._clients[1].tab_titles = ["work dashboard"]
                    srv._clients[2].tab_titles = ["personal youtube"]
                    with patch("mivi.tools.tools.get_active_window_context", return_value={"process": "chrome.exe", "title": "Work Dashboard - Google Chrome"}):
                        chosen = srv._select_connection()
                    self.assertIs(chosen.ws, ws1)
                    with patch("mivi.tools.tools.get_active_window_context", return_value={"process": "chrome.exe", "title": "Personal YouTube - Google Chrome"}):
                        chosen2 = srv._select_connection()
                    self.assertIs(chosen2.ws, ws2)

                    # Disconnect ws1 fails its pending future immediately without dropping ws2.
                    fut = asyncio.get_running_loop().create_future()
                    srv._clients[1].pending["req-drop"] = fut
                    await ws1.close()
                    await t1
                    self.assertTrue(fut.done())
                    with self.assertRaises(RuntimeError):
                        fut.result()
                    self.assertEqual(srv.connection_count(), 1)
                    await ws2.close()
                    await t2

        asyncio.run(scenario())


class Task6Win32ReliabilityTests(unittest.TestCase):
    def test_parse_win32_hotkey_codes(self) -> None:
        import mivi.app as app_mod

        self.assertEqual(app_mod.parse_win32_hotkey("f8"), (0, 0x77))
        self.assertEqual(app_mod.parse_win32_hotkey("shift+f8"), (0x0004, 0x77))
        self.assertEqual(app_mod.parse_win32_hotkey("ctrl+shift+m"), (0x0002 | 0x0004, 0x4D))
        self.assertIsNone(app_mod.parse_win32_hotkey("invalid_unknown_key"))

    def test_sendinput_struct_is_40_bytes_and_preserves_cf_dib_clipboard(self) -> None:
        import ctypes
        from unittest.mock import patch
        import mivi.audio.dictation as dictation
        import mivi.tools.tools as tools

        expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
        self.assertEqual(ctypes.sizeof(tools.INPUT), expected)

        with patch.object(tools, "_verify_foreground_for_input", return_value=(True, "", {"hwnd": 1, "process": "notepad.exe", "title": "Untitled"})), \
             patch.object(tools, "get_active_window_context", return_value={"hwnd": 1, "process": "notepad.exe", "title": "Untitled"}), \
             patch.object(tools, "clipboard_has_non_text", return_value=True), \
             patch.object(tools, "send_unicode_text", return_value=(True, "Typed via Unicode")) as uni_send, \
             patch.object(tools.pyperclip, "copy") as clip_copy, \
             patch.object(tools.pyautogui, "hotkey") as hk:
            ok, _msg = tools.type_text("hello world")
        self.assertTrue(ok)
        uni_send.assert_called_once_with("hello world")
        clip_copy.assert_not_called()
        hk.assert_not_called()

        with patch.object(tools, "clipboard_has_non_text", return_value=True), \
             patch.object(tools, "send_unicode_text", return_value=(True, "Typed via Unicode")) as uni_send2, \
             patch.object(dictation.pyperclip, "copy") as d_clip_copy:
            self.assertTrue(dictation._paste_preserving_clipboard("dictated words"))
        uni_send2.assert_called_once_with("dictated words")
        d_clip_copy.assert_not_called()

    def test_main_enables_faulthandler_only_outside_tests(self) -> None:
        main_src = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("faulthandler.enable", main_src)
        self.assertIn("crash.log", main_src)
        self.assertIn("MIVI_TESTING", main_src)


if __name__ == "__main__":
    unittest.main()
