"""Automated tests: static checks + headless-browser smoke play (Playwright, optional)."""
from __future__ import annotations

import asyncio
import functools
import http.server
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

REF_RE = re.compile(r"""(?:src|href)\s*=\s*["']([^"'#?]+)["']""")
ASSET_RE = re.compile(r"""["'`]((?:\./)?assets/[^"'`\s]+\.(?:png|jpe?g|svg|gif|wav|mp3|ogg|json))["'`]""")


@dataclass
class TestReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    console: list[str] = field(default_factory=list)
    screenshot: Path | None = None
    runtime_tested: bool = False

    @property
    def ok(self) -> bool:
        return not self.errors

    def summary(self) -> str:
        lines = [f"結果: {'✅ PASS' if self.ok else '❌ FAIL'}（ブラウザ実行テスト: {'実施' if self.runtime_tested else '未実施'}）"]
        lines += [f"- ERROR: {e}" for e in self.errors[:25]]
        lines += [f"- WARN: {w}" for w in self.warnings[:15]]
        if self.console:
            lines.append("コンソールログ(抜粋):")
            lines += [f"  {c}" for c in self.console[:20]]
        return "\n".join(lines)


def _static(root: Path, rep: TestReport):
    index = root / "index.html"
    if not index.exists():
        rep.errors.append("index.html がありません")
        return
    html = index.read_text(encoding="utf-8", errors="replace")
    for ref in REF_RE.findall(html):
        if re.match(r"^(https?:)?//|^data:|^mailto:", ref):
            continue
        if not (root / ref.lstrip("./")).exists():
            rep.errors.append(f"index.html が参照する {ref} が存在しません")
    node = shutil.which("node")
    for js in sorted(root.rglob("*.js")):
        if any(p in (".git", "node_modules") for p in js.parts):
            continue
        rel = js.relative_to(root).as_posix()
        src = js.read_text(encoding="utf-8", errors="replace")
        for a in ASSET_RE.findall(src):
            if not (root / a.removeprefix("./")).exists():
                rep.errors.append(f"{rel} が参照するアセット {a} が存在しません")
        if node:
            r = subprocess.run([node, "--check", str(js)], capture_output=True, text=True)
            if r.returncode != 0:
                rep.errors.append(f"構文エラー {rel}: {r.stderr.strip()[-600:]}")
    if not node:
        rep.warnings.append("node が無いため JS 構文チェックをスキップ")


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


async def _runtime(root: Path, out_dir: Path, rep: TestReport, seconds: float):
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        rep.warnings.append("playwright 未導入のためブラウザ実行テストをスキップ")
        return
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(QuietHandler, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
            page = await browser.new_page(viewport={"width": 960, "height": 720})

            def on_console(msg):
                rep.console.append(f"[{msg.type}] {msg.text[:300]}")
                if msg.type == "error" and "favicon" not in msg.text:
                    rep.errors.append(f"console.error: {msg.text[:400]}")

            page.on("console", on_console)
            page.on("pageerror", lambda e: rep.errors.append(f"未捕捉の例外: {str(e)[:500]}"))
            page.on(
                "requestfailed",
                lambda r: rep.errors.append(f"読込失敗: {r.url}")
                if "127.0.0.1" in r.url and "favicon" not in r.url
                else rep.warnings.append(f"外部読込失敗: {r.url}"),
            )
            await page.goto(url, wait_until="load", timeout=30000)
            await page.wait_for_timeout(1500)
            # crude "monkey play": click and press common keys to exercise input handlers
            await page.mouse.click(480, 360)
            for key in [
                "Enter", "Space", "ArrowRight", "ArrowRight", "ArrowUp", "ArrowLeft", "ArrowDown",
                "KeyZ", "KeyX", "KeyW", "KeyA", "KeyS", "KeyD", "Space",
            ]:
                await page.keyboard.down(key)
                await page.wait_for_timeout(120)
                await page.keyboard.up(key)
            await page.wait_for_timeout(int(seconds * 1000))
            out_dir.mkdir(parents=True, exist_ok=True)
            shot = out_dir / "screenshot.png"
            await page.screenshot(path=str(shot))
            rep.screenshot = shot
            rep.runtime_tested = True
            await browser.close()
    except Exception as e:  # noqa: BLE001
        rep.warnings.append(f"ブラウザ実行テストを実施できませんでした: {str(e).splitlines()[0][:300]}")
    finally:
        server.shutdown()


async def run_tests(root: Path, out_dir: Path, play_seconds: float = 3.0, runtime: bool = True) -> TestReport:
    rep = TestReport()
    await asyncio.to_thread(_static, root, rep)
    if runtime and rep.ok:
        await _runtime(root, out_dir, rep, play_seconds)
    rep.errors = list(dict.fromkeys(rep.errors))
    return rep
