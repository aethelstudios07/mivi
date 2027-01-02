r"""Standalone setup diagnostics for Mivi.

Usage:
  .\.venv\Scripts\python.exe doctor.py
  .\.venv\Scripts\python.exe doctor.py --no-network
  .\.venv\Scripts\python.exe doctor.py --sync-config
  .\.venv\Scripts\python.exe doctor.py --show-bridge-secret
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import ctypes
import importlib
import os
import re
import shutil
import socket
import sys
from datetime import datetime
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


_CRITICAL_WHISPER_HINTS = (
    "open chrome",
    "close tab",
    "switch tab",
    "switch window",
    "show numbers",
    "start dictation",
    "auto scroll",
    "stop scrolling",
)


def find_missing_config_keys(
    local_cfg: dict,
    example_cfg: dict,
    prefix: str = "",
) -> list[str]:
    """Return dotted key paths present in example_cfg that are absent in local_cfg."""
    missing: list[str] = []
    if not isinstance(example_cfg, dict):
        return missing
    local_map = local_cfg if isinstance(local_cfg, dict) else {}
    for key, ex_val in example_cfg.items():
        dotted = f"{prefix}.{key}" if prefix else str(key)
        if key not in local_map:
            missing.append(dotted)
        elif isinstance(ex_val, dict):
            loc_val = local_map.get(key)
            if isinstance(loc_val, dict):
                missing.extend(find_missing_config_keys(loc_val, ex_val, dotted))
            else:
                missing.append(dotted)
    return missing


def _merge_missing_keys(
    local_cfg: dict,
    example_cfg: dict,
    prefix: str = "",
) -> tuple[dict, list[str]]:
    merged = copy.deepcopy(local_cfg) if isinstance(local_cfg, dict) else {}
    added: list[str] = []
    if not isinstance(example_cfg, dict):
        return merged, added
    for key, ex_val in example_cfg.items():
        dotted = f"{prefix}.{key}" if prefix else str(key)
        if key not in merged:
            merged[key] = copy.deepcopy(ex_val)
            added.append(dotted)
        elif isinstance(ex_val, dict) and isinstance(merged[key], dict):
            sub_merged, sub_added = _merge_missing_keys(merged[key], ex_val, dotted)
            merged[key] = sub_merged
            added.extend(sub_added)
    return merged, added


def _default_backup_dir() -> Path:
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    root = (Path(local_app) / "Mivi") if local_app else (Path.home() / ".mivi")
    return root / "backups"


def sync_config_file(
    config_path: Path | None = None,
    example_path: Path | None = None,
    backup_dir: Path | None = None,
) -> tuple[list[str], Path | None]:
    """Non-destructively merge missing keys from config.example.yaml into config.yaml."""
    import yaml

    cfg_path = Path(config_path) if config_path is not None else (BASE_DIR / "config.yaml")
    ex_path = Path(example_path) if example_path is not None else (BASE_DIR / "config.example.yaml")
    if not ex_path.is_file():
        raise FileNotFoundError(f"Template config not found: {ex_path}")
    example_cfg = yaml.safe_load(ex_path.read_text(encoding="utf-8")) or {}
    local_cfg = (yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}) if cfg_path.is_file() else {}
    if not isinstance(local_cfg, dict):
        local_cfg = {}

    merged, added = _merge_missing_keys(local_cfg, example_cfg)
    if not added:
        return [], None

    backup_path: Path | None = None
    if cfg_path.is_file():
        bdir = Path(backup_dir) if backup_dir is not None else _default_backup_dir()
        bdir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = bdir / f"{cfg_path.stem}_{stamp}.yaml.bak"
        shutil.copy2(cfg_path, backup_path)

    cfg_path.write_text(
        yaml.safe_dump(merged, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return added, backup_path


def _check_config_drift() -> None:
    """Audit local config.yaml against config.example.yaml for drift and hygiene issues."""
    import yaml
    import mivi.core.config as config

    cfg_path = BASE_DIR / "config.yaml"
    ex_path = BASE_DIR / "config.example.yaml"
    if not cfg_path.is_file() or not ex_path.is_file():
        _report("WARN", "[CONFIG] Drift check skipped", "config.yaml or config.example.yaml missing")
        return

    try:
        local_cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        example_cfg = yaml.safe_load(ex_path.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        _report("FAIL", "[CONFIG] YAML parse error", str(exc), "Fix syntax in config.yaml.")
        return

    missing = find_missing_config_keys(local_cfg, example_cfg)
    if missing:
        _report(
            "WARN",
            "[CONFIG] Missing keys in config.yaml",
            ", ".join(missing),
            r"Run .\.venv\Scripts\python.exe doctor.py --sync-config",
        )
    else:
        _report("PASS", "[CONFIG] Schema sync", "No missing keys vs config.example.yaml")

    audio_cfg = local_cfg.get("audio") if isinstance(local_cfg.get("audio"), dict) else {}
    tts_provider = str(audio_cfg.get("tts_provider") or "").strip().lower()
    use_el = bool(audio_cfg.get("use_elevenlabs", False))
    el_key_ok = bool(config.is_configured_key(getattr(config, "ELEVENLABS_API_KEY", "")))
    if (tts_provider == "elevenlabs" or use_el) and (not el_key_ok or tts_provider == "elevenlabs"):
        _report(
            "WARN",
            "[CONFIG] ElevenLabs TTS enabled",
            f"tts_provider={tts_provider or 'unset'}, use_elevenlabs={use_el}",
            "Switch audio.tts_provider to 'edge_tts' and use_elevenlabs: false to avoid the ~2s first-turn HTTP 402 delay.",
        )

    prompt_low = str(audio_cfg.get("whisper_prompt") or "").lower()
    missing_hints = [h for h in _CRITICAL_WHISPER_HINTS if h not in prompt_low]
    if missing_hints:
        _report(
            "WARN",
            "[CONFIG] audio.whisper_prompt missing command hints",
            ", ".join(missing_hints),
            "Update audio.whisper_prompt from config.example.yaml for better Whisper accuracy.",
        )
    else:
        _report("PASS", "[CONFIG] audio.whisper_prompt", "Contains all default command hints")

    legacy_secret = Path(config.NOTES_DIR) / "bridge_secret.json"
    if legacy_secret.is_file():
        _report(
            "WARN",
            "[CONFIG] Plaintext legacy bridge secret found",
            str(legacy_secret),
            r"Start Mivi or run .\.venv\Scripts\python.exe doctor.py --show-bridge-secret to migrate to DPAPI.",
        )
    else:
        _report("PASS", "[CONFIG] Bridge secret hygiene", "No plaintext notes/bridge_secret.json found")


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


def _build_silent_wav_bytes(seconds: float = 1.0, sample_rate: int = 16000) -> bytes:
    """Generate a tiny 1-second 16 kHz mono PCM16 WAV buffer for STT diagnostics."""
    import io
    import wave

    buf = io.BytesIO()
    frames = max(1, int(sample_rate * seconds))
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * frames)
    return buf.getvalue()


def _check_stt_chain() -> int:
    """Probe every configured STT stage in models.stt.order with a 1-second silent WAV."""
    import mivi.audio.audio_io as audio_io
    import mivi.core.config as config

    wav_bytes = _build_silent_wav_bytes(seconds=1.0, sample_rate=16000)
    print("Mivi STT Chain Diagnostics")
    print("=" * 40)
    failures = 0
    for provider in list(getattr(config, "STT_ORDER", None) or []):
        name = str(provider or "").strip().lower()
        try:
            if name == "groq_turbo":
                text = audio_io._transcribe_groq_provider(
                    wav_bytes, "groq_turbo", config.STT_GROQ_TURBO_MODEL
                )
                detail = f"OK ({config.STT_GROQ_TURBO_MODEL}, text={text!r})"
            elif name == "groq_large":
                text = audio_io._transcribe_groq_provider(
                    wav_bytes, "groq_large", config.STT_GROQ_LARGE_MODEL
                )
                detail = f"OK ({config.STT_GROQ_LARGE_MODEL}, text={text!r})"
            elif name == "gemini_transcribe":
                text = audio_io._transcribe_gemini_provider(wav_bytes)
                detail = f"OK ({config.STT_GEMINI_MODEL}, text={text!r})"
            elif name == "local_whisper":
                text = audio_io._transcribe_offline_faster_whisper(
                    wav_bytes, config.STT_LOCAL_MODEL
                )
                detail = f"OK ({config.STT_LOCAL_MODEL}, text={text!r})"
            else:
                _report("WARN", f"STT {name}", "Unknown provider key")
                continue
            _report("PASS", f"STT {name}", detail)
        except Exception as exc:
            failures += 1
            msg = str(exc).strip().splitlines()[0][:180] if str(exc).strip() else type(exc).__name__
            _report("FAIL", f"STT {name}", msg)
    print("=" * 40)
    return 1 if failures else 0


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
    parser.add_argument(
        "--sync-config",
        action="store_true",
        help="Non-destructively merge missing keys from config.example.yaml into config.yaml.",
    )
    parser.add_argument(
        "--check-stt",
        action="store_true",
        help="Probe every configured STT provider in models.stt.order with a 1s WAV buffer.",
    )
    args = parser.parse_args(argv)

    if args.check_stt:
        return _check_stt_chain()

    if args.sync_config:
        try:
            added, backup = sync_config_file()
            if not added:
                print("[CONFIG] config.yaml is already up to date with config.example.yaml.")
            else:
                print(f"[CONFIG] Added {len(added)} missing key(s): {', '.join(added)}")
                if backup is not None:
                    print(f"[CONFIG] Backup saved to: {backup}")
            return 0
        except Exception as exc:
            print(f"[CONFIG] Failed to sync config.yaml: {exc}", file=sys.stderr)
            return 1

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
    _check_config_drift()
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
