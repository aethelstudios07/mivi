"""Central configuration for Mivi desktop voice assistant."""

from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

# Hotkeys & active conversation session
PTT_HOTKEY = "f8"
KILL_HOTKEY = "ctrl+shift+m"
ACTIVE_SESSION_SECONDS = int(os.getenv("ACTIVE_SESSION_SECONDS", "60"))

# Notes directory (auto-created inside project folder)
NOTES_DIR = BASE_DIR / "notes"
NOTES_DIR.mkdir(parents=True, exist_ok=True)

JOURNAL_DIR = NOTES_DIR / "journal"
LISTS_DIR = NOTES_DIR / "lists"
PERSONAL_LISTS = frozenset({"reading", "watchlist", "packing", "todo"})
EXPENSE_CURRENCY = os.getenv("EXPENSE_CURRENCY", "").strip()
BANSURI_DRONE_PATH = BASE_DIR / "assets" / "tanpura.mp3"
BANSURI_OPEN_YOUTUBE = os.getenv("BANSURI_OPEN_YOUTUBE", "false").lower() == "true"
BANSURI_YOUTUBE_URL = os.getenv("BANSURI_YOUTUBE_URL", "").strip()
NIGHT_MODE_SLEEP = os.getenv("NIGHT_MODE_SLEEP", "false").lower() == "true"
BATTERY_CHECK_SECONDS = 120
BATTERY_ALERT_PERCENT = 20
WA_PROFILE_DIR = NOTES_DIR / "wa_profile"
WA_CHROME_PATH = os.getenv("WA_CHROME_PATH", "").strip()
WA_DEBUG_PORT = int(os.getenv("WA_DEBUG_PORT", "9223"))


def _build_allowed_dirs() -> list[Path]:
    """Build deduplicated list of allowed directories for file tools."""
    home = Path.home()
    candidates = [
        home / "Desktop",
        home / "Downloads",
        home / "Documents",
        home / "OneDrive" / "Desktop",
        home / "OneDrive" / "Documents",
        Path(r"A:\Workspace"),
    ]
    resolved: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        # Include canonical user folders even if missing; include OneDrive only if present
        if "OneDrive" in path.parts and not path.exists():
            continue
        try:
            key = str(path.resolve()).lower()
        except OSError:
            key = str(path).lower()
        if key not in seen:
            seen.add(key)
            resolved.append(path)
    return resolved


ALLOWED_DIRS: list[Path] = _build_allowed_dirs()

# Only these named projects may be used by development tools. Edit paths locally.
PROJECTS_MAP = {
    "mivi": {"path": BASE_DIR, "dev_url": None},
    "chakho": {"path": BASE_DIR.parent / "chakho", "dev_url": "http://localhost:5173"},
    "aethel": {"path": BASE_DIR.parent / "aethel", "dev_url": "http://localhost:3000"},
}
SNIPPETS_FILE = BASE_DIR / "snippets.json"

# Friendly app name -> Windows launch command / executable / URI
APP_MAP: dict[str, str] = {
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
APP_FALLBACK_URLS = {
    "gemini": "https://gemini.google.com/",
    "chatgpt": "https://chatgpt.com/",
    "codex": "https://chatgpt.com/codex",
    "spotify": "https://open.spotify.com/",
    "youtube": "https://www.youtube.com/",
}
WORKSPACES = {
    "coding": (("antigravity", "left"), ("chrome", "right"), ("spotify", None)),
    "writing": (("notepad", None), ("chrome", None)),
}
# Always-on local Chrome debugging profile (reuses port 9222 if already running).
CHROME_DEBUG_PORT = int(os.getenv("CHROME_DEBUG_PORT", "9222"))
CHROME_DEBUG_ENABLED = os.getenv("CHROME_DEBUG_ENABLED", "true").lower() == "true"
CHROME_DEBUG_PROFILE = Path(
    os.getenv("CHROME_DEBUG_PROFILE", "").strip()
    or str(Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "MiviChromeProfile")
)

# Environment keys
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
NVIDIA_API_KEY = os.getenv("NVIDIA_API_KEY", "").strip()
ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY", "").strip()
ELEVENLABS_VOICE_ID = os.getenv("ELEVENLABS_VOICE_ID", "").strip()

# Optional integrations (Gmail, Google Calendar, Telegram, Slack)
GOOGLE_CREDENTIALS_PATH = Path(os.getenv("GOOGLE_CREDENTIALS_PATH", str(BASE_DIR / "credentials.json")))
GOOGLE_TOKEN_PATH = Path(os.getenv("GOOGLE_TOKEN_PATH", str(BASE_DIR / "token.json")))
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_DEFAULT_CHAT_ID = os.getenv("TELEGRAM_DEFAULT_CHAT_ID", "").strip()
SLACK_BOT_TOKEN = os.getenv("SLACK_BOT_TOKEN", "").strip()
SLACK_DEFAULT_CHANNEL = os.getenv("SLACK_DEFAULT_CHANNEL", "").strip()

# Audio & Speech settings
SAMPLE_RATE = 16000
CHANNELS = 1
MIN_RECORD_SECONDS = 0.25
RECORDING_TAIL_SECONDS = 0.2
PRE_ROLL_SECONDS = 0.3
WAKEWORD_ENABLED = os.getenv("WAKEWORD_ENABLED", "true").strip().lower() == "true"
WAKEWORD_MODEL = os.getenv("WAKEWORD_MODEL", "models/hey_mivi.onnx")
WAKEWORD_PHRASE = os.getenv("WAKEWORD_PHRASE", "hey mivi").strip() or "hey mivi"
WAKEWORD_THRESHOLD = 0.5
WAKEWORD_RMS_THRESHOLD = 0.012
WAKEWORD_SILENCE_SECONDS = 1.5
WAKEWORD_START_TIMEOUT = 5.0
WAKEWORD_MAX_SECONDS = 15.0
WAKEWORD_FRAME_SAMPLES = 1280  # 80 ms at 16 kHz

# Two-stage speech detection: Silero VAD (ONNX) + auto-calibrated proximity gate
VAD_MODEL_PATH = BASE_DIR / "models" / "silero_vad.onnx"
VAD_SPEECH_THRESHOLD = float(os.getenv("VAD_SPEECH_THRESHOLD", "0.55"))
VAD_CHUNK_SAMPLES = 512  # 32 ms at 16 kHz mono
MIN_VOICE_RMS = float(os.getenv("MIN_VOICE_RMS", "0.015"))
PROXIMITY_MULTIPLIER = float(os.getenv("PROXIMITY_MULTIPLIER", "2.2"))
AMBIENT_CALIBRATE_STARTUP_SECONDS = 0.5
AMBIENT_CALIBRATE_BUTTON_SECONDS = 1.0
VAD_SILENCE_STOP_SECONDS = 1.1
MAX_LISTEN_SECONDS = 12

BARGE_IN_ENABLED = os.getenv("BARGE_IN_ENABLED", "true").strip().lower() == "true"
BARGE_IN_RMS_THRESHOLD = float(os.getenv("BARGE_IN_RMS_THRESHOLD", "0.045"))
BARGE_IN_CONSECUTIVE_FRAMES = 3
BARGE_IN_GRACE_SECONDS = 0.35

GROQ_STT_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_STT_MODEL = "whisper-large-v3-turbo"
WHISPER_PROMPT = ("Open Chrome, close tab, switch tab, switch to Antigravity, VS Code, YouTube, "
                   "Gemini, ChatGPT, Codex, Antigravity, Spotify, Notepad, Chrome, Explorer, "
                   "Downloads, Desktop, minimize, maximize, snap left, snap right, take screenshot, "
                  "paste screenshot, organize folder, save note, journal entry, log workout, "
                  "log expense, spending today, start bansuri practice, night mode, explain this, "
                  "translate to English, exit.")
GROQ_STT_PROMPT = WHISPER_PROMPT

ELEVENLABS_MODEL_ID = "eleven_flash_v2_5"
ELEVENLABS_DEFAULT_VOICE_ID = "JBFqnCBsd6RMkjVDRZzb"
EDGE_TTS_VOICE = "en-IN-NeerjaNeural"
USE_ELEVENLABS = os.getenv("USE_ELEVENLABS", "false").strip().lower() == "true"

# LLM & Vision Router settings
GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_BACKUP_MODEL = "gemini-3.8-flash"
GEMINI_LIVE_MODEL = os.getenv("GEMINI_LIVE_MODEL", "gemini-4-live").strip() or "gemini-4-live"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
GROQ_LLM_MODEL = "openai/gpt-oss-20b"
GROQ_BACKUP_MODEL = "openai/gpt-oss-120b"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_MODEL = "openrouter/free"
NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
NVIDIA_MODEL = "meta/llama-3.3-70b-instruct"
LLM_TIMEOUT_SECONDS = 12

# On-demand vision settings (no local vision models)
VISION_MAX_WIDTH = 1280
VISION_JPEG_QUALITY = 80
VISION_TIMEOUT_SECONDS = 25
GROQ_VISION_MODEL = os.getenv("GROQ_VISION_MODEL", "qwen/qwen3.8-27b").strip() or "qwen/qwen3.8-27b"
OPENROUTER_VISION_MODEL = (
    os.getenv("OPENROUTER_VISION_MODEL", "nvidia/nemotron-3.5-super-vl:free").strip()
    or "nvidia/nemotron-3.5-super-vl:free"
)
OPENROUTER_VISION_BACKUP_MODEL = "openrouter/free"
GEMINI_VISION_MODEL = os.getenv("GEMINI_VISION_MODEL", GEMINI_MODEL).strip() or GEMINI_MODEL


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
