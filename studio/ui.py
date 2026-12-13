"""UI abstraction: the studio talks to humans only through this interface."""
from __future__ import annotations

import asyncio
from pathlib import Path


class UI:
    def __init__(self):
        self.queue: list[str] = []
        self.last_message_url: str = ""

    async def say(self, speaker: str, text: str, files: list[Path] | None = None) -> None:
        raise NotImplementedError

    async def choose(self, question: str, options: list[str], on_wait=None) -> tuple[int, str]:
        """Ask the producer to pick an option. Returns (index, free-text comment)."""
        raise NotImplementedError

    def pop_feedback(self) -> list[str]:
        q, self.queue = self.queue, []
        return q


class ConsoleUI(UI):
    def __init__(self, interactive: bool = False):
        super().__init__()
        self.interactive = interactive

    async def say(self, speaker, text, files=None):
        extra = f"  📎 {', '.join(str(f) for f in files)}" if files else ""
        print(f"\n━━ {speaker} ━━\n{text}{extra}", flush=True)

    async def choose(self, question, options, on_wait=None):
        if on_wait:
            await on_wait("")
        print(f"\n🙋 {question}")
        for i, o in enumerate(options):
            print(f"  [{i}] {o}")
        if not self.interactive:
            print("  → (自動承認) 0")
            return 0, ""
        ans = (await asyncio.to_thread(input, "番号> ")).strip()
        comment = (await asyncio.to_thread(input, "コメント(任意)> ")).strip()
        idx = int(ans) if ans.isdigit() and int(ans) < len(options) else 0
        return idx, comment
