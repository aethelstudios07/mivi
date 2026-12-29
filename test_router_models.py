"""Offline regression tests for provider model selection and response handling."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import llm_router as router


def completion(content):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


class ModelRoutingTests(unittest.TestCase):
    def test_fenced_json(self):
        expected = {"reply": "Done", "actions": []}
        for text in (
            '```json\n{"reply":"Done","actions":[]}\n```',
            '```JSON\n{"reply":"Done","actions":[]}',
            'Here is the result:\n```json\n{"reply":"Done","actions":[]}\n```',
        ):
            self.assertEqual(router._extract_json_object(text), expected)

    def test_groq_backup_and_reasoning_options(self):
        result = {"reply": "Done", "actions": []}
        with patch.object(router, "_call_openai_compat", side_effect=[RuntimeError("404"), result]) as call:
            self.assertEqual(router._call_groq("hello", "system"), result)
        self.assertEqual([c.kwargs["model"] for c in call.call_args_list],
                         ["openai/gpt-oss-20b", "openai/gpt-oss-120b"])
        self.assertTrue(all(c.kwargs["reasoning_effort"] == "low" for c in call.call_args_list))

    def test_groq_request_budget(self):
        client = Mock()
        client.chat.completions.create.return_value = completion('{"reply":"Done","actions":[]}')
        with patch.object(router, "OpenAI", return_value=client), patch.object(router, "GROQ_API_KEY", "test-key"):
            router._call_groq("hello", "system")
        kwargs = client.chat.completions.create.call_args.kwargs
        self.assertEqual(kwargs["reasoning_effort"], "low")
        self.assertEqual(kwargs["max_completion_tokens"], 1024)

    def test_free_router_retries_only_empty_content(self):
        client = Mock()
        client.chat.completions.create.side_effect = [
            completion("  "), completion('{"reply":"Done","actions":[]}')]
        with patch.object(router, "OpenAI", return_value=client), patch.object(router, "OPENROUTER_API_KEY", "test-key"):
            self.assertEqual(router._call_openrouter("hello", "system")["reply"], "Done")
        self.assertEqual(client.chat.completions.create.call_count, 2)

    def test_free_router_stops_after_two_empty_responses(self):
        client = Mock()
        client.chat.completions.create.return_value = completion(None)
        with patch.object(router, "OpenAI", return_value=client), patch.object(router, "OPENROUTER_API_KEY", "test-key"):
            with self.assertRaises(ValueError):
                router._call_openrouter("hello", "system")
        self.assertEqual(client.chat.completions.create.call_count, 2)

    def test_gemini_backup(self):
        client = Mock()
        client.models.generate_content.side_effect = [
            RuntimeError("model unavailable"), SimpleNamespace(text='{"reply":"Done","actions":[]}')]
        with patch.object(router.genai, "Client", return_value=client), patch.object(router, "GEMINI_API_KEY", "test-key"):
            self.assertEqual(router._call_gemini("hello", "system")["reply"], "Done")
        self.assertEqual([c.kwargs["model"] for c in client.models.generate_content.call_args_list],
                         ["gemini-3.5-flash-lite", "gemini-3.8-flash"])

    def test_nvidia_410_skips_future_requests(self):
        gone = RuntimeError("gone")
        gone.status_code = 410
        router._nvidia_gone.clear()
        try:
            with patch.object(router, "_call_openai_compat", side_effect=gone) as call:
                with self.assertRaisesRegex(RuntimeError, "410"):
                    router._call_nvidia("hello", "system")
                with self.assertRaisesRegex(RuntimeError, "skipped"):
                    router._call_nvidia("hello", "system")
                call.assert_called_once()
        finally:
            router._nvidia_gone.clear()


if __name__ == "__main__":
    unittest.main()

