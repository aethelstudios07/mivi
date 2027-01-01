"""Canonical repository-root path anchor shared across all mivi subpackages."""

from __future__ import annotations

from pathlib import Path

_ANCHOR_MARKERS = ("config.example.yaml", "requirements.txt")
_candidate = Path(__file__).resolve().parents[2]
if not any((_candidate / marker).exists() for marker in _ANCHOR_MARKERS):
    raise RuntimeError(
        f"PROJECT_ROOT resolution failed: expected project markers at {_candidate}"
    )

PROJECT_ROOT: Path = _candidate
BASE_DIR: Path = PROJECT_ROOT
