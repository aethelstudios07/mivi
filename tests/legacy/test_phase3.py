"""Offline tests for file reader, safe delete, integrations, and system audio capture."""
from __future__ import annotations

import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

import audio_io
import config
import fast_router
import file_reader
import integrations
import llm_router
import tools


class FileReaderTests(unittest.TestCase):
    def test_reads_text_csv_and_row_fast_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            txt = root / "notes.txt"
            txt.write_text("Mivi local test document", encoding="utf-8")
            sheet = root / "budget.csv"
            sheet.write_text("Item,Cost\nCoffee,150\nLunch,300\n", encoding="utf-8")
            with patch.object(file_reader, "ALLOWED_DIRS", [root]), \
                 patch.object(file_reader, "_answer_with_llm", return_value="Summary here."):
                ok, msg = file_reader.read_and_summarize_file(str(txt))
                self.assertTrue(ok)
                self.assertIn("Summary here.", msg)
            with patch.object(file_reader, "ALLOWED_DIRS", [root]), \
                 patch.object(file_reader, "_answer_with_llm") as llm:
                ok, msg = file_reader.read_and_summarize_file(str(sheet), "read row 2")
                self.assertTrue(ok)
                self.assertIn("Coffee | 150", msg)
                llm.assert_not_called()

    def test_blocks_outside_allowed_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            allowed = Path(tmp) / "allowed"
            allowed.mkdir()
            secret = Path(tmp) / "secret.txt"
            secret.write_text("secret", encoding="utf-8")
            with patch.object(file_reader, "ALLOWED_DIRS", [allowed]):
                ok, msg = file_reader.read_and_summarize_file(str(secret))
                self.assertFalse(ok)
                self.assertIn("Access denied", msg)

    def test_reads_latest_pdf_and_image_via_vision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pdf = root / "report.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            img = root / "shot.png"
            from PIL import Image
            Image.new("RGB", (20, 20), "white").save(img)
            with patch.object(file_reader, "ALLOWED_DIRS", [root]), \
                 patch.object(file_reader, "_extract_pdf", return_value="Quarterly growth was 12%."), \
                 patch.object(file_reader, "_answer_with_llm", return_value="Growth was 12%."):
                ok, msg = file_reader.read_and_summarize_file("latest pdf")
                self.assertTrue(ok)
                self.assertIn("report.pdf", msg)
                self.assertIn("12%", msg)
            with patch.object(file_reader, "ALLOWED_DIRS", [root]), \
                 patch("vision_tools._query_vision", return_value=({"answer": "White square."}, "")):
                ok, msg = file_reader.read_and_summarize_file(str(img), "What is this?")
                self.assertTrue(ok)
                self.assertIn("White square.", msg)


class SafeDeleteTests(unittest.TestCase):
    def test_trash_file_requires_confirmation_and_uses_send2trash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "old.txt"
            target.write_text("bye", encoding="utf-8")
            fake_send2trash = types.ModuleType("send2trash")
            fake_send2trash.send2trash = Mock()
            with patch.dict(sys.modules, {"send2trash": fake_send2trash}), \
                 patch.object(tools, "ALLOWED_DIRS", [root]):
                ok, msg = tools.trash_file(str(target), confirmed=False)
                self.assertFalse(ok)
                fake_send2trash.send2trash.assert_not_called()

                ok, msg = tools.execute_action(
                    "trash_file",
                    {"path": str(target), "confirmed": True},
                    confirm_action=Mock(return_value=False),
                )
                self.assertFalse(ok)
                fake_send2trash.send2trash.assert_not_called()

                ok, msg = tools.trash_file(str(root), confirmed=True)
                self.assertFalse(ok)
                fake_send2trash.send2trash.assert_not_called()

                ok, msg = tools.trash_file(str(target), confirmed=True)
                self.assertTrue(ok)
                fake_send2trash.send2trash.assert_called_once_with(str(target))

    def test_empty_recycle_bin_requires_confirmation(self):
        shell32 = Mock()
        shell32.SHEmptyRecycleBinW.return_value = 0
        with patch.object(tools.ctypes, "windll", types.SimpleNamespace(shell32=shell32)):
            ok, msg = tools.empty_recycle_bin(confirmed=False)
            self.assertFalse(ok)
            shell32.SHEmptyRecycleBinW.assert_not_called()

            ok, msg = tools.execute_action(
                "empty_recycle_bin",
                {"confirmed": True},
                confirm_action=Mock(return_value=False),
            )
            self.assertFalse(ok)
            shell32.SHEmptyRecycleBinW.assert_not_called()

            ok, msg = tools.empty_recycle_bin(confirmed=True)
            self.assertTrue(ok)
            shell32.SHEmptyRecycleBinW.assert_called_once()


class IntegrationsTests(unittest.TestCase):
    def test_unconfigured_integrations_fail_gracefully(self):
        with patch.object(integrations, "GOOGLE_TOKEN_PATH", Path("Z:/does-not-exist/token.json")):
            ok, msg = integrations.gmail_list_unread()
            self.assertFalse(ok)
            self.assertIn("credentials.json", msg)
            ok, msg = integrations.cal_list_events()
            self.assertFalse(ok)
            self.assertIn("credentials.json", msg)

        with patch.object(integrations, "TELEGRAM_BOT_TOKEN", ""):
            self.assertFalse(integrations.telegram_send("123", "hi", confirmed=True)[0])
        with patch.object(integrations, "SLACK_BOT_TOKEN", ""):
            self.assertFalse(integrations.slack_send("#general", "hi", confirmed=True)[0])

    def test_send_guardrails_ignore_llm_confirmed(self):
        with patch.object(integrations.requests, "post") as post:
            self.assertFalse(integrations.gmail_send("a@b.com", "Hi", "Body", confirmed=False)[0])
            self.assertFalse(integrations.telegram_send("123", "Hi", confirmed=False)[0])
            self.assertFalse(integrations.slack_send("#gen", "Hi", confirmed=False)[0])
            post.assert_not_called()

            for tool_name, args in (
                ("gmail_send", {"to": "a@b.com", "subject": "S", "body": "B", "confirmed": True}),
                ("telegram_send", {"chat_id": "123", "text": "Hi", "confirmed": True}),
                ("slack_send", {"channel": "#gen", "text": "Hi", "confirmed": True}),
            ):
                ok, msg = tools.execute_action(tool_name, args, confirm_action=Mock(return_value=False))
                self.assertFalse(ok)
                self.assertIn("confirmation", msg.lower())
            post.assert_not_called()

    def test_telegram_and_slack_send_when_confirmed(self):
        tg_resp = Mock(status_code=200)
        tg_resp.json.return_value = {"ok": True}
        slack_resp = Mock(status_code=200)
        slack_resp.json.return_value = {"ok": True}
        with patch.object(integrations, "TELEGRAM_BOT_TOKEN", "123:abc"), \
             patch.object(integrations, "SLACK_BOT_TOKEN", "xoxb-123"), \
             patch.object(integrations.requests, "post", side_effect=[tg_resp, slack_resp]) as post:
            self.assertTrue(integrations.telegram_send("99", "Hello", confirmed=True)[0])
            self.assertTrue(integrations.slack_send("#dev", "Deploy", confirmed=True)[0])
            self.assertEqual(post.call_count, 2)


class SystemAudioAndRoutingTests(unittest.TestCase):
    def test_system_audio_validates_and_transcribes(self):
        self.assertFalse(audio_io.listen_system_audio(seconds=0)[0])
        self.assertFalse(audio_io.listen_system_audio(seconds=500)[0])

        fake_pa = types.ModuleType("pyaudiowpatch")
        fake_pa.paWASAPI = 13
        fake_pa.paInt16 = 8
        stream = Mock()
        tone = (np.sin(np.linspace(0, 20, 1024)) * 5000).astype(np.int16).tobytes()
        stream.read.return_value = tone
        pa = Mock()
        pa.get_host_api_info_by_type.return_value = {"defaultOutputDevice": 1}
        pa.get_device_info_by_index.return_value = {
            "name": "Speakers", "isLoopbackDevice": True,
            "defaultSampleRate": 16000, "maxInputChannels": 1, "index": 1,
        }
        pa.open.return_value = stream
        fake_pa.PyAudio = Mock(return_value=pa)
        with patch.dict(sys.modules, {"pyaudiowpatch": fake_pa}), \
             patch.object(audio_io, "transcribe_audio", return_value="Let's ship it today.") as stt:
            ok, msg = audio_io.listen_system_audio(seconds=1.0)
        self.assertTrue(ok)
        self.assertIn("Let's ship it today.", msg)
        stt.assert_called_once()
        stream.close.assert_called_once()
        pa.terminate.assert_called_once()

    def test_fast_router_and_llm_tools(self):
        cases = {
            "summarize the latest PDF in Downloads": (
                "read_and_summarize_file", {"path_or_latest": "latest pdf in downloads"}
            ),
            "read row 2 of this Excel sheet": (
                "read_and_summarize_file", {"path_or_latest": "latest excel", "question": "read row 2"}
            ),
            "what did they just say": ("listen_system_audio", {"seconds": 15, "summarize": False}),
            "summarize the last 20 seconds of meeting audio": (
                "listen_system_audio", {"seconds": 20, "summarize": True}
            ),
            "empty the recycle bin": ("empty_recycle_bin", {}),
            "check unread emails": ("gmail_list_unread", {"max_results": 5}),
            "show upcoming calendar events": ("cal_list_events", {"max_results": 10, "days": 7}),
        }
        with patch.dict(config.PLUGINS, {"gmail_calendar": True, "slack_telegram": True}, clear=False):
            llm_router.refresh_valid_tools()
            try:
                for phrase, (tool, args) in cases.items():
                    with self.subTest(phrase):
                        self.assertEqual(fast_router.route_fast(phrase)["actions"], [{"tool": tool, "args": args}])
                for name in (
                    "read_and_summarize_file", "trash_file", "empty_recycle_bin",
                    "gmail_list_unread", "gmail_read", "gmail_draft", "gmail_send",
                    "cal_list_events", "cal_add_event", "telegram_send", "slack_send",
                    "listen_system_audio",
                ):
                    self.assertIn(name, llm_router.VALID_TOOLS)
            finally:
                pass
        llm_router.refresh_valid_tools()


if __name__ == "__main__":
    unittest.main()
