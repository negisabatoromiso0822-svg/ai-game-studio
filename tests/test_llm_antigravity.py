"""Unit tests for the antigravity provider in studio/llm.py."""
from __future__ import annotations

import asyncio
import os
import unittest
from unittest.mock import patch

from studio.llm import ConfigError, LLMClient


class _FakeResponse:
    def __init__(self, tokens: list[str]):
        self._tokens = tokens

    def __aiter__(self):
        async def gen():
            for t in self._tokens:
                yield t
        return gen()


class _FakeAgent:
    last_cfg = None
    last_prompt = None

    def __init__(self, cfg):
        _FakeAgent.last_cfg = cfg

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def chat(self, prompt: str):
        _FakeAgent.last_prompt = prompt
        return _FakeResponse(["Hello ", "from ", "Antigravity!"])


class AntigravityProviderTests(unittest.TestCase):
    def _cfg(self):
        return {
            "providers": {
                "antigravity": {"type": "antigravity", "api_key_env": "GEMINI_API_KEY"},
            },
            "models": {
                "antigravity": {"provider": "antigravity", "model": "gemini-2.5-pro"},
            },
            "limits": {"max_llm_calls": 10},
        }

    def test_missing_api_key_raises_config_error(self):
        client = LLMClient(self._cfg())
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GEMINI_API_KEY", None)
            with self.assertRaises(ConfigError):
                asyncio.run(client.complete("antigravity", "sys", "hi"))

    def test_complete_streams_tokens_via_antigravity_sdk(self):
        client = LLMClient(self._cfg())
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-dummy-key"}):
            with patch("google.antigravity.Agent", _FakeAgent):
                out = asyncio.run(client.complete("antigravity", "You are Director.", "Plan Sprint 1"))
        self.assertEqual(out, "Hello from Antigravity!")
        self.assertEqual(_FakeAgent.last_prompt, "Plan Sprint 1")
        self.assertEqual(_FakeAgent.last_cfg.system_instructions, "You are Director.")
        self.assertEqual(_FakeAgent.last_cfg.api_key, "test-dummy-key")
        self.assertEqual(_FakeAgent.last_cfg.model, "gemini-2.5-pro")


if __name__ == "__main__":
    unittest.main()
