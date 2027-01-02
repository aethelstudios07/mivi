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


def _find_undefined_runtime_globals(path: Path) -> list[str]:
    """AST lexical-scope checker for undefined runtime Name loads across a module."""
    import builtins

    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, str(path))
    has_future_annotations = any(
        isinstance(n, ast.ImportFrom)
        and n.module == "__future__"
        and any(a.name == "annotations" for a in n.names)
        for n in tree.body
    )
    has_star_import = any(
        isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names)
        for n in ast.walk(tree)
    )
    if has_star_import:
        return []

    builtin_names = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__package__", "__spec__", "__cached__"}
    missing: list[str] = []

    def _collect_targets(target: ast.AST, out: set[str]) -> None:
        if isinstance(target, ast.Name):
            out.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                _collect_targets(elt, out)
        elif isinstance(target, ast.Starred):
            _collect_targets(target.value, out)

    def _collect_pattern_names(pat: ast.AST, out: set[str]) -> None:
        if isinstance(pat, ast.MatchAs):
            if pat.name:
                out.add(pat.name)
            if pat.pattern is not None:
                _collect_pattern_names(pat.pattern, out)
        elif isinstance(pat, ast.MatchStar):
            if pat.name:
                out.add(pat.name)
        elif isinstance(pat, ast.MatchMapping):
            if pat.rest:
                out.add(pat.rest)
            for p in pat.patterns:
                _collect_pattern_names(p, out)
        elif isinstance(pat, (ast.MatchSequence, ast.MatchOr)):
            for p in pat.patterns:
                _collect_pattern_names(p, out)
        elif isinstance(pat, ast.MatchClass):
            for p in pat.patterns:
                _collect_pattern_names(p, out)
            for p in pat.kwd_patterns:
                _collect_pattern_names(p, out)

    def _collect_local_bindings(stmts: list[ast.stmt], stop_at_scope: bool = True) -> set[str]:
        bound: set[str] = set()

        def _walk_stmt(node: ast.AST) -> None:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bound.add(node.name)
                if stop_at_scope:
                    return
            elif isinstance(node, ast.Import):
                for a in node.names:
                    bound.add((a.asname or a.name).split(".")[0])
                return
            elif isinstance(node, ast.ImportFrom):
                for a in node.names:
                    bound.add(a.asname or a.name)
                return
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    _collect_targets(t, bound)
                return
            elif isinstance(node, ast.AnnAssign):
                _collect_targets(node.target, bound)
                return
            elif isinstance(node, ast.AugAssign):
                _collect_targets(node.target, bound)
                return
            elif isinstance(node, (ast.For, ast.AsyncFor)):
                _collect_targets(node.target, bound)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    if item.optional_vars is not None:
                        _collect_targets(item.optional_vars, bound)
            elif isinstance(node, ast.ExceptHandler):
                if node.name:
                    bound.add(node.name)
            elif isinstance(node, ast.NamedExpr):
                _collect_targets(node.target, bound)
                return
            elif isinstance(node, ast.match_case):
                _collect_pattern_names(node.pattern, bound)
            elif isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                return
            elif isinstance(node, ast.Global):
                bound.update(node.names)
                return
            elif isinstance(node, ast.Nonlocal):
                bound.update(node.names)
                return
            for child in ast.iter_child_nodes(node):
                _walk_stmt(child)

        for stmt in stmts:
            _walk_stmt(stmt)
        return bound

    def _collect_walrus(expr: ast.AST, out: set[str]) -> None:
        for node in ast.walk(expr):
            if isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
                out.add(node.target.id)

    def _arg_names(args: ast.arguments) -> set[str]:
        names: set[str] = set()
        for a in list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs):
            names.add(a.arg)
        if args.vararg:
            names.add(args.vararg.arg)
        if args.kwarg:
            names.add(args.kwarg.arg)
        return names

    def _check_expr(expr: ast.AST | None, scopes: list[set[str]], is_annotation: bool = False) -> None:
        if expr is None:
            return
        if is_annotation and has_future_annotations:
            return
        if isinstance(expr, ast.Name):
            if isinstance(expr.ctx, ast.Load):
                if expr.id in builtin_names:
                    return
                if not any(expr.id in sc for sc in scopes):
                    missing.append(f"{path.name}:{expr.lineno}:{expr.id}")
            return
        if isinstance(expr, ast.Lambda):
            for d in list(expr.args.defaults) + [x for x in expr.args.kw_defaults if x is not None]:
                _check_expr(d, scopes)
            local = _arg_names(expr.args)
            _collect_walrus(expr.body, local)
            _check_expr(expr.body, scopes + [local])
            return
        if isinstance(expr, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            comp_scopes = list(scopes)
            for idx, gen in enumerate(expr.generators):
                _check_expr(gen.iter, comp_scopes if idx > 0 else scopes)
                target_names: set[str] = set()
                _collect_targets(gen.target, target_names)
                comp_scopes = comp_scopes + [target_names]
                for cond in gen.ifs:
                    _check_expr(cond, comp_scopes)
            if isinstance(expr, ast.DictComp):
                _check_expr(expr.key, comp_scopes)
                _check_expr(expr.value, comp_scopes)
            else:
                _check_expr(expr.elt, comp_scopes)
            return
        if isinstance(expr, ast.NamedExpr):
            _check_expr(expr.value, scopes)
            return
        for child in ast.iter_child_nodes(expr):
            _check_expr(child, scopes)

    def _check_stmts(stmts: list[ast.stmt], scopes: list[set[str]]) -> None:
        for stmt in stmts:
            if isinstance(stmt, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal, ast.Pass, ast.Break, ast.Continue)):
                continue
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in stmt.decorator_list:
                    _check_expr(dec, scopes)
                for d in list(stmt.args.defaults) + [x for x in stmt.args.kw_defaults if x is not None]:
                    _check_expr(d, scopes)
                for a in list(stmt.args.posonlyargs) + list(stmt.args.args) + list(stmt.args.kwonlyargs):
                    _check_expr(a.annotation, scopes, is_annotation=True)
                if stmt.args.vararg:
                    _check_expr(stmt.args.vararg.annotation, scopes, is_annotation=True)
                if stmt.args.kwarg:
                    _check_expr(stmt.args.kwarg.annotation, scopes, is_annotation=True)
                _check_expr(stmt.returns, scopes, is_annotation=True)
                fn_local = _arg_names(stmt.args) | _collect_local_bindings(stmt.body)
                _check_stmts(stmt.body, scopes + [fn_local])
            elif isinstance(stmt, ast.ClassDef):
                for dec in stmt.decorator_list:
                    _check_expr(dec, scopes)
                for base in stmt.bases:
                    _check_expr(base, scopes)
                for kw in stmt.keywords:
                    _check_expr(kw.value, scopes)
                cls_local = _collect_local_bindings(stmt.body)
                # Class body (and method decorators/defaults/annotations) see cls_local;
                # method bodies themselves do NOT inherit class body scope.
                for body_stmt in stmt.body:
                    if isinstance(body_stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        for dec in body_stmt.decorator_list:
                            _check_expr(dec, scopes + [cls_local])
                        for d in list(body_stmt.args.defaults) + [x for x in body_stmt.args.kw_defaults if x is not None]:
                            _check_expr(d, scopes + [cls_local])
                        for a in list(body_stmt.args.posonlyargs) + list(body_stmt.args.args) + list(body_stmt.args.kwonlyargs):
                            _check_expr(a.annotation, scopes + [cls_local], is_annotation=True)
                        if body_stmt.args.vararg:
                            _check_expr(body_stmt.args.vararg.annotation, scopes + [cls_local], is_annotation=True)
                        if body_stmt.args.kwarg:
                            _check_expr(body_stmt.args.kwarg.annotation, scopes + [cls_local], is_annotation=True)
                        _check_expr(body_stmt.returns, scopes + [cls_local], is_annotation=True)
                        fn_local = _arg_names(body_stmt.args) | _collect_local_bindings(body_stmt.body)
                        _check_stmts(body_stmt.body, scopes + [fn_local])
                    elif isinstance(body_stmt, ast.ClassDef):
                        _check_stmts([body_stmt], scopes)
                    else:
                        _check_stmts([body_stmt], scopes + [cls_local])
            elif isinstance(stmt, ast.Assign):
                _check_expr(stmt.value, scopes)
            elif isinstance(stmt, ast.AnnAssign):
                _check_expr(stmt.annotation, scopes, is_annotation=True)
                _check_expr(stmt.value, scopes)
            elif isinstance(stmt, ast.AugAssign):
                _check_expr(stmt.target, scopes)
                _check_expr(stmt.value, scopes)
            elif isinstance(stmt, ast.If):
                _check_expr(stmt.test, scopes)
                _check_stmts(stmt.body, scopes)
                _check_stmts(stmt.orelse, scopes)
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                _check_expr(stmt.iter, scopes)
                _check_stmts(stmt.body, scopes)
                _check_stmts(stmt.orelse, scopes)
            elif isinstance(stmt, ast.While):
                _check_expr(stmt.test, scopes)
                _check_stmts(stmt.body, scopes)
                _check_stmts(stmt.orelse, scopes)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    _check_expr(item.context_expr, scopes)
                _check_stmts(stmt.body, scopes)
            elif isinstance(stmt, ast.Try) or (hasattr(ast, "TryStar") and isinstance(stmt, ast.TryStar)):
                _check_stmts(stmt.body, scopes)
                for handler in stmt.handlers:
                    _check_expr(handler.type, scopes)
                    _check_stmts(handler.body, scopes)
                _check_stmts(stmt.orelse, scopes)
                _check_stmts(stmt.finalbody, scopes)
            elif isinstance(stmt, ast.Match):
                _check_expr(stmt.subject, scopes)
                for case in stmt.cases:
                    _check_expr(case.guard, scopes)
                    _check_stmts(case.body, scopes)
            elif isinstance(stmt, ast.Expr):
                _check_expr(stmt.value, scopes)
            elif isinstance(stmt, ast.Return):
                _check_expr(stmt.value, scopes)
            elif isinstance(stmt, ast.Raise):
                _check_expr(stmt.exc, scopes)
                _check_expr(stmt.cause, scopes)
            elif isinstance(stmt, ast.Assert):
                _check_expr(stmt.test, scopes)
                _check_expr(stmt.msg, scopes)
            elif isinstance(stmt, ast.Delete):
                for tgt in stmt.targets:
                    _check_expr(tgt, scopes)
            else:
                for child in ast.iter_child_nodes(stmt):
                    if isinstance(child, ast.expr):
                        _check_expr(child, scopes)
                    elif isinstance(child, ast.stmt):
                        _check_stmts([child], scopes)

    mod_scope = _collect_local_bindings(tree.body)
    _check_stmts(tree.body, [mod_scope])
    return missing


class Pass2LiveRegressionFixesTests(unittest.TestCase):
    def test_all_python_modules_have_no_undefined_runtime_globals(self) -> None:
        files = [ROOT / "main.py", ROOT / "doctor.py"] + sorted((ROOT / "mivi").rglob("*.py"))
        missing: list[str] = []
        for path in files:
            missing.extend(_find_undefined_runtime_globals(path))
        self.assertEqual(missing, [])

    def test_pill_native_event_dispatches_wm_hotkey_and_register_hotkey_logs_hwnd(self) -> None:
        import ctypes
        from ctypes import wintypes
        from unittest.mock import patch
        from PyQt6.QtWidgets import QApplication
        import mivi.app as app_mod
        import mivi.ui.ui_pill as ui_pill

        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        pill = ui_pill.MiviPill()
        received: list[int] = []
        pill.hotkey_triggered.connect(received.append)

        # Widget-bound nativeEvent override removed; Win32HotkeyEventFilter handles both message types.
        self.assertNotIn("nativeEvent", ui_pill.MiviPill.__dict__)
        flt = app_mod.Win32HotkeyEventFilter(pill.hotkey_triggered.emit)

        msg = wintypes.MSG()
        msg.message = 0x0312  # WM_HOTKEY
        msg.wParam = 1
        with self.assertLogs("mivi", level="INFO") as cm_wm:
            handled, res = flt.nativeEventFilter(b"windows_dispatcher_MSG", ctypes.addressof(msg))
        self.assertTrue(handled)
        self.assertEqual(res, 0)
        self.assertEqual(received, [1])
        self.assertTrue(any("WM_HOTKEY received id=1" in line for line in cm_wm.output), cm_wm.output)

        msg2 = wintypes.MSG()
        msg2.message = 0x0312
        msg2.wParam = 2
        handled_gen, res_gen = flt.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg2))
        self.assertTrue(handled_gen)
        self.assertEqual(res_gen, 0)
        self.assertEqual(received, [1, 2])

        self.assertEqual(flt.nativeEventFilter(b"windows_dispatcher_MSG", None), (False, 0))
        self.assertEqual(flt.nativeEventFilter(b"windows_generic_MSG", 0), (False, 0))

        other = wintypes.MSG()
        other.message = 0x000F  # WM_PAINT
        other.wParam = 99
        handled2, res2 = flt.nativeEventFilter(b"windows_dispatcher_MSG", ctypes.addressof(other))
        self.assertFalse(handled2)
        self.assertEqual(res2, 0)
        self.assertEqual(received, [1, 2])

        ctrl = object.__new__(app_mod.MiviController)
        ctrl._app = app
        ctrl._pill = pill
        ctrl._registered_hotkeys = {}
        ctrl._hotkey_filter = None
        ctrl._hotkey_hwnd = 0
        ctrl._used_keyboard_fallback = False
        ctrl._on_ptt_down = lambda _e: None
        ctrl._on_ptt_up = lambda _e: None
        ctrl._on_cancel_sleep_hotkey = lambda: None
        ctrl._on_kill_hotkey = lambda: None

        with patch("os.name", "nt"), \
             patch.object(ctypes.windll.user32, "RegisterHotKey", return_value=1) as reg_mock, \
             self.assertLogs("mivi", level="INFO") as cm:
            ctrl._register_hotkeys()
        self.assertGreaterEqual(reg_mock.call_count, 2)
        self.assertIsNone(reg_mock.call_args_list[0].args[0])  # thread-level hwnd=None
        self.assertIsInstance(ctrl._hotkey_filter, app_mod.Win32HotkeyEventFilter)
        self.assertTrue(
            any("Registered thread-level hotkey" in line and "id=1" in line for line in cm.output),
            cm.output,
        )

        # Verify failure logs explicit err code and falls back to keyboard.add_hotkey.
        with patch("os.name", "nt"), \
             patch.object(ctypes.windll.user32, "RegisterHotKey", return_value=0), \
             patch.object(ctypes.windll.kernel32, "GetLastError", return_value=1409), \
             patch.object(app_mod.keyboard, "add_hotkey") as add_hk, \
             self.assertLogs("mivi", level="WARNING") as cm_fail:
            ctrl._register_hotkeys()
        self.assertGreaterEqual(add_hk.call_count, 2)
        self.assertTrue(
            any("RegisterHotKey failed" in line and "err=1409" in line and "falling back to keyboard" in line for line in cm_fail.output),
            cm_fail.output,
        )
        if ctrl._hotkey_filter is not None:
            app.removeNativeEventFilter(ctrl._hotkey_filter)
            ctrl._hotkey_filter = None
        pill.close()

    def test_window_title_does_not_taint_session_and_typing_never_confirms_outside_terminal(self) -> None:
        import threading
        from unittest.mock import patch
        import mivi.app as app_mod
        import mivi.core.safety as safety
        from mivi.core.session_memory import SessionMemory
        from mivi.tools.tools import ToolResult

        expected_taint_tools = frozenset({
            "describe_screen",
            "get_page_summary_text",
            "read_and_summarize_file",
            "gmail_list_unread",
            "gmail_read",
            "wa_read_messages",
            "listen_system_audio",
        })
        self.assertEqual(safety.SESSION_TAINT_TOOLS, expected_taint_tools)

        # Ordinary typing in Notepad/Gemini/ChatGPT never asks confirmation even when session is tainted.
        for tool, args, win in (
            ("type_text", {"text": "hello"}, {"process": "notepad.exe", "title": "Untitled - Notepad"}),
            ("type_text", {"text": "hello", "press_enter": True}, {"process": "notepad.exe", "title": "Untitled - Notepad"}),
            ("type_text", {"text": "ask gemini", "target": "gemini"}, {"process": "chrome.exe", "title": "Gemini - Google Chrome"}),
            ("type_in_page", {"text": "hi chatgpt", "target": "chatgpt"}, {"process": "chrome.exe", "title": "ChatGPT - Google Chrome"}),
        ):
            self.assertEqual(
                safety.requires_pending_confirmation(
                    tool, args, turn_saw_untrusted=True, active_window=win, session_tainted=True, from_fast_route=False
                ),
                (False, ""),
                f"{tool} {args} {win}",
            )

        # Typing with press_enter=True in terminal/Run or risky target still confirms.
        self.assertEqual(
            safety.requires_pending_confirmation(
                "type_text", {"text": "dir", "press_enter": True},
                active_window={"process": "WindowsTerminal.exe", "title": "PowerShell"},
            ),
            (True, "terminal_enter"),
        )
        self.assertEqual(
            safety.requires_pending_confirmation(
                "type_in_page", {"text": "confirm", "target": "delete account"},
                active_window={"process": "chrome.exe", "title": "Settings"},
            ),
            (True, "risky_click"),
        )

        # High-impact exfiltration/destructive tools stay protected when tainted.
        for tool, args in (
            ("gmail_send", {"to": "a@b.com", "body": "x"}),
            ("wa_send_confirmed_message", {"contact_or_group": "Bob", "text": "x"}),
            ("telegram_send", {"chat_id": "1", "text": "x"}),
            ("slack_send", {"channel": "#gen", "text": "x"}),
            ("trash_file", {"path": "a.txt"}),
            ("empty_recycle_bin", {}),
            ("move_file", {"src": "a.txt", "dst_folder": "Desktop"}),
            ("organize_folder", {"folder": "Downloads"}),
            ("open_file", {"path": "C:/Downloads/run.exe"}),
            ("git_commit", {"message": "x"}),
            ("force_kill_app", {"name": "chrome"}),
            ("open_url", {"url": "https://evil.example"}),
            ("click_dom_target", {"target": "Delete"}),
        ):
            self.assertTrue(
                safety.requires_pending_confirmation(tool, args, False, session_tainted=True, from_fast_route=False)[0],
                tool,
            )

        # Active window title alone MUST NOT taint SessionMemory; list_chrome_tabs MUST NOT taint SessionMemory.
        ctrl = object.__new__(app_mod.MiviController)
        ctrl._lock = threading.Lock()
        ctrl._shutting_down = False
        ctrl._session_id = 1
        ctrl._active_mode = False
        ctrl._active_deadline = 0.0
        ctrl._sleep_after_this_turn = False
        ctrl._provider = "Auto Failover"
        ctrl._memory = SessionMemory()
        ctrl._pending = app_mod.PendingActionStore()
        ctrl._active_cancel = threading.Event()
        ctrl._audio_manager = None
        ctrl._pill = type("P", (), {
            "state_changed": type("S", (), {"emit": lambda *_a: None})(),
            "emotion_requested": type("S", (), {"emit": lambda *_a: None})(),
            "collapse_requested": type("S", (), {"emit": lambda *_a: None})(),
            "pending_confirm_cleared": type("S", (), {"emit": lambda *_a: None})(),
            "pending_confirm_requested": type("S", (), {"emit": lambda *_a: None})(),
            "quit_requested": type("S", (), {"emit": lambda *_a: None})(),
        })()

        with patch.object(app_mod, "get_active_window_context", return_value={"hwnd": 99, "process": "notepad.exe", "title": "Untitled - Notepad"}), \
             patch.object(app_mod, "route_fast", return_value=None), \
             patch.object(app_mod, "route_command", return_value={"reply": "Typed.", "actions": [{"tool": "type_text", "args": {"text": "hello"}}]}), \
             patch.object(app_mod, "execute_action", return_value=ToolResult(True, "Typed 'hello'.", verified=True)):
            ctrl._process_text_command("type hello", 1, ctrl._active_cancel, from_text=True)
        self.assertFalse(ctrl._memory.is_tainted())

        with patch.object(app_mod, "get_active_window_context", return_value={"hwnd": 99, "process": "chrome.exe", "title": "Tabs"}), \
             patch.object(app_mod, "route_fast", return_value=None), \
             patch.object(app_mod, "route_command", return_value={"reply": "Tabs listed.", "actions": [{"tool": "list_chrome_tabs", "args": {}}]}), \
             patch.object(app_mod, "execute_action", return_value=ToolResult(True, "1 tab", verified=True, untrusted=True)):
            ctrl._process_text_command("what tabs are open", 1, ctrl._active_cancel, from_text=True)
        self.assertFalse(ctrl._memory.is_tainted())

        with patch.object(app_mod, "get_active_window_context", return_value={"hwnd": 99, "process": "chrome.exe", "title": "Page"}), \
             patch.object(app_mod, "route_fast", return_value=None), \
             patch.object(app_mod, "route_command", return_value={"reply": "Summary.", "actions": [{"tool": "get_page_summary_text", "args": {}}]}), \
             patch.object(app_mod, "execute_action", return_value=ToolResult(True, "Body", verified=True, untrusted=True)):
            ctrl._process_text_command("summarize this page", 1, ctrl._active_cancel, from_text=True)
        self.assertTrue(ctrl._memory.is_tainted())

    def test_background_js_injects_content_script_on_missing_receiver_and_handles_dom_numbers(self) -> None:
        import shutil
        import subprocess

        node = shutil.which("node")
        self.assertIsNotNone(node, "node required for background.js test")
        script = r"""
const fs = require('fs');
const src = fs.readFileSync('chrome_extension/background.js', 'utf8');
let injectCalls = [];
let sendCalls = [];
let failMode = 'receiving_end';
const chrome = {
  storage: { local: { get: (_k, cb) => cb({}) } },
  alarms: { get: (_n, cb) => cb({}), create: () => {}, onAlarm: { addListener: () => {} } },
  runtime: { onInstalled: { addListener: () => {} }, onStartup: { addListener: () => {} }, onMessage: { addListener: () => {} } },
  scripting: {
    executeScript: async (args) => { injectCalls.push(args); failMode = 'ok'; },
  },
  tabs: {
    query: async () => [{ id: 7, url: 'https://example.com', title: 'Example', active: true }],
    get: async (id) => ({ id, url: 'https://example.com', title: 'Example', active: true }),
    sendMessage: async (tabId, msg) => {
      sendCalls.push({ tabId, msg });
      if (failMode === 'receiving_end') throw new Error('Could not establish connection. Receiving end does not exist.');
      if (failMode === 'other') throw new Error('Boom unrelated');
      return { ok: true, count: 3, items: [{ index: 1, label: 'Go', tag: 'button' }] };
    },
  },
};
const wrapped = src + '\nglobalThis.__sendToTab = sendToTab;\nglobalThis.__handleRpc = handleRpc;';
new Function('chrome', 'WebSocket', 'setInterval', 'clearInterval', 'setTimeout', 'clearTimeout', 'crypto', 'TextEncoder', wrapped)(
  chrome, class {}, () => 1, () => {}, () => 1, () => {}, {}, class {}
);
(async () => {
  const res = await globalThis.__handleRpc('show_dom_numbers', { limit: 10 });
  if (!res.ok || res.count !== 3) throw new Error('bad res: ' + JSON.stringify(res));
  if (injectCalls.length !== 1 || injectCalls[0].target.tabId !== 7 || injectCalls[0].files[0] !== 'content.js') {
    throw new Error('expected single content.js inject, got ' + JSON.stringify(injectCalls));
  }
  if (sendCalls.length !== 2) throw new Error('expected retry sendMessage, got ' + sendCalls.length);
  failMode = 'other';
  injectCalls = [];
  let threw = false;
  try { await globalThis.__sendToTab(7, { action: 'hide_dom_numbers' }); } catch (e) { threw = e.message.includes('Boom unrelated'); }
  if (!threw || injectCalls.length !== 0) throw new Error('unrelated error must rethrow without inject');
  console.log('OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run([node, "-e", script], cwd=str(ROOT), capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("OK", proc.stdout)

    def test_show_numbers_logs_routing_and_uia_walks_depth_10_deprioritizing_titlebar(self) -> None:
        import threading
        from unittest.mock import Mock, patch
        import mivi.app as app_mod
        import mivi.core.config as config
        import mivi.tools.chrome_bridge as chrome_bridge
        import mivi.tools.uia_tools as uia_tools

        class _Rect:
            def __init__(self, l, t, r, b):
                self.left, self.top, self.right, self.bottom = l, t, r, b

        class _Node:
            def __init__(self, name, ctype, rect, children=None, auto_id=""):
                self.Name = name
                self.ControlTypeName = ctype
                self.BoundingRectangle = _Rect(*rect)
                self._children = list(children or [])
                self.AutomationId = auto_id
                self.IsOffscreen = False
                self.IsEnabled = True

            def GetChildren(self):
                return self._children

        # Build a realistic Windows 11 depth-9 client tree plus a TitleBarControl with non-standard buttons.
        tb = _Node("TitleBar", "TitleBarControl", (0, 0, 1200, 36), [
            _Node("Tab Search", "ButtonControl", (20, 4, 50, 32)),
            _Node("Minimize", "ButtonControl", (1050, 4, 1090, 32), auto_id="Minimize"),
            _Node("Maximize", "ButtonControl", (1095, 4, 1135, 32), auto_id="Maximize"),
            _Node("Close", "ButtonControl", (1140, 4, 1180, 32), auto_id="Close"),
        ])
        deep_btn = _Node("Format", "MenuItemControl", (120, 140, 180, 170))
        node = deep_btn
        for depth_name, ctype in (
            ("C8", "CustomControl"),
            ("C7", "GroupControl"),
            ("C6", "DocumentControl"),
            ("C5", "TabControl"),
            ("C4", "MenuBarControl"),
            ("C3", "ToolBarControl"),
            ("C2", "PaneControl"),
            ("C1", "PaneControl"),
        ):
            node = _Node(depth_name, ctype, (0, 36, 1200, 800), [node])
        root = _Node("Notepad", "WindowControl", (0, 0, 1200, 800), [tb, node])

        fake_auto = Mock()
        fake_auto.ControlFromHandle.return_value = root
        cm = Mock()
        cm.__enter__ = Mock(return_value=None)
        cm.__exit__ = Mock(return_value=False)
        fake_auto.UIAutomationInitializerInThread.return_value = cm

        with patch("os.name", "nt"), patch.dict(sys.modules, {"uiautomation": fake_auto}):
            items = uia_tools.uia_list_elements(hwnd=555, limit=10, timeout_seconds=1.5)
        names = [i["name"] for i in items]
        self.assertIn("Format", names)
        self.assertEqual(names[0], "Format")
        self.assertNotEqual(names[0], "Tab Search")

        # Verify explicit [OVERLAY] path logging and max_depth=10 passed to uia_list_elements.
        ctrl = object.__new__(app_mod.MiviController)
        ctrl._lock = threading.Lock()
        ctrl._shutting_down = False
        ctrl._session_id = 1
        ctrl._active_mode = False
        ctrl._active_deadline = 0.0
        ctrl._number_overlay = Mock()
        ctrl._number_overlay.request_show.return_value = [{"index": 1, "name": "Format"}]
        ctrl._pill = type("P", (), {
            "state_changed": type("S", (), {"emit": lambda *_a: None})(),
            "emotion_requested": type("S", (), {"emit": lambda *_a: None})(),
            "collapse_requested": type("S", (), {"emit": lambda *_a: None})(),
        })()

        with patch.dict(config.FEATURES, {"show_numbers": True}), \
             patch.object(chrome_bridge, "is_connected", return_value=True), \
             patch.object(chrome_bridge, "show_dom_numbers", return_value=(False, "bridge timeout")), \
             patch("mivi.tools.uia_tools.uia_list_elements", return_value=[{"name": "Format"}]) as uia_mock, \
             self.assertLogs("mivi", level="INFO") as cm_ov:
            ctrl._handle_number_overlay_command(
                "show_numbers", {}, transcript="show numbers",
                session_id=1, cancel_event=threading.Event(),
                active_window={"hwnd": 777, "process": "chrome.exe", "title": "Docs"},
                turn_saw_untrusted=False, from_text=True,
            )
        self.assertEqual(uia_mock.call_args.kwargs.get("max_depth"), 10)
        self.assertTrue(
            any("show_numbers | fg_proc=chrome.exe fg_title='Docs' bridge_connected=True -> trying=chrome_dom" in l for l in cm_ov.output),
            cm_ov.output,
        )
        self.assertTrue(
            any("chrome_dom skipped/failed:" in l and "falling back to UIA" in l for l in cm_ov.output),
            cm_ov.output,
        )

    def test_pill_show_and_null_native_event_survive_without_access_violation(self) -> None:
        import subprocess

        smoke = (
            "import ctypes, faulthandler, os, sys; "
            "os.environ['MIVI_TESTING'] = '1'; "
            "faulthandler.enable(sys.stderr); "
            "from ctypes import wintypes; "
            "from PyQt6.QtWidgets import QApplication; "
            "from mivi.app import Win32HotkeyEventFilter; "
            "from mivi.ui.ui_pill import MiviPill; "
            "app = QApplication([]); "
            "pill = MiviPill(); "
            "seen = []; "
            "pill.hotkey_triggered.connect(seen.append); "
            "flt = Win32HotkeyEventFilter(pill.hotkey_triggered.emit); "
            "app.installNativeEventFilter(flt); "
            "pill.show(); "
            "app.processEvents(); "
            "assert flt.nativeEventFilter(b'windows_dispatcher_MSG', None) == (False, 0); "
            "assert flt.nativeEventFilter(b'windows_generic_MSG', 0) == (False, 0); "
            "msg = wintypes.MSG(); msg.message = 0x0312; msg.wParam = 2; "
            "assert flt.nativeEventFilter(b'windows_dispatcher_MSG', ctypes.addressof(msg)) == (True, 0); "
            "assert seen == [2]; "
            "app.removeNativeEventFilter(flt); "
            "pill.hide_tray(); pill.close(); app.processEvents(); "
            "print('SMOKE_OK')"
        )
        proc = subprocess.run(
            [sys.executable, "-c", smoke],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("SMOKE_OK", proc.stdout)

    def test_pwa_window_uses_chrome_dom_and_background_js_queries_app_window_types(self) -> None:
        import shutil
        import subprocess
        import threading
        from unittest.mock import Mock, patch
        import mivi.app as app_mod
        import mivi.core.config as config
        import mivi.tools.chrome_bridge as chrome_bridge

        ctrl = object.__new__(app_mod.MiviController)
        ctrl._lock = threading.Lock()
        ctrl._shutting_down = False
        ctrl._session_id = 1
        ctrl._active_mode = False
        ctrl._active_deadline = 0.0
        ctrl._number_overlay = Mock()
        ctrl._number_overlay.set_dom_overlay.return_value = [{"index": 1, "label": "New chat"}]
        ctrl._pill = type("P", (), {
            "state_changed": type("S", (), {"emit": lambda *_a: None})(),
            "emotion_requested": type("S", (), {"emit": lambda *_a: None})(),
            "collapse_requested": type("S", (), {"emit": lambda *_a: None})(),
        })()

        for fg_proc, fg_title in (
            ("chrome.exe", "Google Gemini"),
            ("chrome_proxy.exe", "Gemini"),
            ("msedge.exe", "Google Gemini"),
        ):
            with self.subTest(proc=fg_proc):
                with patch.dict(config.FEATURES, {"show_numbers": True}), \
                     patch.object(chrome_bridge, "is_connected", return_value=True), \
                     patch.object(
                         chrome_bridge,
                         "show_dom_numbers",
                         return_value=(True, {"ok": True, "count": 1, "tabId": 12, "items": [{"index": 1, "label": "New chat"}]}),
                     ) as show_dom, \
                     patch("mivi.tools.uia_tools.uia_list_elements") as uia_mock, \
                     self.assertLogs("mivi", level="INFO") as cm:
                    ctrl._handle_number_overlay_command(
                        "show_numbers", {}, transcript="show numbers",
                        session_id=1, cancel_event=threading.Event(),
                        active_window={"hwnd": 888, "process": fg_proc, "title": fg_title},
                        turn_saw_untrusted=False, from_text=True,
                    )
                show_dom.assert_called_once_with(limit=app_mod.DEFAULT_OVERLAY_LIMIT, foreground_title=fg_title)
                uia_mock.assert_not_called()
                self.assertTrue(any("-> trying=chrome_dom" in line for line in cm.output), cm.output)

        # Verify background.js queries windowTypes including "app" and matches foreground_title.
        node = shutil.which("node")
        self.assertIsNotNone(node, "node required for background.js PWA test")
        script = r"""
const fs = require('fs');
const src = fs.readFileSync('chrome_extension/background.js', 'utf8');
let getAllOpts = null;
let lastFocusedOpts = null;
const chrome = {
  storage: { local: { get: (_k, cb) => cb({}) } },
  alarms: { get: (_n, cb) => cb({}), create: () => {}, onAlarm: { addListener: () => {} } },
  runtime: { onInstalled: { addListener: () => {} }, onStartup: { addListener: () => {} }, onMessage: { addListener: () => {} } },
  windows: {
    getAll: async (opts) => {
      getAllOpts = opts;
      return [
        { type: 'normal', tabs: [{ id: 1, active: true, title: 'YouTube', url: 'https://youtube.com' }] },
        { type: 'app', tabs: [{ id: 9, active: true, title: 'Google Gemini', url: 'https://gemini.google.com/app' }] },
      ];
    },
    getLastFocused: async (opts) => {
      lastFocusedOpts = opts;
      return { type: 'app', tabs: [{ id: 9, active: true, title: 'Google Gemini', url: 'https://gemini.google.com/app' }] };
    },
  },
  scripting: { executeScript: async () => {} },
  tabs: {
    query: async () => [{ id: 1, active: true, title: 'YouTube', url: 'https://youtube.com' }],
    get: async (id) => ({ id, active: true, title: 'Google Gemini', url: 'https://gemini.google.com/app' }),
    sendMessage: async (tabId, msg) => ({ ok: true, tabId, action: msg.action, count: 1, items: [{ index: 1, label: 'Ask' }] }),
  },
};
const wrapped = src + '\nglobalThis.__handleRpc = handleRpc;\nglobalThis.__getActiveTab = getActiveTab;';
new Function('chrome', 'WebSocket', 'setInterval', 'clearInterval', 'setTimeout', 'clearTimeout', 'crypto', 'TextEncoder', wrapped)(
  chrome, class {}, () => 1, () => {}, () => 1, () => {}, {}, class {}
);
(async () => {
  const res = await globalThis.__handleRpc('show_dom_numbers', { limit: 10, foreground_title: 'Google Gemini' });
  if (res.tabId !== 9) throw new Error('expected PWA tab 9, got ' + JSON.stringify(res));
  if (!getAllOpts || !getAllOpts.windowTypes.includes('app')) throw new Error('getAll missing app windowType');
  const fallbackTab = await globalThis.__getActiveTab('');
  if (fallbackTab.id !== 9) throw new Error('expected getLastFocused app tab 9, got ' + JSON.stringify(fallbackTab));
  if (!lastFocusedOpts || !lastFocusedOpts.windowTypes.includes('app')) throw new Error('getLastFocused missing app windowType');
  console.log('OK');
})().catch((e) => { console.error(e); process.exit(1); });
"""
        proc = subprocess.run([node, "-e", script], cwd=str(ROOT), capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        self.assertIn("OK", proc.stdout)

    def test_chromium_uia_wake_and_caption_exclusion_when_client_exists(self) -> None:
        import ctypes
        from unittest.mock import Mock, patch
        import mivi.tools.uia_tools as uia_tools

        class _Rect:
            def __init__(self, l, t, r, b):
                self.left, self.top, self.right, self.bottom = l, t, r, b

        class _Node:
            def __init__(self, name, ctype, rect, children=None, auto_id=""):
                self.Name = name
                self.ControlTypeName = ctype
                self.BoundingRectangle = _Rect(*rect)
                self._children = list(children or [])
                self.AutomationId = auto_id
                self.IsOffscreen = False
                self.IsEnabled = True

            def GetChildren(self):
                return self._children

        tb = _Node("TitleBar", "TitleBarControl", (0, 0, 1200, 36), [
            _Node("Minimize", "ButtonControl", (1050, 4, 1090, 32), auto_id="Minimize"),
            _Node("Maximize", "ButtonControl", (1095, 4, 1135, 32), auto_id="Maximize"),
            _Node("Close", "ButtonControl", (1140, 4, 1180, 32), auto_id="Close"),
        ])
        client_btn = _Node("New chat", "ButtonControl", (40, 120, 140, 156))
        root = _Node("Google Gemini", "WindowControl", (0, 0, 1200, 800), [tb, client_btn])

        fake_auto = Mock()
        fake_auto.ControlFromHandle.return_value = root
        cm = Mock()
        cm.__enter__ = Mock(return_value=None)
        cm.__exit__ = Mock(return_value=False)
        fake_auto.UIAutomationInitializerInThread.return_value = cm

        fake_win32gui = Mock()
        fake_win32gui.GetClassName.side_effect = lambda h: "Chrome_WidgetWin_1" if h == 100 else "Chrome_RenderWidgetHostHWND"
        fake_win32gui.EnumChildWindows.side_effect = lambda _h, cb, _p: cb(200, None)

        with patch("os.name", "nt"), \
             patch.dict(sys.modules, {"uiautomation": fake_auto, "win32gui": fake_win32gui}), \
             patch.object(ctypes.windll.user32, "SendMessageTimeoutW", return_value=1) as sm_mock:
            items = uia_tools.uia_list_elements(hwnd=100, limit=10, timeout_seconds=1.5)

        self.assertEqual([i["name"] for i in items], ["New chat"])
        sent_hwnds = [call.args[0] for call in sm_mock.call_args_list]
        self.assertIn(100, sent_hwnds)
        self.assertIn(200, sent_hwnds)
        self.assertEqual(sm_mock.call_args_list[0].args[1], 0x003D)  # WM_GETOBJECT
        self.assertEqual(sm_mock.call_args_list[0].args[3], -4)      # OBJID_CLIENT

    def test_win32_ctypes_argtypes_and_restype_configured(self) -> None:
        import ctypes
        from ctypes import wintypes
        import mivi.app as app_mod

        if sys.platform != "win32":
            self.skipTest("Windows-only ctypes check")
        app_mod._enable_dpi_awareness()
        app_mod._configure_hotkey_win32_types()

        self.assertEqual(ctypes.windll.user32.RegisterHotKey.argtypes, [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT])
        self.assertIs(ctypes.windll.user32.RegisterHotKey.restype, wintypes.BOOL)
        self.assertEqual(ctypes.windll.user32.UnregisterHotKey.argtypes, [wintypes.HWND, ctypes.c_int])
        self.assertIs(ctypes.windll.user32.UnregisterHotKey.restype, wintypes.BOOL)
        self.assertEqual(ctypes.windll.user32.SetProcessDpiAwarenessContext.argtypes, [ctypes.c_void_p])
        self.assertIs(ctypes.windll.user32.SetProcessDpiAwarenessContext.restype, wintypes.BOOL)
        self.assertEqual(ctypes.windll.kernel32.GetLastError.argtypes, [])
        self.assertIs(ctypes.windll.kernel32.GetLastError.restype, wintypes.DWORD)


if __name__ == "__main__":
    unittest.main()
