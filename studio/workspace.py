"""Game project directory + git operations."""
from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

from .util import clip, safe_rel

log = logging.getLogger("studio.ws")

TEXT_EXT = {".html", ".js", ".mjs", ".css", ".json", ".md", ".txt", ".cs", ".asmdef", ".uxml", ".uss", ".rsp"}
GITIGNORE = ".studio/\nnode_modules/\n.DS_Store\n"


class Workspace:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".studio").mkdir(exist_ok=True)

    @property
    def meta(self) -> Path:
        return self.root / ".studio"

    # ------------------------------------------------------------------ files
    def write_files(self, files: dict[str, str | bytes], allow_prefix: str | None = None) -> list[str]:
        written = []
        for rel, content in files.items():
            rel = safe_rel(rel)
            if not rel or (allow_prefix and not rel.startswith(allow_prefix)):
                log.warning("skip unsafe path %s", rel)
                continue
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                p.write_bytes(content)
            else:
                p.write_text(content, encoding="utf-8")
            written.append(rel)
        return written

    def list_files(self) -> list[str]:
        out = []
        for p in sorted(self.root.rglob("*")):
            rel = p.relative_to(self.root)
            if p.is_file() and not any(x in (".git", ".studio", "node_modules") for x in rel.parts):
                out.append(rel.as_posix())
        return out

    def assets(self) -> list[str]:
        return [f for f in self.list_files() if f.startswith("assets/")]

    def snapshot(self, max_chars: int = 80000) -> str:
        parts, total = [], 0
        for rel in self.list_files():
            if Path(rel).suffix.lower() not in TEXT_EXT or rel in ("GDD.md",):
                continue
            body = (self.root / rel).read_text(encoding="utf-8", errors="replace")
            block = f"<<<FILE {rel}>>>\n{body.rstrip()}\n<<<END>>>\n"
            if total + len(block) > max_chars:
                parts.append(f"(以降のファイルは長さ制限のため省略: {rel} ...)")
                break
            parts.append(block)
            total += len(block)
        return "\n".join(parts) or "(まだコードはありません)"

    # ------------------------------------------------------------------ git
    def git(self, *args: str, check: bool = False) -> str:
        r = subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True)
        if check and r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr}")
        return r.stdout

    def init_git(self):
        if not (self.root / ".git").exists():
            self.git("init", "-b", "main", check=True)
        gi = self.root / ".gitignore"
        if not gi.exists():
            gi.write_text(GITIGNORE)

    def staged_diff(self, max_chars: int = 40000) -> str:
        self.git("add", "-A")
        return clip(self.git("diff", "--cached", "--stat") + "\n" + self.git("diff", "--cached"), max_chars)

    def commit(self, message: str, author: str) -> bool:
        self.git("add", "-A")
        if not self.git("status", "--porcelain").strip():
            return False
        self.git(
            "-c", f"user.name={author}",
            "-c", "user.email=ai-studio@users.noreply.github.com",
            "commit", "-q", "-m", message, check=True,
        )
        return True

    def discard(self):
        """Drop uncommitted changes so the game stays in its last good state."""
        self.git("reset", "-q", "--hard", "HEAD")
        self.git("clean", "-fdq")

    def is_clean(self) -> bool:
        """Return True if git working tree has no uncommitted changes (excluding .studio/)."""
        out = self.git("status", "--porcelain")
        for line in out.splitlines():
            path = line[3:].strip()
            if path and not path.startswith(".studio/"):
                return False
        return True

    def current_branch(self) -> str:
        return self.git("rev-parse", "--abbrev-ref", "HEAD").strip()

    def ensure_work_branch(self, branch_name: str) -> str:
        """Switch to or create a dedicated AI branch without touching main/master."""
        cur = self.current_branch()
        if cur == branch_name:
            return cur
        existing = self.git("branch", "--list", branch_name).strip()
        if existing:
            self.git("checkout", "-q", branch_name, check=True)
        else:
            self.git("checkout", "-q", "-b", branch_name, check=True)
        return branch_name

    @classmethod
    def create_worktree(cls, source_repo: Path, worktree_dir: Path, branch_name: str) -> "Workspace":
        """Create an isolated git worktree from source_repo so humans can keep editing safely."""
        source_repo = Path(source_repo).resolve()
        worktree_dir = Path(worktree_dir).resolve()
        worktree_dir.parent.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(
            ["git", "worktree", "add", "-b", branch_name, str(worktree_dir), "HEAD"],
            cwd=source_repo, capture_output=True, text=True,
        )
        if r.returncode != 0:
            raise RuntimeError(f"git worktree add failed: {r.stderr.strip()}")
        return cls(worktree_dir)

    def create_draft_pr(self, title: str, body: str, base: str | None = None) -> str:
        """Push current branch and create a GitHub Draft PR if gh CLI & remote are configured."""
        remotes = self.git("remote").split()
        if "origin" not in remotes:
            return "origin リモート未設定のため Draft PR をスキップしました"
        branch = self.current_branch()
        push_r = subprocess.run(
            ["git", "push", "-u", "origin", branch],
            cwd=self.root, capture_output=True, text=True,
        )
        if push_r.returncode != 0:
            return f"ブランチ push 失敗: {push_r.stderr.strip()[:300]}"
        if not shutil.which("gh"):
            return f"ブランチ {branch} を push しました（gh CLI 未導入のため Draft PR は未作成）"
        cmd = ["gh", "pr", "create", "--draft", "--title", title[:120], "--body", body[:4000]]
        if base:
            cmd.extend(["--base", base])
        pr_r = subprocess.run(cmd, cwd=self.root, capture_output=True, text=True)
        if pr_r.returncode != 0:
            return f"ブランチ {branch} を push しました（Draft PR 作成スキップ: {pr_r.stderr.strip()[:250]}）"
        return f"Draft PR を作成しました: {pr_r.stdout.strip()}"

    def push(self, gh_cfg: dict, slug: str) -> str:
        """Push to GitHub. Returns a status message."""
        remotes = self.git("remote").split()
        owner = (gh_cfg or {}).get("owner")
        try:
            if "origin" not in remotes:
                if not owner:
                    return "GitHub未設定のためローカルにのみ保存しました"
                if not shutil.which("gh"):
                    return "gh CLI が無いため push をスキップしました"
                vis = "--private" if gh_cfg.get("private", True) else "--public"
                r = subprocess.run(
                    ["gh", "repo", "create", f"{owner}/{slug}", vis, "--source", ".", "--remote", "origin", "--push"],
                    cwd=self.root, capture_output=True, text=True,
                )
                if r.returncode != 0:
                    return f"リポジトリ作成に失敗: {r.stderr.strip()[:300]}"
                if gh_cfg.get("pages"):
                    subprocess.run(
                        ["gh", "api", f"repos/{owner}/{slug}/pages", "-X", "POST",
                         "-f", "source[branch]=main", "-f", "source[path]=/"],
                        cwd=self.root, capture_output=True, text=True,
                    )
                return f"https://github.com/{owner}/{slug} を作成して push しました"
            r = subprocess.run(["git", "push", "-q", "origin", "HEAD"], cwd=self.root, capture_output=True, text=True)
            return "push しました" if r.returncode == 0 else f"push 失敗: {r.stderr.strip()[:300]}"
        except Exception as e:  # noqa: BLE001
            return f"push エラー: {e}"
