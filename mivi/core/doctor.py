"""Standalone setup diagnostics for Mivi.

Usage:
  .\.venv\Scripts\python.exe doctor.py
  .\.venv\Scripts\python.exe doctor.py --no-network
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import importlib
import os
import re
import socket
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from mivi.core.paths import PROJECT_ROOT

BASE_DIR = PROJECT_ROOT

_PASS = 0
_WARN = 0
_FAIL = 0

_SECRET_PREFIXES = (
    ("OpenAI / OpenRouter key", re.compile(r"\bsk-(?:or-|proj-)?[A-Za-z0-9_-]{16,}")),
    ("Groq key", re.compile(r"\bgsk_[A-Za-z0-9_-]{16,}")),
    ("Google / Gemini key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}")),
    ("NVIDIA key", re.compile(r"\bnvapi-[A-Za-z0-9_-]{16,}")),
)


def _report(status: str, label: str, detail: str = "", fix: str = "") -> None:
    global _PASS, _WARN, _FAIL
    if status == "PASS":
        _PASS += 1
    elif status == "WARN":
        _WARN += 1
    else:
        _FAIL += 1
    suffix = f" — {detail}" if detail else ""
    print(f"[{status}] {label}{suffix}")
    if fix and status in {"WARN", "FAIL"}:
        print(f"       Fix: {fix}")


def _check_python_and_venv() -> None:
    ver = sys.version_info
    ver_str = f"{ver.major}.{ver.minor}.{ver.micro}"
    if (ver.major, ver.minor) >= (3, 10):
        _report("PASS", "Python version", ver_str)
    else:
        _report("FAIL", "Python version", ver_str, "Install Python 3.10+ and recreate .venv.")

    in_venv = (sys.prefix != sys.base_prefix) or (".venv" in str(sys.executable).lower())
    if in_venv:
        _report("PASS", "Virtual environment", sys.executable)
    else:
        _report(
            "WARN",
            "Virtual environment",
            f"Running outside .venv ({sys.executable})",
            r"Run .\.venv\Scripts\python.exe doctor.py",
        )


def _check_dependencies() -> None:
    required = (
        ("PyQt6", "PyQt6"),
        ("sounddevice", "sounddevice"),
        ("onnxruntime", "onnxruntime"),
        ("mss", "mss"),
        ("yaml", "pyyaml"),
        ("uiautomation", "uiautomation"),
        ("websockets", "websockets"),
        ("edge_tts", "edge-tts"),
        ("win32gui", "pywin32"),
    )
    for mod_name, pkg_name in required:
        if mod_name == "win32gui" and os.name != "nt":
            continue
        try:
            importlib.import_module(mod_name)
            _report("PASS", f"Import {mod_name}")
        except Exception as exc:
            _report(
                "FAIL",
                f"Import {mod_name}",
                type(exc).__name__,
                f"Run .\\.venv\\Scripts\\python.exe -m pip install {pkg_name}",
            )

    try:
        importlib.import_module("faster_whisper")
        _report("PASS", "Optional faster-whisper", "Installed (offline STT fallback ready)")
    except Exception:
        _report(
            "WARN",
            "Optional faster-whisper",
            "Not installed (online Groq Whisper STT only)",
            "Optional: pip install faster-whisper for offline CPU int8 fallback.",
        )


def _check_dpi_and_screen() -> None:
    dpi_mode = "unsupported"
    if os.name == "nt":
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            dpi_mode = "Per-Monitor V2"
        except Exception:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
                dpi_mode = "Per-Monitor"
            except Exception as exc:
                dpi_mode = f"unavailable ({type(exc).__name__})"
    if dpi_mode.startswith("Per-Monitor"):
        _report("PASS", "DPI awareness", dpi_mode)
    else:
        _report("WARN", "DPI awareness", dpi_mode, "Run on Windows 10/11 desktop session.")

    try:
        import mss

        with mss.mss() as sct:
            primary = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            _report(
                "PASS",
                "Screen resolution",
                f"{primary['width']}x{primary['height']} (monitors: {max(1, len(sct.monitors) - 1)})",
            )
    except Exception as exc:
        _report(
            "WARN",
            "Screen resolution",
            str(exc),
            "Ensure mss is installed and a desktop display is available.",
        )


def _check_microphone() -> None:
    try:
        import numpy as np
        import sounddevice as sd

        device = sd.query_devices(kind="input")
        name = str(device.get("name") or "unknown")
        rate = int(device.get("default_samplerate") or 16000)
        _report("PASS", "Default microphone", f"{name} ({rate} Hz)")
        try:
            samples = sd.rec(int(0.5 * 16000), samplerate=16000, channels=1, dtype="int16")
            sd.wait()
            arr = np.asarray(samples, dtype=np.float32) / 32768.0
            rms = float(np.sqrt(np.mean(np.square(arr)))) if arr.size else 0.0
            if rms > 0.25:
                _report(
                    "WARN",
                    "Ambient noise (0.5s)",
                    f"Very loud RMS={rms:.4f}",
                    "Check mic gain or run Calibrate Mic in the pill drawer.",
                )
            else:
                _report("PASS", "Ambient noise (0.5s)", f"RMS={rms:.4f}")
        except Exception as exc:
            _report(
                "WARN",
                "Ambient noise (0.5s)",
                f"Capture skipped ({exc})",
                "Verify microphone permissions in Windows Settings > Privacy > Microphone.",
            )
    except Exception as exc:
        _report(
            "WARN",
            "Default microphone",
            str(exc),
            "Connect a microphone or set a default input device in Windows Sound settings.",
        )


def _check_config_and_leaks() -> None:
    for fname, tmpl in (
        ("config.yaml", "config.example.yaml"),
        ("macros.yaml", "macros.example.yaml"),
        (".env", ".env.example"),
    ):
        path = BASE_DIR / fname
        if path.is_file():
            _report("PASS", f"Config file {fname}", "Present")
        else:
            _report(
                "FAIL",
                f"Config file {fname}",
                "Missing",
                f"Copy {tmpl} to {fname} (or run .\\setup.ps1).",
            )

    env_example = BASE_DIR / ".env.example"
    if env_example.is_file():
        text = env_example.read_text(encoding="utf-8", errors="ignore")
        leaks = [label for label, rx in _SECRET_PREFIXES if rx.search(text)]
        if leaks:
            _report(
                "FAIL",
                "Secret leak guard (.env.example)",
                f"Detected key-like pattern(s): {', '.join(leaks)}",
                "Remove real API keys from .env.example immediately and rotate them.",
            )
        else:
            _report("PASS", "Secret leak guard (.env.example)", "No key prefixes found")
    else:
        _report("WARN", "Secret leak guard (.env.example)", ".env.example missing")


def _check_plugins_and_bridge() -> None:
    try:
        import mivi.core.config as config
    except Exception as exc:
        _report("FAIL", "Load config.py", str(exc), "Fix config.yaml syntax and re-run doctor.py.")
        return

    if config.is_plugin_enabled("gmail_calendar"):
        if config.GOOGLE_CREDENTIALS_PATH.is_file():
            _report("PASS", "Gmail/Calendar credentials", str(config.GOOGLE_CREDENTIALS_PATH.name))
        else:
            _report(
                "WARN",
                "Gmail/Calendar credentials",
                "credentials.json missing (gmail_calendar plugin is enabled)",
                "Place OAuth credentials.json in project root or set gmail_calendar: false in config.yaml.",
            )
    else:
        _report("PASS", "Optional gmail_calendar plugin", "Disabled (credentials not required)")

    port = int(config.BROWSER_BRIDGE_PORT)
    if not config.is_plugin_enabled("browser"):
        _report("PASS", "Chrome extension bridge", "Browser plugin disabled")
        return

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.4)
    try:
        in_use = sock.connect_ex(("127.0.0.1", port)) == 0
    finally:
        sock.close()
    if in_use:
        _report("PASS", "Chrome bridge port", f"127.0.0.1:{port} is already listening (Mivi running?)")
    else:
        _report("PASS", "Chrome bridge port", f"127.0.0.1:{port} is free and ready")


def _check_network_services() -> None:
    import requests
    import mivi.core.config as config

    key_map = {
        "groq": ("GROQ_API_KEY", config.GROQ_API_KEY),
        "openrouter": ("OPENROUTER_API_KEY", config.OPENROUTER_API_KEY),
        "nvidia": ("NVIDIA_API_KEY", config.NVIDIA_API_KEY),
        "gemini": ("GEMINI_API_KEY", config.GEMINI_API_KEY),
    }
    for entry in config.LLM_PROVIDERS_CONFIG:
        provider = str(entry.get("provider") or "").strip().lower()
        if provider not in key_map:
            continue
        key_name, api_key = key_map[provider]
        if not config.is_configured_key(api_key):
            _report(
                "WARN",
                f"LLM provider {provider}",
                f"{key_name} not configured",
                f"Add {key_name} in .env if you want {provider} enabled.",
            )
            continue
        try:
            if provider == "gemini":
                from google import genai

                client = genai.Client(api_key=api_key)
                next(iter(client.models.list()), None)
                _report("PASS", "LLM provider gemini", "Connected")
            else:
                base_url = str(entry.get("base_url") or "").rstrip("/")
                resp = requests.get(
                    f"{base_url}/models",
                    headers={"Authorization": f"Bearer {api_key}"},
                    timeout=8,
                )
                if resp.status_code == 200:
                    _report("PASS", f"LLM provider {provider}", "Connected")
                else:
                    _report(
                        "FAIL",
                        f"LLM provider {provider}",
                        f"HTTP {resp.status_code}",
                        f"Verify {key_name} in .env or adjust model/provider in config.yaml.",
                    )
        except Exception as exc:
            _report(
                "FAIL",
                f"LLM provider {provider}",
                str(exc).splitlines()[0][:100],
                f"Check internet access and {key_name} in .env.",
            )

    try:
        import edge_tts

        async def _probe_tts() -> int:
            comm = edge_tts.Communicate("ok", voice=config.EDGE_TTS_VOICE)
            size = 0
            async for chunk in comm.stream():
                if chunk.get("type") == "audio":
                    size += len(chunk.get("data") or b"")
                    if size > 0:
                        break
            return size

        total = asyncio.run(_probe_tts())
        if total > 0:
            _report("PASS", "edge-tts synthesis", f"OK ({config.EDGE_TTS_VOICE})")
        else:
            _report("FAIL", "edge-tts synthesis", "Empty audio stream", "Check network or edge_tts_voice in config.yaml.")
    except Exception as exc:
        _report("FAIL", "edge-tts synthesis", str(exc).splitlines()[0][:100], "Check internet access and edge-tts version.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Mivi setup and health diagnostics.")
    parser.add_argument("--no-network", action="store_true", help="Skip live API and TTS checks.")
    parser.add_argument(
        "--show-bridge-secret",
        action="store_true",
        help="Decrypt and print the Chrome bridge pairing secret to stdout only.",
    )
    args = parser.parse_args(argv)

    if args.show_bridge_secret:
        try:
            import mivi.tools.chrome_bridge as chrome_bridge

            print(chrome_bridge.load_or_create_bridge_secret())
            return 0
        except Exception as exc:
            print(f"Failed to retrieve bridge secret: {type(exc).__name__}", file=sys.stderr)
            return 1

    print("Mivi Diagnostics")
    print("=" * 40)
    _check_python_and_venv()
    _check_dependencies()
    _check_dpi_and_screen()
    _check_microphone()
    _check_config_and_leaks()
    _check_plugins_and_bridge()
    if args.no_network:
        _report("PASS", "Network checks", "Skipped (--no-network)")
    else:
        _check_network_services()

    print("=" * 40)
    print(f"Summary: {_PASS} passed, {_WARN} warnings, {_FAIL} failed")
    return 1 if _FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
