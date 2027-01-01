"""Prepare the three ONNX files needed by openWakeWord on Windows."""
from pathlib import Path

import requests

from mivi.core.config import BASE_DIR, WAKEWORD_MODEL

MODEL_DIR = BASE_DIR / "models" / "openwakeword"
RELEASE_URL = "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1"
FEATURE_FILES = ("melspectrogram.onnx", "embedding_model.onnx")
FALLBACK_FILE = "hey_jarvis_v0.1.onnx"


def prepare_wake_models() -> tuple[Path, Path, Path]:
    """Download only missing official ONNX assets and return classifier and feature paths."""
    custom = Path(WAKEWORD_MODEL).expanduser()
    if not custom.is_absolute():
        custom = BASE_DIR / custom
    if custom.is_file():
        classifier = custom
        print(f"[WAKE] Using custom model {custom.name}")
    else:
        classifier = MODEL_DIR / FALLBACK_FILE
        print("[WAKE] Custom model missing. Using built-in 'hey jarvis'.")
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    names = list(FEATURE_FILES)
    if classifier == MODEL_DIR / FALLBACK_FILE:
        names.append(FALLBACK_FILE)
    for name in names:
        target = MODEL_DIR / name
        if target.is_file() and target.stat().st_size > 0:
            continue
        partial = target.with_suffix(target.suffix + ".part")
        print(f"[WAKE] Downloading {name} from openWakeWord")
        try:
            with requests.get(f"{RELEASE_URL}/{name}", stream=True, timeout=(10, 60)) as response:
                response.raise_for_status()
                with partial.open("wb") as output:
                    for chunk in response.iter_content(64 * 1024):
                        if chunk:
                            output.write(chunk)
            if partial.stat().st_size == 0:
                raise RuntimeError(f"Empty download for {name}")
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)
    return classifier, MODEL_DIR / FEATURE_FILES[0], MODEL_DIR / FEATURE_FILES[1]


if __name__ == "__main__":
    for path in prepare_wake_models():
        print(f"[WAKE] Ready: {path.name}")

