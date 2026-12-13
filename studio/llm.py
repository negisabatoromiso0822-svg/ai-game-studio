"""Multi-provider LLM client (Gemini / OpenAI / Anthropic / Antigravity / Codex CLI / mock).

Uses plain REST APIs via httpx for HTTP providers and local SDK/CLI for Antigravity & Codex.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from pathlib import Path
import shutil
import tempfile

import httpx

log = logging.getLogger("studio.llm")

RETRY_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}


class LLMError(RuntimeError):
    """Transient / response error (retried)."""


class ConfigError(RuntimeError):
    """Configuration problem (not retried)."""


class BudgetExceeded(RuntimeError):
    """The per-project LLM call budget was used up."""


class LLMClient:
    def __init__(self, cfg: dict):
        self.providers: dict = cfg.get("providers", {})
        self.models: dict = cfg.get("models", {})
        self.max_calls = int(cfg.get("limits", {}).get("max_llm_calls", 300))
        self.calls = 0
        self.usage: dict[str, int] = {}
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(900, connect=30))

    # ------------------------------------------------------------------ helpers
    def describe(self, alias: str) -> str:
        m = self.models.get(alias, {})
        return f"{alias} ({m.get('model', '?')})"

    def _resolve(self, alias: str) -> tuple[dict, dict]:
        if alias not in self.models:
            raise ConfigError(f"未定義のモデル alias です: {alias}")
        m = self.models[alias]
        p = dict(self.providers.get(m["provider"], {}))
        p.setdefault("type", m["provider"])
        return m, p

    def provider_conf(self, name: str) -> dict:
        p = dict(self.providers.get(name, {}))
        p.setdefault("type", name)
        return p

    @staticmethod
    def _key(p: dict, required: bool = True) -> str | None:
        env = p.get("api_key_env")
        if not env:
            return None
        k = os.getenv(env)
        if not k and required:
            raise ConfigError(f"環境変数 {env} が設定されていません")
        return k

    # ------------------------------------------------------------------ text
    async def complete(self, alias: str, system: str, prompt: str, max_tokens: int = 16000) -> str:
        if self.calls >= self.max_calls:
            raise BudgetExceeded(f"LLM呼び出し上限 ({self.max_calls}) に達しました")
        self.calls += 1
        self.usage[alias] = self.usage.get(alias, 0) + 1
        m, p = self._resolve(alias)
        fn = {
            "gemini": self._gemini,
            "openai": self._openai,
            "anthropic": self._anthropic,
            "antigravity": self._antigravity,
            "codex": self._codex,
            "mock": self._mock,
        }.get(p["type"])
        if fn is None:
            raise ConfigError(f"未知の provider type: {p['type']}")

        last: Exception | None = None
        for attempt in range(5):
            try:
                text = await fn(m, p, system, prompt, max_tokens)
                if not text or not text.strip():
                    raise ConfigError(f"{alias}: 空の応答が返りました（無駄な再課金を防ぐためリトライせず停止）")
                return text
            except httpx.HTTPStatusError as e:
                code = e.response.status_code
                if code not in RETRY_STATUS:
                    raise ConfigError(f"{alias}: HTTP {code} {e.response.text[:600]}") from e
                last = e
            except (httpx.TransportError, LLMError) as e:
                last = e
            wait = min(90, 4 * 2 ** attempt)
            log.warning("%s attempt %d failed (%s); retry in %ss", alias, attempt + 1, last, wait)
            await asyncio.sleep(wait)
        raise LLMError(f"{alias}: リトライ上限 ({last})")

    async def _gemini(self, m, p, system, prompt, max_tokens):
        base = p.get("base_url", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"maxOutputTokens": max_tokens, **m.get("extra", {})},
        }
        r = await self.http.post(
            f"{base}/models/{m['model']}:generateContent",
            headers={"x-goog-api-key": self._key(p)},
            json=body,
        )
        r.raise_for_status()
        data = r.json()
        cands = data.get("candidates") or []
        if not cands:
            raise LLMError(f"Gemini: 候補なし {str(data)[:300]}")
        parts = cands[0].get("content", {}).get("parts", [])
        return "".join(x.get("text", "") for x in parts if not x.get("thought"))

    async def _openai(self, m, p, system, prompt, max_tokens):
        base = p.get("base_url", "https://api.openai.com/v1").rstrip("/")
        headers = {}
        k = self._key(p, required=bool(p.get("api_key_env")))
        if k:
            headers["Authorization"] = f"Bearer {k}"
        body = {
            "model": m["model"],
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            **m.get("extra", {}),
        }
        r = await self.http.post(f"{base}/chat/completions", headers=headers, json=body)
        r.raise_for_status()
        return r.json()["choices"][0]["message"].get("content") or ""

    async def _anthropic(self, m, p, system, prompt, max_tokens):
        base = p.get("base_url", "https://api.anthropic.com/").rstrip("/")
        body = {
            "model": m["model"],
            "max_tokens": min(max_tokens, int(m.get("max_tokens", 32000))),
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
            "stream": True,
            **m.get("extra", {}),
        }
        headers = {
            "x-api-key": self._key(p),
            "anthropic-version": "2023-06-01",
            "accept": "text/event-stream",
        }
        chunks: list[str] = []
        stop_reason = None
        seen_types: set[str] = set()
        async with self.http.stream("POST", f"{base}/v1/messages", json=body, headers=headers) as r:
            if r.status_code >= 400:
                await r.aread()
                r.raise_for_status()
            async for line in r.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    ev = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                etype = ev.get("type", "")
                if etype:
                    seen_types.add(etype)
                if etype == "content_block_delta":
                    delta = ev.get("delta") or {}
                    if delta.get("type") == "text_delta":
                        chunks.append(delta.get("text", ""))
                elif etype == "message_delta":
                    stop_reason = (ev.get("delta") or {}).get("stop_reason") or stop_reason
                elif etype == "error":
                    raise LLMError(f"Anthropic stream error: {ev.get('error')}")
        text = "".join(chunks)
        if not text.strip():
            raise ConfigError(f"空の応答 (stop_reason={stop_reason}, events={sorted(seen_types)})")
        return text

    async def _antigravity(self, m, p, system, prompt, max_tokens):
        try:
            from google.antigravity import Agent, LocalAgentConfig
        except ImportError as e:
            raise ConfigError("google-antigravity が未導入です: pip install google-antigravity") from e
        api_key = self._key(p, required=True)
        kwargs: dict = {
            "system_instructions": system,
            "api_key": api_key,
        }
        if m.get("model"):
            kwargs["model"] = m["model"]
        if m.get("workspaces"):
            kwargs["workspaces"] = m["workspaces"]
        cfg = LocalAgentConfig(**kwargs)
        async with Agent(cfg) as agent:
            resp = await agent.chat(prompt)
            chunks: list[str] = []
            async for tok in resp:
                chunks.append(tok)
            return "".join(chunks)

    @staticmethod
    def _resolve_codex_bin(p: dict) -> str:
        configured = p.get("command")
        if configured:
            found = shutil.which(configured) or (configured if Path(configured).is_file() else None)
            if found:
                return found
            raise ConfigError(f"指定された Codex CLI が見つかりません: {configured}")
        found = shutil.which("codex")
        if found:
            return found
        local_app_data = os.getenv("LOCALAPPDATA")
        if local_app_data:
            link = Path(local_app_data) / "Microsoft" / "WinGet" / "Links" / "codex.exe"
            if link.is_file():
                return str(link)
            pkg_root = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
            if pkg_root.is_dir():
                for candidate in sorted(pkg_root.glob("OpenAI.Codex_*/codex-*.exe")):
                    if "windows-msvc" in candidate.name.lower() or candidate.name.lower() == "codex.exe":
                        return str(candidate)
        raise ConfigError("Codex CLI が見つかりません。`winget install OpenAI.Codex` で導入してください。")

    async def _codex(self, m, p, system, prompt, max_tokens):
        exe = self._resolve_codex_bin(p)
        combined = (
            f"[System Instructions]\n{system.strip()}\n\n[User Prompt]\n{prompt}"
            if system and system.strip()
            else prompt
        )
        timeout_sec = int(p.get("timeout_sec", 600))
        sandbox = p.get("sandbox", "read-only")
        env = os.environ.copy()
        if not p.get("use_api_key", False):
            env.pop("OPENAI_API_KEY", None)

        with tempfile.TemporaryDirectory(prefix="codex_out_") as tmpdir:
            out_path = Path(tmpdir) / "last_message.txt"
            cmd = [
                exe,
                "exec",
                "--sandbox",
                sandbox,
                "--skip-git-repo-check",
                "--ephemeral",
                "--color",
                "never",
                "--output-last-message",
                str(out_path),
            ]
            if m.get("model"):
                cmd.extend(["--model", str(m["model"])])
            for extra_arg in p.get("extra_args", []):
                cmd.append(str(extra_arg))
            cmd.append("-")

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            try:
                stdout, stderr = await asyncio.wait_for(
                    proc.communicate(combined.encode("utf-8")),
                    timeout=timeout_sec,
                )
            except asyncio.TimeoutError as e:
                proc.kill()
                await proc.communicate()
                raise LLMError(f"Codex CLI タイムアウト ({timeout_sec}s)") from e

            err_text = stderr.decode("utf-8", errors="replace").strip()
            out_text = stdout.decode("utf-8", errors="replace").strip()
            if proc.returncode != 0:
                lower = f"{err_text}\n{out_text}".lower()
                if any(tok in lower for tok in ("login", "logged in", "unauthorized", "authentication", "sign in")):
                    raise ConfigError(f"Codex CLI が未ログインです。`codex login` を実行してください: {err_text[:400]}")
                raise LLMError(f"Codex CLI exit {proc.returncode}: {(err_text or out_text)[:500]}")

            if out_path.is_file():
                text = out_path.read_text(encoding="utf-8").strip()
                if text:
                    return text
            return out_text

    async def _mock(self, m, p, system, prompt, max_tokens):
        from .mock import respond
        await asyncio.sleep(0.05)
        return respond(system, prompt)

    # ------------------------------------------------------------------ images
    async def image(self, provider: str, model: str, prompt: str) -> bytes:
        """Generate a PNG. provider: 'openai' or 'gemini' (names in providers config)."""
        if self.calls >= self.max_calls:
            raise BudgetExceeded("LLM呼び出し上限に達しました")
        self.calls += 1
        p = self.provider_conf(provider)
        if p["type"] == "openai":
            base = p.get("base_url", "https://api.openai.com/v1").rstrip("/")
            r = await self.http.post(
                f"{base}/images/generations",
                headers={"Authorization": f"Bearer {self._key(p)}"},
                json={"model": model, "prompt": prompt, "size": "1024x1024", "background": "transparent", "n": 1},
            )
            r.raise_for_status()
            return base64.b64decode(r.json()["data"][0]["b64_json"])
        if p["type"] == "gemini":
            base = p.get("base_url", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
            r = await self.http.post(
                f"{base}/models/{model}:generateContent",
                headers={"x-goog-api-key": self._key(p)},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseModalities": ["IMAGE", "TEXT"]},
                },
            )
            r.raise_for_status()
            for part in r.json()["candidates"][0]["content"]["parts"]:
                inline = part.get("inlineData") or part.get("inline_data")
                if inline:
                    return base64.b64decode(inline["data"])
            raise LLMError("Gemini: 画像が返りませんでした")
        raise ConfigError(f"画像生成未対応の provider: {provider}")
