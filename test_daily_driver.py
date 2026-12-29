"""Offline tests for daily-driver tools. No desktop actions are performed."""

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import config
import llm_router
import tools


class DailyDriverTests(unittest.TestCase):
    def test_local_routes(self):
        cases = {
            "How's my RAM?": ("system_status", {}),
            "Paste the second last thing I copied": ("paste_from_history", {"index": 2}),
            "Set a 20 minute timer": ("set_timer", {"minutes": 20.0, "label": "Timer"}),
            "Kill port 5173": ("kill_port", {"port": 5173}),
            "Fix grammar on this": ("transform_selected_text", {"instruction": "fix grammar"}),
            "Open my latest download": ("open_latest_file", {"folder": "downloads", "ext": None}),
        }
        with patch.dict(config.PLUGINS, {"dev": True, "personal": True}, clear=False):
            for text, (tool, args) in cases.items():
                with self.subTest(text=text):
                    result = llm_router.route_command(text)["actions"][0]
                    self.assertEqual(result, {"tool": tool, "args": args})

    def test_history_is_bounded_and_one_based(self):
        with tools._clipboard_lock:
            tools.clipboard_history.clear()
            tools.clipboard_history.extendleft(str(i) for i in range(12))
        try:
            with patch.object(tools, "_paste_text", return_value=(True, "ok")) as paste:
                self.assertTrue(tools.paste_from_history(2)[0])
                paste.assert_called_once_with("10", None)
                self.assertFalse(tools.paste_from_history(11)[0])
        finally:
            tools.clipboard_history.clear()

    def test_snippets_created_and_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snippets.json"
            with patch.object(tools, "SNIPPETS_FILE", path), patch.object(tools, "_paste_text", return_value=(True, "ok")) as paste:
                self.assertTrue(tools.insert_snippet("signature")[0])
                self.assertIn("email", json.loads(path.read_text(encoding="utf-8")))
                paste.assert_called_once_with("Best regards", None)
                self.assertFalse(tools.insert_snippet("missing")[0])

    def test_commit_requires_confirmation_before_staging(self):
        status = SimpleNamespace(returncode=0, stdout=" M file.txt", stderr="")
        with patch.object(tools, "_git_project", return_value=Path("project")), patch.object(tools, "_git", return_value=status) as git:
            self.assertFalse(tools.git_quick_commit("mivi", "Update", lambda *_: False)[0])
            self.assertEqual(git.call_count, 1)
            self.assertEqual(git.call_args.args[1:], ("status", "-s"))

    def test_termination_requires_confirmation_and_rechecks_identity(self):
        process = Mock()
        process.name.return_value = "node.exe"
        process.create_time.return_value = 123
        pid = os.getpid() + 1000
        with patch.object(tools, "_port_listeners", return_value={pid}), patch.object(tools.psutil, "Process", return_value=process):
            self.assertFalse(tools.kill_port(5173, lambda *_: False)[0])
            process.terminate.assert_not_called()
            self.assertTrue(tools.kill_port(5173, lambda *_: True)[0])
            process.terminate.assert_called_once()

    def test_changed_listener_is_not_terminated(self):
        process = Mock()
        process.name.return_value = "node.exe"
        pid = os.getpid() + 1000
        with patch.object(tools, "_port_listeners", side_effect=[{pid}, set()]), patch.object(tools.psutil, "Process", return_value=process):
            self.assertFalse(tools.kill_port(5173, lambda *_: True)[0])
            process.terminate.assert_not_called()

    def test_recent_and_extension_filter(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "old.pdf").write_text("pdf")
            (root / "new.png").write_text("image")
            os.utime(root / "old.pdf", (100, 100))
            os.utime(root / "new.png", (200, 200))
            with patch.object(tools, "_resolve_single_folder", return_value=root), patch.object(tools, "open_file", return_value=(True, "ok")) as open_file:
                self.assertEqual(tools.recent_files(count=1)[1], str(root / "new.png"))
                self.assertTrue(tools.open_latest_file(ext="pdf")[0])
                open_file.assert_called_once_with(str(root / "old.pdf"))

    def test_unfamiliar_download_requires_confirmation(self):
        with patch.object(tools, "_recent_paths", return_value=[Path("setup.exe")]), patch.object(tools, "open_file") as open_file:
            self.assertFalse(tools.open_latest_file()[0])
            open_file.assert_not_called()

    def test_timer_is_daemon_and_cancelable(self):
        timer = Mock()
        with patch.object(tools.threading, "Timer", return_value=timer) as timer_class:
            self.assertTrue(tools.set_timer(20, "Build", lambda _: None)[0])
            self.assertEqual(timer_class.call_args.args[0], 1200)
            self.assertTrue(timer.daemon)
            tools.cancel_all_timers()
            timer.cancel.assert_called_once()
        self.assertFalse(tools.set_timer(float("nan"), on_fire=lambda _: None)[0])

    def test_rewrite_does_not_execute_actions(self):
        caller = Mock(return_value={"reply": "Corrected text", "actions": []})
        with patch.object(llm_router, "PROVIDERS", (("Groq", "model", caller),)):
            self.assertEqual(llm_router.rewrite_text("bad text", "fix grammar"), "Corrected text")
            self.assertIn("bad text", caller.call_args.args[0])
        canceled = threading.Event()
        canceled.set()
        self.assertEqual(llm_router.rewrite_text("text", "fix", canceled), "")


if __name__ == "__main__":
    unittest.main()
