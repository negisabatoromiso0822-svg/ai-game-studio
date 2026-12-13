"""Smart file & context selector for Unity C# projects.

Large Unity projects contain many generated/asset/third-party files that should not be sent
to LLMs. This module builds:
  1. A lightweight project index (Unity version, directory tree, C# files + declared types).
  2. A task-relevant code snapshot ranked by filename, symbol, and keyword matches.
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .unity_runner import read_project_unity_version

SKIP_DIRS = {
    ".git", ".studio", ".vs", ".idea", "Library", "Temp", "Obj", "obj",
    "Build", "Builds", "Logs", "UserSettings", "Packages", "ProjectSettings",
    "node_modules", "TextMesh Pro", "TutorialInfo", "_Recovery", "UiCaptures",
    "scratch", "tools",
}

CODE_EXTS = {".cs", ".asmdef", ".uxml", ".uss", ".rsp"}
TYPE_DECL_RE = re.compile(
    r"^\s*(?:public|internal|private|protected)?\s*(?:static|abstract|sealed|partial)?\s*"
    r"(?:class|struct|interface|enum|record)\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.M,
)
TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}|[\u3040-\u30ff\u4e00-\u9fff]{2,}")


@dataclass
class SourceEntry:
    rel_path: str
    size: int
    symbols: list[str]


def is_unity_project(root: Path) -> bool:
    return (root / "Assets").is_dir() and (root / "ProjectSettings").is_dir()


def detect_project_type(root: Path) -> str:
    """Detect whether an imported project is 'unity' or 'html5'."""
    if is_unity_project(root):
        return "unity"
    return "html5"


def _recent_git_log(root: Path, count: int = 12) -> str:
    try:
        r = subprocess.run(
            ["git", "log", f"-n{count}", "--oneline"],
            cwd=root, capture_output=True, text=True, timeout=10,
        )
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except Exception:  # noqa: BLE001
        pass
    return ""


def _read_doc_excerpts(root: Path, max_each: int = 2000) -> str:
    sections: list[str] = []
    doc_paths: list[Path] = [
        root / "README.md",
        root / "GDD.md",
        root / "docs" / "PROGRESS.md",
        root / "docs" / "DECISIONS.md",
    ]
    rules_dir = root / ".agents" / "rules"
    if rules_dir.is_dir():
        doc_paths.extend(sorted(rules_dir.glob("*.md")))

    for p in doc_paths:
        if p.is_file():
            body = p.read_text(encoding="utf-8", errors="replace").strip()
            if body:
                if len(body) > max_each:
                    body = body[:max_each] + f"\n...(省略 {len(body) - max_each} 文字)"
                rel = p.relative_to(root).as_posix()
                sections.append(f"### {rel}\n{body}")
    return "\n\n".join(sections)


def scan_unity_sources(root: Path) -> list[SourceEntry]:
    """Scan Assets/ for C# and Unity code files, skipping third-party / generated folders."""
    assets_dir = root / "Assets"
    if not assets_dir.is_dir():
        return []
    entries: list[SourceEntry] = []
    for p in sorted(assets_dir.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in CODE_EXTS:
            continue
        rel = p.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        symbols = TYPE_DECL_RE.findall(text)[:12] if p.suffix.lower() == ".cs" else []
        entries.append(SourceEntry(rel_path=rel.as_posix(), size=len(text), symbols=symbols))
    return entries


def build_project_overview(root: Path, max_files: int = 120) -> str:
    """Build a concise overview of an existing project (Unity or HTML5/generic) for continuation."""
    if not is_unity_project(root):
        return build_generic_overview(root, max_files=max_files)

    ver = read_project_unity_version(root) or "不明"
    entries = scan_unity_sources(root)
    cs_entries = [e for e in entries if e.rel_path.endswith(".cs")]

    lines = [
        "プロジェクト種別: Unity (C#)",
        f"Unity Version: {ver}",
        f"プロジェクトルート: {root.name}",
        f"対象スクリプト数: {len(cs_entries)} (.cs) / 合計 {len(entries)} ファイル",
        "",
        "## スクリプト一覧（パス: 主な型定義）",
    ]
    for e in entries[:max_files]:
        sym = f"  [{', '.join(e.symbols[:5])}]" if e.symbols else ""
        lines.append(f"- {e.rel_path} ({e.size} chars){sym}")
    if len(entries) > max_files:
        lines.append(f"...(他 {len(entries) - max_files} ファイル)")

    scenes_dir = root / "Assets" / "Scenes"
    if scenes_dir.is_dir():
        scenes = sorted(p.relative_to(root).as_posix() for p in scenes_dir.rglob("*.unity"))
        if scenes:
            lines.append("\n## シーン一覧")
            lines.extend(f"- {s}" for s in scenes[:30])

    git_log = _recent_git_log(root)
    if git_log:
        lines.append("\n## 直近のコミット履歴\n" + git_log)

    docs = _read_doc_excerpts(root)
    if docs:
        lines.append("\n## 既存ドキュメント抜粋\n" + docs)

    return "\n".join(lines)


def build_generic_overview(root: Path, max_files: int = 120) -> str:
    """Build a concise overview of an existing HTML5/generic project."""
    files: list[str] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        files.append(rel.as_posix())

    lines = [
        "プロジェクト種別: HTML5 / 汎用",
        f"プロジェクトルート: {root.name}",
        f"ファイル数: {len(files)}",
        "",
        "## ファイル一覧",
    ]
    lines.extend(f"- {f}" for f in files[:max_files])
    if len(files) > max_files:
        lines.append(f"...(他 {len(files) - max_files} ファイル)")

    git_log = _recent_git_log(root)
    if git_log:
        lines.append("\n## 直近のコミット履歴\n" + git_log)

    docs = _read_doc_excerpts(root)
    if docs:
        lines.append("\n## 既存ドキュメント抜粋\n" + docs)

    return "\n".join(lines)


def _score_entry(entry: SourceEntry, query_tokens: set[str], raw_query_lower: str) -> float:
    score = 0.0
    path_lower = entry.rel_path.lower()
    stem_lower = Path(entry.rel_path).stem.lower()

    # Exact file or stem mention gets highest boost
    if path_lower in raw_query_lower or (len(stem_lower) >= 4 and stem_lower in raw_query_lower):
        score += 50.0

    # Symbol exact matches
    for sym in entry.symbols:
        sl = sym.lower()
        if len(sl) >= 3 and sl in raw_query_lower:
            score += 30.0

    # Token overlap with path parts and symbols
    path_tokens = {t.lower() for t in re.split(r"[^A-Za-z0-9]+", entry.rel_path) if len(t) >= 3}
    sym_tokens = {s.lower() for s in entry.symbols}
    for tok in query_tokens:
        if tok in path_tokens:
            score += 8.0
        if tok in sym_tokens:
            score += 12.0
        elif any(tok in pt for pt in path_tokens):
            score += 3.0

    # Mild preference for asmdef & smaller core files so context stays rich
    if entry.rel_path.endswith(".asmdef"):
        score += 5.0
    return score


def select_relevant_files(
    root: Path,
    query: str,
    max_chars: int = 80000,
    always_include: list[str] | None = None,
) -> tuple[list[str], str]:
    """Select the most relevant Unity source files for a task and format as <<<FILE>>> snapshot.

    Returns (selected_rel_paths, snapshot_text).
    """
    entries = scan_unity_sources(root)
    if not entries:
        return [], "(対象スクリプトが見つかりません)"

    raw_lower = query.lower()
    tokens = {t.lower() for t in TOKEN_RE.findall(query)}
    must = {p.replace("\\", "/") for p in (always_include or [])}

    ranked = sorted(
        entries,
        key=lambda e: (
            1 if e.rel_path in must else 0,
            _score_entry(e, tokens, raw_lower),
            -e.size,
        ),
        reverse=True,
    )

    selected: list[str] = []
    parts: list[str] = []
    total = 0
    per_file_cap = max(8000, max_chars // 2)

    for e in ranked:
        body = (root / e.rel_path).read_text(encoding="utf-8", errors="replace")
        header = f"<<<FILE {e.rel_path}>>>\n"
        footer = "\n<<<END>>>\n"
        remain = max_chars - total
        allowed = min(remain, per_file_cap)
        block = header + body.rstrip() + footer
        if len(block) > allowed:
            # High-relevance file should still be included (clipped) rather than silently dropped
            score = _score_entry(e, tokens, raw_lower)
            if (e.rel_path in must or score >= 25.0 or not selected) and allowed > 2000:
                budget = max(1000, allowed - len(header) - len(footer) - 80)
                clipped = body[:budget].rstrip() + f"\n// ...(省略 {len(body) - budget} 文字)"
                block = header + clipped + footer
            else:
                continue
        parts.append(block)
        selected.append(e.rel_path)
        total += len(block)
        if total >= max_chars * 0.92:
            break

    unselected = [e.rel_path for e in entries if e.rel_path not in set(selected)]
    if unselected:
        parts.append(
            "## その他のプロジェクト内ファイル（省略済み・必要なら指定してください）\n"
            + "\n".join(f"- {p}" for p in unselected[:60])
        )

    return selected, "\n".join(parts)
