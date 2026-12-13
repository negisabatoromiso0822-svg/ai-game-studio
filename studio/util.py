from __future__ import annotations

import json
import re
import unicodedata
from pathlib import PurePosixPath

FENCE_RE = re.compile(r"```(?:json|JSON)?[ \t]*\r?\n(.*?)```", re.S)
FILE_RE = re.compile(r"^<<<FILE[ \t]+(.+?)[ \t]*>>>[ \t]*\r?\n(.*?)^<<<END>>>", re.S | re.M)


def extract_json(text: str):
    """Return the last fenced JSON block, or the first decodable JSON object/array."""
    for block in reversed(FENCE_RE.findall(text)):
        try:
            return json.loads(block)
        except json.JSONDecodeError:
            pass
    dec = json.JSONDecoder()
    for i, c in enumerate(text):
        if c in "{[":
            try:
                obj, _ = dec.raw_decode(text[i:])
                if isinstance(obj, (dict, list)):
                    return obj
            except json.JSONDecodeError:
                continue
    raise ValueError("JSONが見つかりません")


def strip_json_blocks(text: str) -> str:
    return FENCE_RE.sub("", text).strip()


def parse_files(text: str) -> dict[str, str]:
    files: dict[str, str] = {}
    for path, body in FILE_RE.findall(text):
        body = body.rstrip("\n")
        # tolerate models that wrap file bodies in ``` fences
        m = re.match(r"^```[\w.+-]*\r?\n(.*)\r?\n```$", body, re.S)
        if m:
            body = m.group(1)
        rel = safe_rel(path.strip().strip("'\""))
        if rel:
            files[rel] = body + "\n"
    return files


def safe_rel(path: str) -> str | None:
    p = PurePosixPath(path.replace("\\", "/"))
    if p.is_absolute() or any(part in ("..", ".git", ".studio") for part in p.parts) or not p.parts:
        return None
    return str(p)


def summary_line(text: str) -> str:
    m = re.search(r"SUMMARY:\s*(.+(?:\n(?!<<<).+){0,2})", text)
    return m.group(1).strip() if m else ""


def chunk(text: str, size: int = 1900) -> list[str]:
    out, buf = [], ""
    for line in text.splitlines(keepends=True):
        while len(line) > size:
            if buf:
                out.append(buf)
                buf = ""
            out.append(line[:size])
            line = line[size:]
        if len(buf) + len(line) > size:
            out.append(buf)
            buf = ""
        buf += line
    if buf:
        out.append(buf)
    return out


def slugify(s: str, fallback: str = "game") -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s).strip("-").lower()
    return s[:40] or fallback


def clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + f"\n...(省略 {len(text) - n} 文字)"
