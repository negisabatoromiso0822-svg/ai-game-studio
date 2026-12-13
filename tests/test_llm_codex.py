"""Unit tests for the codex CLI provider in studio/llm.py."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from studio.llm import ConfigError, LLMClient


class _FakeProcess:
    def __init__(self, returncode: int = 0, stdout: bytes = b"", stderr: bytes = b"", out_file: str | None = None, out_text: str = ""):
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self._out_file = out_file
        self._out_text = out_text
        self.received_input: bytes = b""

    async def communicate(self, input_bytes: bytes | None = None):
        self.received_input = input_bytes or b""
        if self._out_file and self._out_text:
            Path(self._out_file).write_text(self._out_text, encoding="utf-8")
        return self._stdout, self._stderr

    def kill(self):
        pass


class CodexProviderTests(unittest.TestCase):
    def _cfg(self):
        return {
            "providers": {
                "codex": {"type": "codex", "sandbox": "read-only", "timeout_sec": 60},
            },
            "models": {
                "gpt": {"provider": "codex", "model": "gpt-5.4"},
            },
            "limits": {"max_llm_calls": 10},
        }

    def test_complete_invokes_codex_exec_and_strips_openai_api_key(self):
        client = LLMClient(self._cfg())
        captured: dict = {}

        async def fake_create_subprocess_exec(*cmd, **kwargs):
            captured["cmd"] = list(cmd)
            captured["env"] = kwargs.get("env", {})
            out_idx = captured["cmd"].index("--output-last-message") + 1
            proc = _FakeProcess(
                returncode=0,
                out_file=captured["cmd"][out_idx],
                out_text="Hello from Codex CLI!",
            )
            captured["proc"] = proc
            return proc

        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-should-not-be-passed"}):
            with patch.object(LLMClient, "_resolve_codex_bin", return_value="codex.exe"):
                with patch("asyncio.create_subprocess_exec", side_effect=fake_create_subprocess_exec):
                    result = asyncio.run(client.complete("gpt", "You are Reviewer.", "Review this diff."))

        self.assertEqual(result, "Hello from Codex CLI!")
        self.assertNotIn("OPENAI_API_KEY", captured["env"])
        self.assertIn("exec", captured["cmd"])
        self.assertIn("--model", captured["cmd"])
        self.assertIn("gpt-5.4", captured["cmd"])
        self.assertIn("--sandbox", captured["cmd"])
        self.assertIn("read-only", captured["cmd"])
        self.assertIn("--ephemeral", captured["cmd"])
        self.assertEqual(captured["cmd"][-1], "-")
        stdin_text = captured["proc"].received_input.decode("utf-8")
        self.assertIn("You are Reviewer.", stdin_text)
        self.assertIn("Review this diff.", stdin_text)

    def test_auth_error_raises_config_error_without_retrying(self):
        client = LLMClient(self._cfg())
        calls = 0

        async def fake_create_subprocess_exec(*cmd, **kwargs):
            nonlocal calls
            calls += 1
            return _FakeProcess(returncode=1, stderr=b"Error: not logged in. Run codex login.")

        with patch.object(LLMClient, "_resolve_codex_bin", return_value="codex.exe"):
            with patch("asyncio.create_subprocess_exec", side_effect=fake_create_subprocess_exec):
                with self.assertRaises(ConfigError):
                    asyncio.run(client.complete("gpt", "sys", "hi"))

        self.assertEqual(calls, 1)

    def test_resolve_codex_bin_detects_installed_binary(self):
        exe = LLMClient._resolve_codex_bin({})
        self.assertTrue(Path(exe).is_file(), f"Detected codex path does not exist: {exe}")


if __name__ == "__main__":
    unittest.main()
