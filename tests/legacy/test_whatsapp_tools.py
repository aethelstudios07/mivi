"""Offline tests for WhatsApp Web tools, safety gates, and routing."""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import config
import fast_router
import llm_router
import main
import tools
import whatsapp_tools


class FakeCDP:
    """Scripted stand-in for _CDPClient that verifies commands without a browser."""

    def __init__(self, handler):
        self._handler = handler
        self.inserted: list[tuple[str, bool]] = []
        self.backspaces = 0
        self.closed = False

    def evaluate(self, expression: str, await_promise: bool = False):
        return self._handler(expression, self)

    def press_backspace(self):
        self.backspaces += 1

    def press_escape(self):
        pass

    def insert_text(self, text: str, multiline_shift_enter: bool = False):
        self.inserted.append((text, multiline_shift_enter))

    def close(self):
        self.closed = True


class WhatsAppToolsTests(unittest.TestCase):
    def setUp(self):
        whatsapp_tools.clear_last_draft()

    def tearDown(self):
        whatsapp_tools.clear_last_draft()

    def test_validate_ws_url_loopback_only(self):
        valid = f"ws://127.0.0.1:{whatsapp_tools.WA_DEBUG_PORT}/devtools/page/ABC123"
        self.assertEqual(whatsapp_tools._validate_ws_url(valid), valid)
        for bad in (
            f"ws://example.com:{whatsapp_tools.WA_DEBUG_PORT}/devtools/page/ABC",
            f"wss://127.0.0.1:{whatsapp_tools.WA_DEBUG_PORT}/devtools/page/ABC",
            "ws://127.0.0.1:9999/devtools/page/ABC",
            f"ws://127.0.0.1:{whatsapp_tools.WA_DEBUG_PORT}/other",
        ):
            with self.subTest(bad):
                with self.assertRaises(RuntimeError):
                    whatsapp_tools._validate_ws_url(bad)

    def test_qr_login_required_message(self):
        def handler(expr, _cdp):
            if "qr_required" in expr:
                return "qr_required"
            return None

        cdp = FakeCDP(handler)
        with patch.object(whatsapp_tools, "_ensure_wa_target",
                          return_value=({"webSocketDebuggerUrl": "ws://127.0.0.1:9223/devtools/page/1"}, False, None)), \
             patch.object(whatsapp_tools, "_CDPClient", return_value=cdp), \
             patch.object(whatsapp_tools, "_focus_wa_web_window"):
            ok, msg = whatsapp_tools.wa_open_chat("Vansh")
        self.assertFalse(ok)
        self.assertIn("QR login", msg)
        self.assertTrue(cdp.closed)

    def test_open_chat_and_ambiguous_match(self):
        def ambiguous_handler(expr, _cdp):
            if "qr_required" in expr:
                return "ready"
            if "header.querySelector" in expr and "main" in expr and "ARGS" not in expr:
                return "Other"
            if "clickedButton" in expr:
                return {"ok": True, "isContentEditable": True}
            if 'status: "ambiguous"' in expr:
                return {"status": "ambiguous", "matches": ["Vansh Sharma", "Vansh Verma"]}
            return False

        cdp = FakeCDP(ambiguous_handler)
        with patch.object(whatsapp_tools, "_with_wa_session", side_effect=lambda fn: fn(cdp)):
            ok, msg = whatsapp_tools.wa_open_chat("Vansh")
        self.assertFalse(ok)
        self.assertIn("Multiple chats match", msg)
        self.assertIn("Vansh Sharma", msg)

    def test_read_messages_returns_sender_labels(self):
        def handler(expr, _cdp):
            if "data-pre-plain-text" in expr:
                return {
                    "ok": True,
                    "chat": "Vansh",
                    "messages": [
                        {"sender": "Vansh", "text": "Hey, meeting at 5?", "time": "14:10"},
                        {"sender": "You", "text": "On my way!", "time": "14:12"},
                    ],
                }
            return "Vansh"

        cdp = FakeCDP(handler)
        with patch.object(whatsapp_tools, "_with_wa_session", side_effect=lambda fn: fn(cdp)):
            ok, msg = whatsapp_tools.wa_read_messages("Vansh", count=5)
        self.assertTrue(ok)
        self.assertIn("Last 2 message(s) from Vansh:", msg)
        self.assertIn("Vansh: Hey, meeting at 5?", msg)
        self.assertIn("You: On my way!", msg)
        self.assertFalse(whatsapp_tools.wa_read_messages("Vansh", count=0)[0])
        self.assertFalse(whatsapp_tools.wa_read_messages("Vansh", count=51)[0])

    def test_draft_never_sends_and_stores_last_draft(self):
        send_clicked = False

        def handler(expr, _cdp):
            nonlocal send_clicked
            if "aria-label=\"Send\"" in expr:
                send_clicked = True
                return True
            if "Message input box" in expr:
                return {"ok": True, "text": ""}
            if "footer [contenteditable=\"true\"][role=\"textbox\"], footer [contenteditable=\"true\"]" in expr:
                return "Running 10 minutes late"
            return "Vansh"

        cdp = FakeCDP(handler)
        with patch.object(whatsapp_tools, "_with_wa_session", side_effect=lambda fn: fn(cdp)):
            ok, msg = whatsapp_tools.wa_draft_message("Vansh", "Running 10 minutes late")
        self.assertTrue(ok)
        self.assertFalse(send_clicked)
        self.assertIn("Vansh", msg)
        self.assertIn("Running 10 minutes late", msg)
        self.assertEqual(cdp.inserted, [("Running 10 minutes late", True)])
        self.assertEqual(
            whatsapp_tools.get_last_draft(),
            {"contact": "Vansh", "text": "Running 10 minutes late"},
        )

    def test_send_refused_unless_confirmed_true(self):
        with patch.object(whatsapp_tools, "_with_wa_session") as session:
            for value in (False, None, 1, "true", "yes"):
                with self.subTest(value=value):
                    ok, msg = whatsapp_tools.wa_send_confirmed_message("Vansh", "Hi", confirmed=value)
                    self.assertFalse(ok)
                    self.assertIn("confirmation", msg.lower())
            session.assert_not_called()

    def test_send_confirmed_clears_draft_after_send(self):
        whatsapp_tools._set_last_draft("Vansh", "Hello")
        composer_reads = iter(["Hello", ""])

        def handler(expr, _cdp):
            if "Message input box" in expr:
                return {"ok": True, "text": ""}
            if "aria-label=\"Send\"" in expr:
                return True
            if "footer [contenteditable=\"true\"][role=\"textbox\"], footer [contenteditable=\"true\"]" in expr:
                return next(composer_reads, "")
            return "Vansh"

        cdp = FakeCDP(handler)
        with patch.object(whatsapp_tools, "_with_wa_session", side_effect=lambda fn: fn(cdp)):
            ok, msg = whatsapp_tools.wa_send_confirmed_message("Vansh", "Hello", confirmed=True)
        self.assertTrue(ok)
        self.assertIn("Sent WhatsApp message to Vansh", msg)
        self.assertIsNone(whatsapp_tools.get_last_draft())

    def test_execute_action_ignores_llm_confirmed_flag(self):
        whatsapp_tools._set_last_draft("Vansh", "See you at 6")
        with patch.object(whatsapp_tools, "wa_send_confirmed_message",
                          wraps=whatsapp_tools.wa_send_confirmed_message) as send_fn, \
             patch.object(whatsapp_tools, "_with_wa_session") as session:
            confirm = Mock(return_value=False)
            ok, msg = tools.execute_action(
                "wa_send_confirmed_message",
                {"confirmed": True},
                confirm_action=confirm,
            )
            self.assertFalse(ok)
            self.assertIn("confirmation", msg.lower())
            confirm.assert_called_once()
            self.assertIn("Vansh", confirm.call_args.args[0])
            self.assertIn("See you at 6", confirm.call_args.args[0])
            send_fn.assert_called_once_with("Vansh", "See you at 6", confirmed=False)
            session.assert_not_called()

    def test_execute_action_sends_only_when_user_confirms(self):
        whatsapp_tools._set_last_draft("Vansh", "Hi!")
        with patch.object(whatsapp_tools, "wa_send_confirmed_message",
                          return_value=(True, "Sent WhatsApp message to Vansh.")) as send_fn:
            ok, _ = tools.execute_action(
                "wa_send_confirmed_message",
                {},
                confirm_action=Mock(return_value=True),
            )
        self.assertTrue(ok)
        send_fn.assert_called_once_with("Vansh", "Hi!", confirmed=True)

    def test_start_call_falls_back_to_native_app(self):
        def handler(expr, _cdp):
            if "button_not_found" in expr:
                return {"ok": False, "reason": "button_not_found"}
            return "Vansh"

        cdp = FakeCDP(handler)
        with patch.object(whatsapp_tools, "_with_wa_session", side_effect=lambda fn: fn(cdp)), \
             patch.object(whatsapp_tools, "_focus_native_whatsapp_app",
                          return_value=(True, "Focused WhatsApp desktop app.")) as focus_app:
            ok, msg = whatsapp_tools.wa_start_call("Vansh", video=True)
        self.assertTrue(ok)
        self.assertIn("video call", msg)
        self.assertIn("Focused WhatsApp desktop app", msg)
        focus_app.assert_called_once()

    def test_start_call_uses_web_button_when_available(self):
        def handler(expr, _cdp):
            if "button_not_found" in expr:
                return {"ok": True, "label": "voice call"}
            return "Vansh"

        cdp = FakeCDP(handler)
        with patch.object(whatsapp_tools, "_with_wa_session", side_effect=lambda fn: fn(cdp)), \
             patch.object(whatsapp_tools, "_focus_native_whatsapp_app") as focus_app:
            ok, msg = whatsapp_tools.wa_start_call("Vansh", video=False)
        self.assertTrue(ok)
        self.assertIn("Starting WhatsApp voice call with Vansh", msg)
        focus_app.assert_not_called()

    def test_fast_router_and_llm_schema(self):
        cases = {
            "read last 5 messages from Vansh": ("wa_read_messages", {"contact_or_group": "Vansh", "count": 5}),
            "read last 3 WhatsApp messages from Design Group on WhatsApp": (
                "wa_read_messages", {"contact_or_group": "Design Group", "count": 3}
            ),
            "read WhatsApp messages from Mom and Dad": (
                "wa_read_messages", {"contact_or_group": "Mom and Dad", "count": 10}
            ),
            "draft a WhatsApp message to Vansh saying Running late": (
                "wa_draft_message", {"contact_or_group": "Vansh", "text": "Running late"}
            ),
            "draft a whatsapp message to Priya: Happy birthday!": (
                "wa_draft_message", {"contact_or_group": "Priya", "text": "Happy birthday"}
            ),
            "send that WhatsApp message": ("wa_send_confirmed_message", {}),
            "call Vansh on WhatsApp": ("wa_start_call", {"contact_or_group": "Vansh", "video": False}),
            "video call Vansh on WhatsApp": ("wa_start_call", {"contact_or_group": "Vansh", "video": True}),
            "open WhatsApp chat with Vansh": ("wa_open_chat", {"contact_or_group": "Vansh"}),
        }
        with patch.dict(config.PLUGINS, {"whatsapp_experimental": True}, clear=False):
            llm_router.refresh_valid_tools()
            for phrase, (tool, args) in cases.items():
                with self.subTest(phrase):
                    self.assertEqual(fast_router.route_fast(phrase)["actions"], [{"tool": tool, "args": args}])

            self.assertIsNone(fast_router.route_fast("read last 5 messages from Vansh and summarize them"))
            self.assertEqual(
                fast_router.route_fast("open WhatsApp")["actions"],
                [{"tool": "open_app", "args": {"name": "whatsapp"}}],
            )
            for name in (
                "wa_open_chat", "wa_read_messages", "wa_draft_message",
                "wa_send_confirmed_message", "wa_start_call",
            ):
                self.assertIn(name, llm_router.VALID_TOOLS)
            normalized = llm_router._normalize_result({
                "reply": "Reading messages.",
                "actions": [{"tool": "wa_read_messages", "args": {"contact_or_group": "Vansh", "count": 5}}],
            })
            self.assertEqual(normalized["actions"][0]["tool"], "wa_read_messages")
        llm_router.refresh_valid_tools()

    def test_launch_uses_persistent_profile_and_rejects_port_clash(self):
        with patch.object(whatsapp_tools, "WA_DEBUG_PORT", whatsapp_tools.CHROME_DEBUG_PORT):
            ok, msg = whatsapp_tools._launch_wa_browser()
            self.assertFalse(ok)
            self.assertIn("CHROME_DEBUG_PORT", msg)

        with patch.object(whatsapp_tools, "_find_browser_exe", return_value=("C:\\chrome.exe", None)), \
             patch.object(whatsapp_tools.subprocess, "Popen") as popen:
            ok, _ = whatsapp_tools._launch_wa_browser()
        self.assertTrue(ok)
        args = popen.call_args.args[0]
        self.assertIn(f"--app={whatsapp_tools.WA_URL}", args)
        self.assertTrue(any(a.startswith("--user-data-dir=") and "wa_profile" in a for a in args))
        self.assertIn("--remote-debugging-address=127.0.0.1", args)
        self.assertFalse(popen.call_args.kwargs.get("shell", False))

    def test_main_displays_and_speaks_draft_readback(self):
        with patch.object(main, "AudioRecorder"), patch.object(main, "TTSPlayer") as tts_cls, \
             patch.object(main, "MiviPill") as pill_cls, patch.object(main, "WakeWordListener"):
            controller = main.MiviController(Mock())
        with patch.dict(config.PLUGINS, {"whatsapp_experimental": True}, clear=False), \
             patch.object(main, "transcribe_audio", return_value="draft a WhatsApp message to Vansh saying Hi"), \
             patch.object(main, "execute_action", return_value=(True, "Draft ready for Vansh (not sent): Hi")):
            controller._process_audio(b"wav", 0, controller._active_cancel)
        pill_cls.return_value.state_changed.emit.assert_any_call(
            "result", "", "Draft ready for Vansh (not sent): Hi"
        )
        tts_cls.return_value.speak.assert_called_once()
        self.assertIn("Draft ready for Vansh", tts_cls.return_value.speak.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
