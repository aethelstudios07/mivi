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


if __name__ == "__main__":
    unittest.main()
