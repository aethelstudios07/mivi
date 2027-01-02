"""Central configuration for Mivi desktop voice assistant.

Non-secret settings, model IDs, paths, and plugin toggles live in ``config.yaml``
(auto-copied from ``config.example.yaml`` on first run and gitignored).
API keys and tokens remain in ``.env``.
"""

from __future__ import annotations

import copy
import os
import shutil
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from mivi.core.paths import PROJECT_ROOT

BASE_DIR = PROJECT_ROOT
load_dotenv(BASE_DIR / ".env")

CONFIG_FILE = BASE_DIR / "config.yaml"
CONFIG_EXAMPLE_FILE = BASE_DIR / "config.example.yaml"

_DEFAULT_STT_PROMPT = (
    "Open YouTube, open Chrome, focus Gemini, switch to Gemini, switch to Antigravity, "
    "open WhatsApp, close tab, close Extensions tab, show numbers, hide numbers, press 2, "
    "keep scrolling, pause scroll, stop scrolling, sleep."
)
_DEFAULT_WHISPER_PROMPT = (
    "Open Chrome, close tab, switch tab, what tabs are open, which tabs are open, "
    "switch window, switch to Chrome, scroll to the bottom, paste screenshot, "
    "VS Code, YouTube, Spotify, Notepad, Explorer, Downloads, Desktop, minimize, "
    "maximize, snap left, snap right, arrange windows, take screenshot, organize folder, "
    "save note, lock screen, sleep, standby, exit, "
    "show numbers, hide numbers, click 1, start dictation, stop dictation, "
    "auto scroll, stop scrolling, scroll faster, scroll slower, pause scrolling, resume scrolling."
)

DEFAULT_CONFIG: dict[str, Any] = {
    "hotkeys": {
        "ptt_toggle": "f8",
        "kill": "ctrl+shift+m",
        "cancel_sleep_hotkey": "shift+f8",
        "second_press_behavior": "submit_and_sleep",
        "f8_debounce_ms": 250,
        "active_session_seconds": 60,
    },
    "audio": {
        "language": "en",
        "vad_speech_threshold": 0.55,
        "min_voice_rms": 0.0012,
        "ambient_multiplier": 1.4,
        "post_tts_settle_ms": 300,
        "silence_timeout": 0.75,
        "silence_timeout_long": 1.1,
        "no_speech_timeout_seconds": 6.0,
        "max_listen_seconds": 12.0,
        "stt_min_rms": 0.0012,
        "recording_tail_seconds": 0.2,
        "pre_roll_seconds": 0.3,
        "wakeword_enabled": True,
        "wakeword_model": "models/hey_mivi.onnx",
        "wakeword_phrase": "hey mivi",
        "tts_provider": "edge_tts",
        "edge_tts_timeout_ms": 1500,
        "routine_confirmations_silent": True,
        "tts_cache_enabled": True,
        "tts_cache_dir": "data/tts_cache",
        "tts_cache_max_files": 250,
        "piper_model": "models/piper/en_US-amy-medium.onnx",
        "use_elevenlabs": False,
        "edge_tts_voice": "en-IN-NeerjaNeural",
        "elevenlabs_model_id": "eleven_flash_v2_5",
        "elevenlabs_default_voice_id": "JBFqnCBsd6RMkjVDRZzb",
        "barge_in_enabled": True,
        "barge_in_rms_threshold": 0.045,
        "silent_text_replies": True,
        "show_rec_badge": False,
        "stt_prompt": _DEFAULT_STT_PROMPT,
        "whisper_prompt": _DEFAULT_WHISPER_PROMPT,
    },
    "models": {
        "llm_timeout_seconds": 12,
        "llm": [
            {
                "provider": "groq",
                "base_url": "https://api.groq.com/openai/v1",
                "model": "openai/gpt-oss-20b",
                "backup_model": "openai/gpt-oss-120b",
                "use_json_mode": True,
                "reasoning_effort": "low",
            },
            {
                "provider": "openrouter",
                "base_url": "https://openrouter.ai/api/v1",
                "model": "openrouter/free",
                "backup_model": "",
                "use_json_mode": False,
            },
            {
                "provider": "nvidia",
                "base_url": "https://integrate.api.nvidia.com/v1",
                "model": "meta/llama-3.3-70b-instruct",
                "backup_model": "",
                "use_json_mode": False,
            },
            {
                "provider": "gemini",
                "model": "gemini-3.5-flash-lite",
                "backup_model": "gemini-3.8-flash",
            },
        ],
        "vision_timeout_seconds": 25,
        "vision_max_width": 1280,
        "vision_jpeg_quality": 80,
        "vision": [
            {
                "provider": "groq",
                "base_url": "https://api.groq.com/openai/v1",
                "model": "qwen/qwen3.8-27b",
                "backup_model": "",
            },
            {
                "provider": "openrouter",
                "base_url": "https://openrouter.ai/api/v1",
                "model": "nvidia/nemotron-3.5-super-vl:free",
                "backup_model": "openrouter/free",
            },
            {
                "provider": "gemini",
                "model": "gemini-3.5-flash-lite",
                "backup_model": "gemini-3.8-flash",
            },
        ],
        "stt": {
            "url": "https://api.groq.com/openai/v1/audio/transcriptions",
            "model": "whisper-large-v3-turbo",
            "order": ["groq_turbo", "groq_large", "gemini_transcribe", "local_whisper"],
            "groq_turbo": "whisper-large-v3-turbo",
            "groq_large": "whisper-large-v3",
            "gemini_model": "gemini-transcribe-1",
            "gemini_backup_model": "gemini-3.8-flash",
            "language_codes": [],
            "custom_vocabulary": [
                "show numbers",
                "hide numbers",
                "start dictation",
                "stop dictation",
                "switch profile",
                "miniplayer",
                "theater mode",
                "auto scroll",
            ],
            "local_model": "tiny.en",
            "cooldown_seconds_on_429": 900,
        },
        "gemini_live": {
            "model": "gemini-4-live",
        },
    },
    "paths": {
        "allowed_dirs": ["~/Desktop", "~/Downloads", "~/Documents"],
        "notes_dir": "notes",
        "projects": {},
        "app_overrides": {},
    },
    "browser": {
        "bridge_port": 17373,
        "allowed_extension_ids": [],
        "use_separate_cdp_profile": False,
    },
    "capture": {
        "recordings_dir": "notes/recordings",
        "default_fps": 30,
        "prefer_hardware_encoder": True,
        "auto_dnd_on_record": False,
    },
    "safety": {
        "confirm_terminal_enter": True,
    },
    "debug": {
        "save_last_audio": False,
    },
    "features": {
        "voice_stop": False,
        "show_numbers": False,
        "dictation": False,
        "follow_up_listening": False,
        "follow_up_seconds": 5,
        "auto_scroll": False,
        "auto_scroll_default_speed": 2,
        "auto_scroll_silent_adjustments": True,
    },
    "plugins": {
        "core_os": True,
        "browser": True,
        "files": True,
        "vision": True,
        "dev": False,
        "personal": False,
        "gmail_calendar": False,
        "slack_telegram": False,
        "whatsapp_experimental": False,
    },
}

_BASE_APP_MAP: dict[str, str] = {
    "chrome": "chrome.exe",
    "vscode": "code",
    "antigravity": "antigravity",
    "notepad": "notepad.exe",
    "explorer": "explorer.exe",
    "terminal": "wt.exe",
    "calculator": "calc.exe",
    "spotify": "spotify:",
    "gemini": "Gemini",
    "chatgpt": "ChatGPT",
    "codex": "Codex",
    "youtube": "YouTube",
}

APP_FALLBACK_URLS: dict[str, str] = {
    "gemini": "https://gemini.google.com/",
    "chatgpt": "https://chatgpt.com/",
    "codex": "https://chatgpt.com/codex",
    "spotify": "https://open.spotify.com/",
    "youtube": "https://www.youtube.com/",
}

SITE_URLS: dict[str, str] = {
    "youtube": "https://www.youtube.com/",
    "gmail": "https://mail.google.com/",
    "github": "https://github.com/",
    "gemini": "https://gemini.google.com/",
    "chatgpt": "https://chatgpt.com/",
    "whatsapp": "https://web.whatsapp.com/",
    "google": "https://www.google.com/",
    "reddit": "https://www.reddit.com/",
    "x": "https://x.com/",
    "twitter": "https://x.com/",
    "linkedin": "https://www.linkedin.com/",
    "cloudflare": "https://dash.cloudflare.com/",
    "supabase": "https://supabase.com/dashboard",
}

# Workspace layouts now live in macros.yaml; kept empty by default for backwards compatibility.
WORKSPACES: dict[str, tuple[tuple[str, str | None], ...]] = {}

PERSONAL_LISTS = frozenset({"reading", "watchlist", "packing", "todo"})
BATTERY_CHECK_SECONDS = 120
BATTERY_ALERT_PERCENT = 20
SAMPLE_RATE = 16000
CHANNELS = 1
MIN_RECORD_SECONDS = 0.25
WAKEWORD_THRESHOLD = 0.5
WAKEWORD_RMS_THRESHOLD = 0.012
WAKEWORD_SILENCE_SECONDS = 1.5
WAKEWORD_START_TIMEOUT = 5.0
WAKEWORD_MAX_SECONDS = 15.0
WAKEWORD_FRAME_SAMPLES = 1280  # 80 ms at 16 kHz
VAD_MODEL_PATH = BASE_DIR / "models" / "silero_vad.onnx"
VAD_CHUNK_SAMPLES = 512  # 32 ms at 16 kHz mono
AMBIENT_CALIBRATE_STARTUP_SECONDS = 0.5
AMBIENT_CALIBRATE_BUTTON_SECONDS = 1.0
BARGE_IN_CONSECUTIVE_FRAMES = 3
BARGE_IN_GRACE_SECONDS = 0.40
STREAM_RECOVERY_COOLDOWN_SECONDS = 4.0

# Environment secrets (loaded once from .env)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
NVIDIA_API_KEY = os.getenv("NVIDIA_API_KEY", "").strip()
ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY", "").strip()
ELEVENLABS_VOICE_ID = os.getenv("ELEVENLABS_VOICE_ID", "").strip()

GOOGLE_CREDENTIALS_PATH = Path(
    os.getenv("GOOGLE_CREDENTIALS_PATH", "").strip() or str(BASE_DIR / "credentials.json")
)
GOOGLE_TOKEN_PATH = Path(
    os.getenv("GOOGLE_TOKEN_PATH", "").strip() or str(BASE_DIR / "token.json")
)
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_DEFAULT_CHAT_ID = os.getenv("TELEGRAM_DEFAULT_CHAT_ID", "").strip()
SLACK_BOT_TOKEN = os.getenv("SLACK_BOT_TOKEN", "").strip()
SLACK_DEFAULT_CHANNEL = os.getenv("SLACK_DEFAULT_CHANNEL", "").strip()
EXPENSE_CURRENCY = os.getenv("EXPENSE_CURRENCY", "").strip()
BANSURI_DRONE_PATH = BASE_DIR / "assets" / "tanpura.mp3"
BANSURI_OPEN_YOUTUBE = os.getenv("BANSURI_OPEN_YOUTUBE", "false").lower() == "true"
BANSURI_YOUTUBE_URL = os.getenv("BANSURI_YOUTUBE_URL", "").strip()
NIGHT_MODE_SLEEP = os.getenv("NIGHT_MODE_SLEEP", "false").lower() == "true"
WA_CHROME_PATH = os.getenv("WA_CHROME_PATH", "").strip()
WA_DEBUG_PORT = int(os.getenv("WA_DEBUG_PORT", "9223"))

# Chrome Extension WebSocket Bridge & optional separate CDP profile
BROWSER_BRIDGE_PORT = 17373
BROWSER_ALLOWED_EXTENSION_IDS: list[str] = []
USE_SEPARATE_CDP_PROFILE = False

# Always-on local Chrome debugging profile (reuses port 9222 if already running).
CHROME_DEBUG_PORT = int(os.getenv("CHROME_DEBUG_PORT", "9222"))
CHROME_DEBUG_ENABLED = os.getenv("CHROME_DEBUG_ENABLED", "true").lower() == "true"
CHROME_DEBUG_PROFILE = Path(
    os.getenv("CHROME_DEBUG_PROFILE", "").strip()
    or str(Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "MiviChromeProfile")
)

# Mutable containers updated in place on reload_config()
ALLOWED_DIRS: list[Path] = []
PROJECTS_MAP: dict[str, dict[str, Any]] = {}
APP_MAP: dict[str, str] = {}
FEATURES: dict[str, bool] = {}
PLUGINS: dict[str, bool] = {}
LLM_PROVIDERS_CONFIG: list[dict[str, Any]] = []
VISION_PROVIDERS_CONFIG: list[dict[str, Any]] = []
RAW_CONFIG: dict[str, Any] = {}

# Scalar defaults populated by reload_config()
PTT_HOTKEY = "f8"
KILL_HOTKEY = "ctrl+shift+m"
CANCEL_SLEEP_HOTKEY = "shift+f8"
SECOND_PRESS_BEHAVIOR = "submit_and_sleep"
F8_DEBOUNCE_MS = 250
ACTIVE_SESSION_SECONDS = 60
NOTES_DIR = BASE_DIR / "notes"
JOURNAL_DIR = NOTES_DIR / "journal"
LISTS_DIR = NOTES_DIR / "lists"
WA_PROFILE_DIR = NOTES_DIR / "wa_profile"
RECORDINGS_DIR = NOTES_DIR / "recordings"
CAPTURE_DEFAULT_FPS = 30
CAPTURE_PREFER_HW_ENCODER = True
CAPTURE_AUTO_DND_ON_RECORD = False
SAFETY_CONFIRM_TERMINAL_ENTER = True
DEBUG_SAVE_LAST_AUDIO = False
FEATURE_VOICE_STOP = False
FEATURE_SHOW_NUMBERS = False
FEATURE_DICTATION = False
FEATURE_FOLLOW_UP_LISTENING = False
FEATURE_FOLLOW_UP_SECONDS = 5.0
FEATURE_AUTO_SCROLL = False
FEATURE_AUTO_SCROLL_DEFAULT_SPEED = 2
FEATURE_AUTO_SCROLL_SILENT_ADJUSTMENTS = True
SNIPPETS_FILE = BASE_DIR / "snippets.json"
STT_LANGUAGE = "en"
RECORDING_TAIL_SECONDS = 0.2
PRE_ROLL_SECONDS = 0.3
WAKEWORD_ENABLED = True
WAKEWORD_MODEL = "models/hey_mivi.onnx"
WAKEWORD_PHRASE = "hey mivi"
VAD_SPEECH_THRESHOLD = 0.55
MIN_VOICE_RMS = 0.0012
MAX_AUTO_FLOOR = 0.0060  # retained for backwards compatibility; no longer rigidly clamps adaptive floor
AMBIENT_MULTIPLIER = 1.4
PROXIMITY_MULTIPLIER = 1.4
POST_TTS_SETTLE_MS = 300
VAD_SILENCE_STOP_SECONDS = 0.75
VAD_SILENCE_STOP_LONG_SECONDS = 1.1
NO_SPEECH_TIMEOUT_SECONDS = 6.0
MAX_LISTEN_SECONDS = 12.0
STT_MIN_RMS = 0.0012
BARGE_IN_ENABLED = True
BARGE_IN_RMS_THRESHOLD = 0.045
SILENT_TEXT_REPLIES = True
SHOW_REC_BADGE = False
GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_STT_MODEL = "whisper-large-v3-turbo"
STT_ORDER: list[str] = ["groq_turbo", "groq_large", "gemini_transcribe", "local_whisper"]
STT_GROQ_TURBO_MODEL = "whisper-large-v3-turbo"
STT_GROQ_LARGE_MODEL = "whisper-large-v3"
STT_GEMINI_MODEL = "gemini-transcribe-1"
STT_LANGUAGE_CODES: list[str] = []
STT_CUSTOM_VOCABULARY: list[str] = []
STT_GEMINI_BACKUP_MODEL = "gemini-3.8-flash"
STT_LOCAL_MODEL = "tiny.en"
STT_COOLDOWN_SECONDS_ON_429 = 900
WHISPER_PROMPT = _DEFAULT_WHISPER_PROMPT
STT_PROMPT = _DEFAULT_STT_PROMPT
GROQ_STT_PROMPT = STT_PROMPT
ELEVENLABS_MODEL_ID = "eleven_flash_v2_5"
ELEVENLABS_DEFAULT_VOICE_ID = "JBFqnCBsd6RMkjVDRZzb"
EDGE_TTS_VOICE = "en-IN-NeerjaNeural"
TTS_PROVIDER = "edge_tts"
EDGE_TTS_TIMEOUT_MS = 1500
ROUTINE_CONFIRMATIONS_SILENT = True
TTS_CACHE_ENABLED = True
TTS_CACHE_MAX_FILES = 250
TTS_CACHE_DIR = BASE_DIR / "data" / "tts_cache"
PIPER_MODEL = "models/piper/en_US-amy-medium.onnx"
USE_ELEVENLABS = False
GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_BACKUP_MODEL = "gemini-3.8-flash"
GEMINI_LIVE_MODEL = "gemini-4-live"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_LLM_MODEL = "openai/gpt-oss-20b"
GROQ_BACKUP_MODEL = "openai/gpt-oss-120b"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_MODEL = "openrouter/free"
NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
NVIDIA_MODEL = "meta/llama-3.3-70b-instruct"
LLM_TIMEOUT_SECONDS = 12
VISION_MAX_WIDTH = 1280
VISION_JPEG_QUALITY = 80
VISION_TIMEOUT_SECONDS = 25
GROQ_VISION_MODEL = "qwen/qwen3.8-27b"
OPENROUTER_VISION_MODEL = "nvidia/nemotron-3.5-super-vl:free"
OPENROUTER_VISION_BACKUP_MODEL = "openrouter/free"
GEMINI_VISION_MODEL = "gemini-3.5-flash-lite"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _ensure_config_file(config_path: Path = CONFIG_FILE, template_path: Path = CONFIG_EXAMPLE_FILE) -> Path:
    if not config_path.is_file() and template_path.is_file():
        shutil.copyfile(template_path, config_path)
    return config_path


def _resolve_path(raw: Any, fallback: Path | None = None) -> Path:
    text = str(raw or "").strip()
    if not text:
        return fallback if fallback is not None else BASE_DIR
    expanded = Path(os.path.expandvars(os.path.expanduser(text)))
    return expanded if expanded.is_absolute() else (BASE_DIR / expanded)


def _build_allowed_dirs(entries: list[Any]) -> list[Path]:
    resolved: list[Path] = []
    seen: set[str] = set()
    for raw in entries:
        text = str(raw or "").strip()
        if not text:
            continue
        path = _resolve_path(text)
        try:
            key = str(path.resolve()).lower()
        except OSError:
            key = str(path).lower()
        if key not in seen:
            seen.add(key)
            resolved.append(path)
    return resolved


def _find_provider_entry(entries: list[dict[str, Any]], provider: str) -> dict[str, Any]:
    key = provider.lower()
    for item in entries:
        if str(item.get("provider") or "").strip().lower() == key:
            return item
    return {}


def _env_override(key: str, default: str) -> str:
    val = os.getenv(key, "").strip()
    return val if val else default


def _env_bool(key: str, default: bool) -> bool:
    val = os.getenv(key, "").strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off"}:
        return False
    return bool(default)


def load_yaml_config(config_path: Path | None = None, template_path: Path | None = None) -> dict[str, Any]:
    """Load config.yaml merged safely over DEFAULT_CONFIG (auto-copying template if missing)."""
    target = config_path if config_path is not None else CONFIG_FILE
    tmpl = template_path if template_path is not None else CONFIG_EXAMPLE_FILE
    _ensure_config_file(target, tmpl)
    loaded: dict[str, Any] = {}
    if target.is_file():
        parsed = yaml.safe_load(target.read_text(encoding="utf-8"))
        if isinstance(parsed, dict):
            loaded = parsed
    return _deep_merge(DEFAULT_CONFIG, loaded)


def reload_config(config_path: Path | None = None) -> dict[str, Any]:
    """Reload config.yaml and update module-level constants/containers in place."""
    global PTT_HOTKEY, KILL_HOTKEY, CANCEL_SLEEP_HOTKEY, SECOND_PRESS_BEHAVIOR, F8_DEBOUNCE_MS, ACTIVE_SESSION_SECONDS
    global NOTES_DIR, JOURNAL_DIR, LISTS_DIR, WA_PROFILE_DIR
    global STT_LANGUAGE, RECORDING_TAIL_SECONDS, PRE_ROLL_SECONDS
    global WAKEWORD_ENABLED, WAKEWORD_MODEL, WAKEWORD_PHRASE
    global VAD_SPEECH_THRESHOLD, MIN_VOICE_RMS, MAX_AUTO_FLOOR, AMBIENT_MULTIPLIER, PROXIMITY_MULTIPLIER, POST_TTS_SETTLE_MS
    global VAD_SILENCE_STOP_SECONDS, VAD_SILENCE_STOP_LONG_SECONDS, NO_SPEECH_TIMEOUT_SECONDS, MAX_LISTEN_SECONDS, STT_MIN_RMS
    global BARGE_IN_ENABLED, BARGE_IN_RMS_THRESHOLD, SILENT_TEXT_REPLIES, SHOW_REC_BADGE
    global GROQ_STT_URL, GROQ_STT_MODEL, WHISPER_PROMPT, STT_PROMPT, GROQ_STT_PROMPT
    global STT_ORDER, STT_GROQ_TURBO_MODEL, STT_GROQ_LARGE_MODEL
    global STT_GEMINI_MODEL, STT_GEMINI_BACKUP_MODEL, STT_LOCAL_MODEL, STT_COOLDOWN_SECONDS_ON_429
    global STT_LANGUAGE_CODES, STT_CUSTOM_VOCABULARY
    global ELEVENLABS_MODEL_ID, ELEVENLABS_DEFAULT_VOICE_ID, EDGE_TTS_VOICE, USE_ELEVENLABS
    global TTS_PROVIDER, EDGE_TTS_TIMEOUT_MS, ROUTINE_CONFIRMATIONS_SILENT, TTS_CACHE_ENABLED, TTS_CACHE_MAX_FILES, TTS_CACHE_DIR, PIPER_MODEL
    global GEMINI_MODEL, GEMINI_BACKUP_MODEL, GEMINI_LIVE_MODEL
    global GROQ_BASE_URL, GROQ_LLM_MODEL, GROQ_BACKUP_MODEL
    global OPENROUTER_BASE_URL, OPENROUTER_MODEL
    global NVIDIA_BASE_URL, NVIDIA_MODEL, LLM_TIMEOUT_SECONDS
    global VISION_MAX_WIDTH, VISION_JPEG_QUALITY, VISION_TIMEOUT_SECONDS
    global GROQ_VISION_MODEL, OPENROUTER_VISION_MODEL, OPENROUTER_VISION_BACKUP_MODEL, GEMINI_VISION_MODEL
    global BROWSER_BRIDGE_PORT, BROWSER_ALLOWED_EXTENSION_IDS, USE_SEPARATE_CDP_PROFILE
    global RECORDINGS_DIR, CAPTURE_DEFAULT_FPS, CAPTURE_PREFER_HW_ENCODER, CAPTURE_AUTO_DND_ON_RECORD
    global SAFETY_CONFIRM_TERMINAL_ENTER, DEBUG_SAVE_LAST_AUDIO, FEATURE_VOICE_STOP, FEATURE_SHOW_NUMBERS, FEATURE_DICTATION
    global FEATURE_FOLLOW_UP_LISTENING, FEATURE_FOLLOW_UP_SECONDS
    global FEATURE_AUTO_SCROLL, FEATURE_AUTO_SCROLL_DEFAULT_SPEED, FEATURE_AUTO_SCROLL_SILENT_ADJUSTMENTS

    cfg = load_yaml_config(config_path=config_path)
    RAW_CONFIG.clear()
    RAW_CONFIG.update(cfg)

    hotkeys = cfg.get("hotkeys") or {}
    audio = cfg.get("audio") or {}
    models = cfg.get("models") or {}
    paths = cfg.get("paths") or {}
    browser = cfg.get("browser") or {}
    capture = cfg.get("capture") or {}
    safety_cfg = cfg.get("safety") or {}
    debug_cfg = cfg.get("debug") or {}
    features_cfg = cfg.get("features") or {}
    plugins = cfg.get("plugins") or {}

    BROWSER_BRIDGE_PORT = int(browser.get("bridge_port", 17373))
    raw_ext_ids = browser.get("allowed_extension_ids")
    BROWSER_ALLOWED_EXTENSION_IDS = [
        str(item).strip().lower()
        for item in (raw_ext_ids if isinstance(raw_ext_ids, list) else [])
        if str(item).strip()
    ]
    USE_SEPARATE_CDP_PROFILE = bool(browser.get("use_separate_cdp_profile", False))
    try:
        CAPTURE_DEFAULT_FPS = max(5, min(60, int(capture.get("default_fps", 30))))
    except (TypeError, ValueError):
        CAPTURE_DEFAULT_FPS = 30
    CAPTURE_PREFER_HW_ENCODER = bool(capture.get("prefer_hardware_encoder", True))
    CAPTURE_AUTO_DND_ON_RECORD = bool(capture.get("auto_dnd_on_record", False))
    SAFETY_CONFIRM_TERMINAL_ENTER = bool(safety_cfg.get("confirm_terminal_enter", True))
    DEBUG_SAVE_LAST_AUDIO = bool(debug_cfg.get("save_last_audio", False))

    new_features: dict[str, bool] = {}
    for key, default_val in DEFAULT_CONFIG["features"].items():
        if isinstance(default_val, bool):
            new_features[key] = bool(features_cfg.get(key, default_val))
    FEATURES.clear()
    FEATURES.update(new_features)
    FEATURE_VOICE_STOP = bool(FEATURES.get("voice_stop", False))
    FEATURE_SHOW_NUMBERS = bool(FEATURES.get("show_numbers", False))
    FEATURE_DICTATION = bool(FEATURES.get("dictation", False))
    FEATURE_FOLLOW_UP_LISTENING = bool(FEATURES.get("follow_up_listening", False))
    try:
        FEATURE_FOLLOW_UP_SECONDS = max(1.0, min(30.0, float(features_cfg.get("follow_up_seconds", 5))))
    except (TypeError, ValueError):
        FEATURE_FOLLOW_UP_SECONDS = 5.0
    FEATURE_AUTO_SCROLL = bool(FEATURES.get("auto_scroll", False))
    try:
        FEATURE_AUTO_SCROLL_DEFAULT_SPEED = max(
            1, min(5, int(features_cfg.get("auto_scroll_default_speed", 2)))
        )
    except (TypeError, ValueError):
        FEATURE_AUTO_SCROLL_DEFAULT_SPEED = 2
    FEATURE_AUTO_SCROLL_SILENT_ADJUSTMENTS = bool(
        features_cfg.get("auto_scroll_silent_adjustments", True)
    )

    PTT_HOTKEY = str(hotkeys.get("ptt_toggle") or "f8").strip().lower()
    KILL_HOTKEY = str(hotkeys.get("kill") or "ctrl+shift+m").strip().lower()
    CANCEL_SLEEP_HOTKEY = str(hotkeys.get("cancel_sleep_hotkey") or "shift+f8").strip().lower()
    raw_behavior = str(hotkeys.get("second_press_behavior") or "submit_and_sleep").strip().lower()
    SECOND_PRESS_BEHAVIOR = (
        raw_behavior
        if raw_behavior in {"submit_and_sleep", "submit_and_continue"}
        else "submit_and_sleep"
    )
    try:
        F8_DEBOUNCE_MS = max(0, int(hotkeys.get("f8_debounce_ms", 250)))
    except (TypeError, ValueError):
        F8_DEBOUNCE_MS = 250
    ACTIVE_SESSION_SECONDS = int(
        _env_override("ACTIVE_SESSION_SECONDS", str(hotkeys.get("active_session_seconds", 60)))
    )

    NOTES_DIR = _resolve_path(paths.get("notes_dir") or "notes", BASE_DIR / "notes")
    NOTES_DIR.mkdir(parents=True, exist_ok=True)
    JOURNAL_DIR = NOTES_DIR / "journal"
    LISTS_DIR = NOTES_DIR / "lists"
    WA_PROFILE_DIR = NOTES_DIR / "wa_profile"
    TTS_CACHE_DIR = _resolve_path(audio.get("tts_cache_dir") or "data/tts_cache", BASE_DIR / "data" / "tts_cache")
    RECORDINGS_DIR = _resolve_path(capture.get("recordings_dir") or "notes/recordings", NOTES_DIR / "recordings")

    raw_dirs = paths.get("allowed_dirs")
    ALLOWED_DIRS[:] = _build_allowed_dirs(
        raw_dirs if isinstance(raw_dirs, list) else DEFAULT_CONFIG["paths"]["allowed_dirs"]
    )

    new_projects: dict[str, dict[str, Any]] = {}
    raw_projects = paths.get("projects")
    if isinstance(raw_projects, dict):
        for name, spec in raw_projects.items():
            key = str(name or "").strip().lower()
            if not key or not isinstance(spec, dict):
                continue
            proj_path = _resolve_path(spec.get("path"))
            new_projects[key] = {
                "path": proj_path,
                "dev_url": spec.get("dev_url"),
            }
    PROJECTS_MAP.clear()
    PROJECTS_MAP.update(new_projects)

    new_apps = dict(_BASE_APP_MAP)
    raw_overrides = paths.get("app_overrides")
    if isinstance(raw_overrides, dict):
        for name, cmd in raw_overrides.items():
            key = str(name or "").strip().lower()
            val = str(cmd or "").strip()
            if key and val:
                new_apps[key] = val
    APP_MAP.clear()
    APP_MAP.update(new_apps)

    new_plugins: dict[str, bool] = {}
    for key, default_val in DEFAULT_CONFIG["plugins"].items():
        new_plugins[key] = bool(plugins.get(key, default_val))
    PLUGINS.clear()
    PLUGINS.update(new_plugins)

    STT_LANGUAGE = str(audio.get("language") or "en").strip() or "en"
    RECORDING_TAIL_SECONDS = float(audio.get("recording_tail_seconds", 0.2))
    PRE_ROLL_SECONDS = float(audio.get("pre_roll_seconds", 0.3))
    WAKEWORD_ENABLED = _env_bool("WAKEWORD_ENABLED", bool(audio.get("wakeword_enabled", True)))
    WAKEWORD_MODEL = _env_override("WAKEWORD_MODEL", str(audio.get("wakeword_model") or "models/hey_mivi.onnx"))
    WAKEWORD_PHRASE = _env_override("WAKEWORD_PHRASE", str(audio.get("wakeword_phrase") or "hey mivi"))
    VAD_SPEECH_THRESHOLD = float(
        _env_override("VAD_SPEECH_THRESHOLD", str(audio.get("vad_speech_threshold", 0.55)))
    )
    MIN_VOICE_RMS = float(audio.get("min_voice_rms", 0.0012))
    MAX_AUTO_FLOOR = float(audio.get("max_auto_floor", 0.0060))
    AMBIENT_MULTIPLIER = float(
        audio.get("ambient_multiplier", audio.get("proximity_multiplier", 1.4))
    )
    PROXIMITY_MULTIPLIER = AMBIENT_MULTIPLIER
    try:
        POST_TTS_SETTLE_MS = max(0, min(1500, int(audio.get("post_tts_settle_ms", 300))))
    except (TypeError, ValueError):
        POST_TTS_SETTLE_MS = 300
    VAD_SILENCE_STOP_SECONDS = float(audio.get("silence_timeout", 0.75))
    VAD_SILENCE_STOP_LONG_SECONDS = float(audio.get("silence_timeout_long", 1.1))
    NO_SPEECH_TIMEOUT_SECONDS = float(audio.get("no_speech_timeout_seconds", 6.0))
    MAX_LISTEN_SECONDS = float(audio.get("max_listen_seconds", 12.0))
    STT_MIN_RMS = float(audio.get("stt_min_rms", 0.0012))
    BARGE_IN_ENABLED = _env_bool("BARGE_IN_ENABLED", bool(audio.get("barge_in_enabled", True)))
    BARGE_IN_RMS_THRESHOLD = float(
        _env_override("BARGE_IN_RMS_THRESHOLD", str(audio.get("barge_in_rms_threshold", 0.045)))
    )
    SILENT_TEXT_REPLIES = bool(audio.get("silent_text_replies", True))
    SHOW_REC_BADGE = bool(audio.get("show_rec_badge", False))
    WHISPER_PROMPT = str(audio.get("whisper_prompt") or _DEFAULT_WHISPER_PROMPT).strip()
    STT_PROMPT = str(audio.get("stt_prompt") or audio.get("whisper_prompt") or _DEFAULT_STT_PROMPT).strip()
    GROQ_STT_PROMPT = STT_PROMPT
    ELEVENLABS_MODEL_ID = str(audio.get("elevenlabs_model_id") or "eleven_flash_v2_5").strip()
    ELEVENLABS_DEFAULT_VOICE_ID = str(
        audio.get("elevenlabs_default_voice_id") or "JBFqnCBsd6RMkjVDRZzb"
    ).strip()
    EDGE_TTS_VOICE = str(audio.get("edge_tts_voice") or "en-IN-NeerjaNeural").strip()
    raw_tts_provider = str(audio.get("tts_provider") or "").strip().lower()
    if raw_tts_provider in {"edge_tts", "piper_local", "elevenlabs"}:
        TTS_PROVIDER = raw_tts_provider
    elif _env_bool("USE_ELEVENLABS", bool(audio.get("use_elevenlabs", False))):
        TTS_PROVIDER = "elevenlabs"
    else:
        TTS_PROVIDER = "edge_tts"
    USE_ELEVENLABS = TTS_PROVIDER == "elevenlabs"
    try:
        EDGE_TTS_TIMEOUT_MS = max(250, min(15000, int(audio.get("edge_tts_timeout_ms", 1500))))
    except (TypeError, ValueError):
        EDGE_TTS_TIMEOUT_MS = 1500
    ROUTINE_CONFIRMATIONS_SILENT = bool(audio.get("routine_confirmations_silent", True))
    TTS_CACHE_ENABLED = bool(audio.get("tts_cache_enabled", True))
    try:
        TTS_CACHE_MAX_FILES = max(1, min(2000, int(audio.get("tts_cache_max_files", 250))))
    except (TypeError, ValueError):
        TTS_CACHE_MAX_FILES = 250
    PIPER_MODEL = str(audio.get("piper_model") or "models/piper/en_US-amy-medium.onnx").strip()

    stt = models.get("stt") or {}
    GROQ_STT_URL = str(stt.get("url") or "https://api.groq.com/openai/v1/audio/transcriptions").strip()
    GROQ_STT_MODEL = str(stt.get("model") or "whisper-large-v3-turbo").strip()
    raw_order = stt.get("order")
    if isinstance(raw_order, list) and raw_order:
        STT_ORDER[:] = [str(p).strip().lower() for p in raw_order if str(p).strip()]
    else:
        STT_ORDER[:] = ["groq_turbo", "groq_large", "gemini_transcribe", "local_whisper"]
    STT_GROQ_TURBO_MODEL = str(stt.get("groq_turbo") or GROQ_STT_MODEL or "whisper-large-v3-turbo").strip()
    STT_GROQ_LARGE_MODEL = str(stt.get("groq_large") or "whisper-large-v3").strip()
    STT_GEMINI_MODEL = str(stt.get("gemini_model") or "gemini-transcribe-1").strip()
    STT_GEMINI_BACKUP_MODEL = str(stt.get("gemini_backup_model") or "gemini-3.8-flash").strip()
    raw_langs = stt.get("language_codes")
    STT_LANGUAGE_CODES = [
        str(code).strip() for code in (raw_langs if isinstance(raw_langs, list) else []) if str(code).strip()
    ]
    raw_vocab = stt.get("custom_vocabulary")
    if isinstance(raw_vocab, list):
        STT_CUSTOM_VOCABULARY = [str(term).strip() for term in raw_vocab if str(term).strip()]
    else:
        STT_CUSTOM_VOCABULARY = list(DEFAULT_CONFIG["models"]["stt"]["custom_vocabulary"])
    STT_LOCAL_MODEL = str(stt.get("local_model") or "tiny.en").strip()
    try:
        STT_COOLDOWN_SECONDS_ON_429 = max(1, int(stt.get("cooldown_seconds_on_429", 900)))
    except (TypeError, ValueError):
        STT_COOLDOWN_SECONDS_ON_429 = 900

    live = models.get("gemini_live") or {}
    GEMINI_LIVE_MODEL = _env_override(
        "GEMINI_LIVE_MODEL", str(live.get("model") or "gemini-4-live").strip()
    )

    llm_entries = models.get("llm")
    if not isinstance(llm_entries, list) or not llm_entries:
        llm_entries = copy.deepcopy(DEFAULT_CONFIG["models"]["llm"])
    LLM_PROVIDERS_CONFIG[:] = [dict(e) for e in llm_entries if isinstance(e, dict)]
    LLM_TIMEOUT_SECONDS = int(models.get("llm_timeout_seconds", 12))

    groq_entry = _find_provider_entry(LLM_PROVIDERS_CONFIG, "groq")
    openrouter_entry = _find_provider_entry(LLM_PROVIDERS_CONFIG, "openrouter")
    nvidia_entry = _find_provider_entry(LLM_PROVIDERS_CONFIG, "nvidia")
    gemini_entry = _find_provider_entry(LLM_PROVIDERS_CONFIG, "gemini")

    GROQ_BASE_URL = str(groq_entry.get("base_url") or "https://api.groq.com/openai/v1").strip()
    GROQ_LLM_MODEL = str(groq_entry.get("model") or "").strip()
    GROQ_BACKUP_MODEL = str(groq_entry.get("backup_model") or "").strip()
    OPENROUTER_BASE_URL = str(openrouter_entry.get("base_url") or "https://openrouter.ai/api/v1").strip()
    OPENROUTER_MODEL = str(openrouter_entry.get("model") or "").strip()
    NVIDIA_BASE_URL = str(nvidia_entry.get("base_url") or "https://integrate.api.nvidia.com/v1").strip()
    NVIDIA_MODEL = str(nvidia_entry.get("model") or "").strip()
    GEMINI_MODEL = str(gemini_entry.get("model") or "").strip()
    GEMINI_BACKUP_MODEL = str(gemini_entry.get("backup_model") or "").strip()

    vision_entries = models.get("vision")
    if not isinstance(vision_entries, list) or not vision_entries:
        vision_entries = copy.deepcopy(DEFAULT_CONFIG["models"]["vision"])
    VISION_PROVIDERS_CONFIG[:] = [dict(e) for e in vision_entries if isinstance(e, dict)]
    VISION_TIMEOUT_SECONDS = int(models.get("vision_timeout_seconds", 25))
    VISION_MAX_WIDTH = int(models.get("vision_max_width", 1280))
    VISION_JPEG_QUALITY = int(models.get("vision_jpeg_quality", 80))

    groq_v = _find_provider_entry(VISION_PROVIDERS_CONFIG, "groq")
    or_v = _find_provider_entry(VISION_PROVIDERS_CONFIG, "openrouter")
    gem_v = _find_provider_entry(VISION_PROVIDERS_CONFIG, "gemini")

    GROQ_VISION_MODEL = _env_override("GROQ_VISION_MODEL", str(groq_v.get("model") or "").strip())
    OPENROUTER_VISION_MODEL = _env_override(
        "OPENROUTER_VISION_MODEL", str(or_v.get("model") or "").strip()
    )
    OPENROUTER_VISION_BACKUP_MODEL = str(or_v.get("backup_model") or "").strip()
    GEMINI_VISION_MODEL = _env_override(
        "GEMINI_VISION_MODEL", str(gem_v.get("model") or GEMINI_MODEL).strip()
    )
    return cfg


def is_feature_enabled(name: str) -> bool:
    """Return True if the named optional feature toggle is enabled in config.yaml."""
    return bool(FEATURES.get(str(name or "").strip().lower(), False))


def is_plugin_enabled(name: str) -> bool:
    """Return True if the named plugin toggle is enabled in config.yaml."""
    return bool(PLUGINS.get(str(name or "").strip().lower(), False))


def is_configured_key(value: str) -> bool:
    """Return True if an API key is set and not an example placeholder."""
    if not value:
        return False
    lowered = value.strip().lower()
    return not (
        lowered.startswith("your_")
        or lowered.endswith("_here")
        or lowered in {"changeme", "none", "null"}
    )


# Load config.yaml on import (auto-copying config.example.yaml if missing).
reload_config()
