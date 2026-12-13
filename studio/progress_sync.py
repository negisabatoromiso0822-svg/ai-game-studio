"""Minimal progress sync for a single progress.json file in an approved private GitHub repo.

Default OFF (enabled: false). Records ONLY 5 fields for matched projects and ONLY for
status in {"done", "error", "waiting_approval"}:
  - updated_at (ISO 8601 timestamp)
  - task_id    (short task/phase identifier)
  - status     ("done" | "error" | "waiting_approval")
  - summary    (short sanitized 1-line summary; never full chat, secrets, or raw logs)
  - source_url (Discord message jump_url only)
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import logging
import os
import re
from pathlib import Path

import httpx

log = logging.getLogger("studio.progress_sync")

ALLOWED_STATUSES = {"done", "error", "waiting_approval"}
DEFAULT_MATCH_KEYWORDS = ("ロイヤルジュエル学園", "royaljewelacademy", "royal-jewel")

# Patterns that must never leak into progress.json
_FENCE_RE = re.compile(r"```.*?```", re.S)
_SECRET_RE = re.compile(
    r"(?:"
    r"sk-(?:ant-|proj-)?[A-Za-z0-9_-]{12,}"
    r"|AIza[0-9A-Za-z_-]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|[A-Za-z0-9_-]{24,}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{25,}"
    r"|Bearer\s+[A-Za-z0-9._-]{16,}"
    r")",
    re.I,
)
_DISCORD_URL_RE = re.compile(
    r"^https://(?:(?:ptb|canary)\.)?discord\.com/channels/\d+/\d+/\d+$"
)


def sanitize_summary(text: str, max_len: int = 120) -> str:
    """Keep only a short single-line summary, stripping code blocks, raw logs, and secret-like tokens."""
    if not text:
        return ""
    cleaned = _FENCE_RE.sub(" ", str(text))
    # Use only the first non-empty line to prevent raw logs / stack traces / full chat
    first_line = ""
    for line in cleaned.splitlines():
        s = line.strip()
        if s:
            first_line = s
            break
    first_line = _SECRET_RE.sub("[REDACTED]", first_line)
    first_line = re.sub(r"\s+", " ", first_line).strip()
    if len(first_line) > max_len:
        return first_line[: max_len - 1].rstrip() + "…"
    return first_line


def sanitize_source_url(url: str) -> str:
    """Allow only clean Discord message jump URLs (strip query/fragment)."""
    if not url:
        return ""
    base = str(url).strip().split("?", 1)[0].split("#", 1)[0]
    return base if _DISCORD_URL_RE.match(base) else ""


def build_entry(
    task_id: str,
    status: str,
    summary: str,
    source_url: str = "",
    now: dt.datetime | None = None,
) -> dict[str, str]:
    """Construct a strict 5-field progress record."""
    if status not in ALLOWED_STATUSES:
        raise ValueError(f"Unsupported progress status: {status}")
    ts = (now or dt.datetime.now().astimezone()).isoformat(timespec="seconds")
    tid = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(task_id or "TASK").strip())[:40] or "TASK"
    return {
        "updated_at": ts,
        "task_id": tid,
        "status": status,
        "summary": sanitize_summary(summary),
        "source_url": sanitize_source_url(source_url),
    }


def merge_progress_doc(existing: dict | None, entry: dict[str, str], max_items: int = 50) -> dict:
    """Merge a new 5-field entry into progress.json structure."""
    items: list[dict[str, str]] = []
    if isinstance(existing, dict) and isinstance(existing.get("items"), list):
        for it in existing["items"]:
            if isinstance(it, dict) and it.get("status") in ALLOWED_STATUSES:
                items.append({
                    "updated_at": str(it.get("updated_at", "")),
                    "task_id": str(it.get("task_id", "")),
                    "status": str(it.get("status", "")),
                    "summary": sanitize_summary(str(it.get("summary", ""))),
                    "source_url": sanitize_source_url(str(it.get("source_url", ""))),
                })
    items.append(entry)
    items = items[-max(1, int(max_items)):]
    return {
        "latest": entry,
        "items": items,
    }


class ProgressSync:
    def __init__(self, cfg: dict | None = None):
        scfg = (cfg or {}).get("progress_sync") or {}
        env_enabled = os.getenv("PROGRESS_SYNC_ENABLED", "").strip().lower()
        if env_enabled in ("1", "true", "yes", "on"):
            self.enabled = True
        elif env_enabled in ("0", "false", "no", "off"):
            self.enabled = False
        else:
            self.enabled = bool(scfg.get("enabled", False))
        self.github_repo: str = (
            str(scfg.get("github_repo", "")).strip()
            or os.getenv("PROGRESS_GITHUB_REPO", "").strip()
        )
        self.branch: str = str(scfg.get("branch", "main")).strip() or "main"
        self.file_path: str = str(scfg.get("file_path", "progress.json")).strip().lstrip("/") or "progress.json"
        self.token_env: str = str(scfg.get("token_env", "PROGRESS_GITHUB_TOKEN")).strip() or "PROGRESS_GITHUB_TOKEN"
        self.max_items: int = int(scfg.get("max_items", 50))
        self.local_output_path: str = str(scfg.get("local_output_path", "")).strip()
        kws = scfg.get("project_match")
        self.project_match: list[str] = (
            [str(k).lower() for k in kws if str(k).strip()]
            if isinstance(kws, list) and kws
            else [k.lower() for k in DEFAULT_MATCH_KEYWORDS]
        )

    def matches_project(self, *labels: str) -> bool:
        haystack = " ".join(str(x or "") for x in labels).lower()
        return any(kw in haystack for kw in self.project_match)

    async def record(
        self,
        *,
        project_labels: list[str],
        task_id: str,
        status: str,
        summary: str,
        source_url: str = "",
        now: dt.datetime | None = None,
    ) -> dict | None:
        """Record a progress event if enabled, project matches, and status is allowed.

        Returns the written entry dict if recorded, else None.
        Never raises to avoid disrupting the main studio workflow.
        """
        if not self.enabled:
            return None
        if status not in ALLOWED_STATUSES:
            return None
        if not self.matches_project(*project_labels):
            return None

        entry = build_entry(task_id=task_id, status=status, summary=summary, source_url=source_url, now=now)
        try:
            if self.local_output_path:
                self._write_local(Path(self.local_output_path), entry)
                return entry
            if not self.github_repo:
                log.warning("progress_sync enabled but github_repo is empty; skipping")
                return None
            token = os.getenv(self.token_env)
            if not token:
                log.warning("progress_sync enabled but env %s is not set; skipping", self.token_env)
                return None
            await self._update_github_file(token, entry)
            return entry
        except Exception as e:  # noqa: BLE001
            log.warning("progress_sync failed (ignored): %s", e)
            return None

    def _write_local(self, path: Path, entry: dict[str, str]) -> dict:
        existing = None
        if path.exists():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                existing = None
        doc = merge_progress_doc(existing, entry, max_items=self.max_items)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return doc

    async def _update_github_file(self, token: str, entry: dict[str, str]) -> None:
        api_url = f"https://api.github.com/repos/{self.github_repo}/contents/{self.file_path}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        async with httpx.AsyncClient(timeout=httpx.Timeout(20)) as client:
            sha: str | None = None
            existing: dict | None = None
            get_r = await client.get(api_url, headers=headers, params={"ref": self.branch})
            if get_r.status_code == 200:
                payload = get_r.json()
                sha = payload.get("sha")
                raw_b64 = payload.get("content", "")
                if raw_b64:
                    try:
                        existing = json.loads(base64.b64decode(raw_b64).decode("utf-8"))
                    except Exception:  # noqa: BLE001
                        existing = None
            elif get_r.status_code != 404:
                get_r.raise_for_status()

            doc = merge_progress_doc(existing, entry, max_items=self.max_items)
            content_bytes = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            body: dict = {
                "message": f"progress: [{entry['status']}] {entry['task_id']}",
                "content": base64.b64encode(content_bytes).decode("ascii"),
                "branch": self.branch,
            }
            if sha:
                body["sha"] = sha
            put_r = await client.put(api_url, headers=headers, json=body)
            put_r.raise_for_status()
