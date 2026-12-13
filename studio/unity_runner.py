"""Windows Unity 6.x batch-mode runner with timeout, lock detection, and log parsing.

Supports the 3-stage verification pipeline from docs/UNITY6_DESIGN.md:
  1. compile_check()  : batchmode -nographics -quit, verify 0 CSxxxx errors
  2. run_tests()      : -runTests (EditMode / PlayMode) + NUnit XML parsing
  3. execute_method() : -executeMethod (e.g. smoke test + screenshot capture)
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("studio.unity")

# C# compiler error pattern: Assets/Scripts/Foo.cs(12,34): error CS1002: ; expected
CS_ERROR_RE = re.compile(r"(?:^|\s)([^\r\n]*?\(\d+,\d+\):\s*error\s+CS\d+:[^\r\n]+)")
# Generic Unity/C# exception line
EXCEPTION_RE = re.compile(
    r"^(?:[\w.]+Exception|AssertionException|UnityException|MissingReferenceException|"
    r"NullReferenceException|InvalidOperationException|ArgumentException|IndexOutOfRangeException|"
    r"KeyNotFoundException|FormatException|FileNotFoundException|IOException):\s*.*$"
)
# Stack trace frame lines following an exception
STACK_LINE_RE = re.compile(r"^\s*(?:at\s+|[\w.<>]+\(.*?\)\s*\(at\s+|UnityEngine\.|System\.)")
# Explicit Unity fatal / script compile failure markers
FATAL_MARKERS = (
    "Scripts have compiler errors.",
    "Compilation failed:",
    "Aborting batchmode due to failure:",
    "Error building Player",
)
# ProjectVersion.txt parser
EDITOR_VER_RE = re.compile(r"^m_EditorVersion:\s*(\S+)", re.M)

DEFAULT_HUB_ROOTS = (
    Path(r"C:\Program Files\Unity\Hub\Editor"),
    Path(r"C:\Program Files (x86)\Unity\Hub\Editor"),
)


@dataclass
class UnityReport:
    stage: str = "compile"
    returncode: int = 0
    timed_out: bool = False
    is_busy: bool = False
    duration_sec: float = 0.0
    compile_errors: list[str] = field(default_factory=list)
    exceptions: list[str] = field(default_factory=list)
    test_failures: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    tests_total: int = 0
    tests_passed: int = 0
    tests_failed: int = 0
    tests_skipped: int = 0
    screenshot: Path | None = None
    log_path: Path | None = None
    results_xml: Path | None = None

    @property
    def ok(self) -> bool:
        if self.timed_out or self.is_busy:
            return False
        if self.compile_errors or self.exceptions or self.test_failures:
            return False
        if self.tests_failed > 0:
            return False
        return self.returncode == 0

    def summary(self) -> str:
        status = "✅ PASS" if self.ok else "❌ FAIL"
        header = f"結果: {status}（Unity {self.stage} / {self.duration_sec:.1f}s / exit={self.returncode}）"
        lines = [header]
        if self.is_busy:
            lines.append("- ERROR: 別のUnityプロセスがこのプロジェクトを開いているため停止しました（人間が編集中の可能性があります）")
        if self.timed_out:
            lines.append(f"- ERROR: タイムアウト（{self.duration_sec:.0f}秒）により Unity.exe を強制終了しました")
        if self.tests_total > 0:
            lines.append(
                f"- テスト集計: total={self.tests_total}, passed={self.tests_passed}, "
                f"failed={self.tests_failed}, skipped={self.tests_skipped}"
            )
        for e in self.compile_errors[:25]:
            lines.append(f"- COMPILE ERROR: {e}")
        for f in self.test_failures[:15]:
            lines.append(f"- TEST FAIL: {f}")
        for ex in self.exceptions[:15]:
            lines.append(f"- EXCEPTION: {ex}")
        for w in self.warnings[:10]:
            lines.append(f"- WARN: {w}")
        if not self.ok and len(lines) == 1:
            lines.append(f"- ERROR: Unity が終了コード {self.returncode} で失敗しました（詳細はログを確認してください）")
        return "\n".join(lines)


# ====================================================================== Editor detection
def read_project_unity_version(project_path: Path) -> str | None:
    ver_file = project_path / "ProjectSettings" / "ProjectVersion.txt"
    if not ver_file.exists():
        return None
    text = ver_file.read_text(encoding="utf-8", errors="replace")
    m = EDITOR_VER_RE.search(text)
    return m.group(1) if m else None


def find_unity_editor(project_path: Path, configured_path: str | None = None) -> Path:
    """Resolve Unity.exe path from config, ProjectVersion.txt, or Unity Hub directory."""
    if configured_path:
        p = Path(configured_path)
        if p.exists():
            return p
        raise FileNotFoundError(f"指定された Unity.exe が見つかりません: {configured_path}")

    env_path = os.getenv("UNITY_EDITOR_PATH")
    if env_path and Path(env_path).exists():
        return Path(env_path)

    version = read_project_unity_version(project_path)
    if version:
        for root in DEFAULT_HUB_ROOTS:
            cand = root / version / "Editor" / "Unity.exe"
            if cand.exists():
                return cand

    # Fallback: pick latest installed editor under Unity Hub
    candidates: list[Path] = []
    for root in DEFAULT_HUB_ROOTS:
        if root.exists():
            for d in sorted(root.iterdir(), reverse=True):
                cand = d / "Editor" / "Unity.exe"
                if cand.exists():
                    candidates.append(cand)
    if candidates:
        return candidates[0]

    raise FileNotFoundError(
        f"Unity.exe が見つかりませんでした（要求バージョン: {version or '不明'}）。"
        "config.yaml の unity.editor_path または環境変数 UNITY_EDITOR_PATH を設定してください。"
    )


# ====================================================================== Lock & process checks
def _normalize_win_path(p: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(p))).rstrip("\\/")


def find_running_unity_pids(project_path: Path) -> list[int]:
    """Return PIDs of running Unity.exe processes whose command line references project_path."""
    target = _normalize_win_path(project_path.resolve())
    if os.name != "nt":
        return []
    ps_cmd = (
        "Get-CimInstance Win32_Process -Filter \"Name='Unity.exe'\" "
        "| Select-Object ProcessId, CommandLine "
        "| ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }"
    )
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            capture_output=True, text=True, timeout=15,
        )
    except Exception as e:  # noqa: BLE001
        log.warning("process check failed: %s", e)
        return []

    pids: list[int] = []
    for line in r.stdout.splitlines():
        if "|" not in line:
            continue
        pid_s, cmdline = line.split("|", 1)
        if not pid_s.strip().isdigit():
            continue
        norm_cmd = os.path.normcase(cmdline.replace("/", "\\"))
        if target in norm_cmd:
            pids.append(int(pid_s.strip()))
    return pids


def check_and_clean_lock(project_path: Path) -> tuple[bool, str]:
    """Check if project is busy. Clean stale Temp/UnityLockfile if no Unity.exe holds it.

    Returns (can_proceed, message).
    """
    pids = find_running_unity_pids(project_path)
    if pids:
        return False, f"実行中の Unity.exe (PID: {', '.join(map(str, pids))}) がプロジェクトを開いています"

    lockfile = project_path / "Temp" / "UnityLockfile"
    if lockfile.exists():
        try:
            lockfile.unlink()
            log.info("removed stale UnityLockfile: %s", lockfile)
            return True, "残留していた Temp/UnityLockfile を削除しました"
        except OSError as e:
            return False, f"Temp/UnityLockfile がロックされており削除できません（Unityが起動中の可能性）: {e}"
    return True, ""


def _kill_process_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, text=True)
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


# ====================================================================== Log & XML parsers
def parse_editor_log(log_text: str) -> tuple[list[str], list[str], list[str]]:
    """Extract (compile_errors, exceptions, warnings) from Unity Editor.log text."""
    compile_errors: list[str] = []
    exceptions: list[str] = []
    warnings: list[str] = []

    lines = log_text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if not line:
            i += 1
            continue

        # 1. C# compile error
        m = CS_ERROR_RE.search(line)
        if m:
            compile_errors.append(m.group(1).strip())
            i += 1
            continue

        # 2. Exception + up to 5 stack frames
        if EXCEPTION_RE.match(line):
            frames = [line]
            j = i + 1
            while j < len(lines) and len(frames) < 6:
                nxt = lines[j].strip()
                if not nxt:
                    break
                if STACK_LINE_RE.match(nxt):
                    frames.append("  " + nxt)
                    j += 1
                else:
                    break
            exceptions.append("\n".join(frames))
            i = j
            continue

        # 3. Fatal batchmode markers
        if any(marker in line for marker in FATAL_MARKERS):
            if not compile_errors:
                warnings.append(line[:300])

        i += 1

    return (
        list(dict.fromkeys(compile_errors)),
        list(dict.fromkeys(exceptions)),
        list(dict.fromkeys(warnings)),
    )


def parse_nunit_xml(xml_path: Path) -> tuple[int, int, int, int, list[str]]:
    """Parse Unity Test Runner NUnit XML. Returns (total, passed, failed, skipped, failures)."""
    if not xml_path.exists():
        return 0, 0, 0, 0, []
    try:
        tree = ET.parse(xml_path)
    except ET.ParseError as e:
        return 0, 0, 1, 0, [f"テスト結果XMLの解析に失敗: {e}"]

    root = tree.getroot()
    total = int(root.attrib.get("total", 0))
    passed = int(root.attrib.get("passed", 0))
    failed = int(root.attrib.get("failed", 0))
    skipped = int(root.attrib.get("skipped", 0))

    failures: list[str] = []
    for tc in root.iter("test-case"):
        if tc.attrib.get("result") in ("Failed", "Error"):
            name = tc.attrib.get("fullname") or tc.attrib.get("name") or "(unknown)"
            msg_el = tc.find("./failure/message")
            st_el = tc.find("./failure/stack-trace")
            msg = (msg_el.text or "").strip() if msg_el is not None else ""
            st = (st_el.text or "").strip() if st_el is not None else ""
            detail = f"{name}: {msg[:400]}"
            if st:
                first_lines = "\n".join(st.splitlines()[:4])
                detail += f"\n  {first_lines}"
            failures.append(detail)
    return total, passed, failed, skipped, failures


# ====================================================================== Runner
class UnityRunner:
    def __init__(
        self,
        project_path: Path,
        editor_path: str | None = None,
        log_dir: Path | None = None,
        compile_timeout_sec: int = 240,
        test_timeout_sec: int = 300,
    ):
        self.project_path = Path(project_path).resolve()
        self.editor_path = find_unity_editor(self.project_path, editor_path)
        self.log_dir = Path(log_dir) if log_dir else (self.project_path / ".studio" / "unity_logs")
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.compile_timeout_sec = compile_timeout_sec
        self.test_timeout_sec = test_timeout_sec

    def _run_sync(
        self,
        stage: str,
        extra_args: list[str],
        timeout_sec: int,
        nographics: bool = True,
        results_xml: Path | None = None,
        screenshot_path: Path | None = None,
    ) -> UnityReport:
        rep = UnityReport(stage=stage)

        can_run, lock_msg = check_and_clean_lock(self.project_path)
        if not can_run:
            rep.is_busy = True
            rep.returncode = -2
            rep.warnings.append(lock_msg)
            return rep
        if lock_msg:
            rep.warnings.append(lock_msg)

        ts = time.strftime("%Y%m%d-%H%M%S")
        log_path = self.log_dir / f"{stage}_{ts}.log"
        rep.log_path = log_path
        rep.results_xml = results_xml

        cmd = [
            str(self.editor_path),
            "-batchmode",
            "-projectPath", str(self.project_path),
            "-logFile", str(log_path),
        ]
        if nographics:
            cmd.append("-nographics")
        cmd.extend(extra_args)

        log.info("launching Unity [%s]: %s", stage, " ".join(cmd))
        t0 = time.monotonic()
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            rep.returncode = proc.wait(timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            rep.timed_out = True
            rep.returncode = -1
            log.warning("Unity [%s] timed out after %ss; killing PID %d", stage, timeout_sec, proc.pid)
            _kill_process_tree(proc.pid)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        rep.duration_sec = time.monotonic() - t0

        if log_path.exists():
            log_text = log_path.read_text(encoding="utf-8", errors="replace")
            c_err, excs, warns = parse_editor_log(log_text)
            rep.compile_errors.extend(c_err)
            rep.exceptions.extend(excs)
            rep.warnings.extend(warns)
        else:
            rep.warnings.append(f"Editor.log が生成されませんでした: {log_path}")

        if results_xml and results_xml.exists():
            total, passed, failed, skipped, failures = parse_nunit_xml(results_xml)
            rep.tests_total = total
            rep.tests_passed = passed
            rep.tests_failed = failed
            rep.tests_skipped = skipped
            rep.test_failures.extend(failures)

        if screenshot_path and screenshot_path.exists():
            rep.screenshot = screenshot_path

        return rep

    async def compile_check(self, timeout_sec: int | None = None) -> UnityReport:
        """Stage 1: Launch batchmode and quit immediately to verify 0 compile errors."""
        return await asyncio.to_thread(
            self._run_sync,
            "compile",
            ["-quit"],
            timeout_sec or self.compile_timeout_sec,
            True,
        )

    async def run_tests(
        self,
        platform: str = "EditMode",
        test_filter: str | None = None,
        timeout_sec: int | None = None,
        nographics: bool = True,
        screenshot_path: Path | None = None,
    ) -> UnityReport:
        """Stage 2/3: Run Unity Test Framework (EditMode or PlayMode)."""
        ts = time.strftime("%Y%m%d-%H%M%S")
        xml_path = self.log_dir / f"results_{platform}_{ts}.xml"
        args = [
            "-runTests",
            "-testPlatform", platform,
            "-testResults", str(xml_path),
        ]
        if test_filter:
            args.extend(["-testFilter", test_filter])
        return await asyncio.to_thread(
            self._run_sync,
            f"test_{platform}",
            args,
            timeout_sec or self.test_timeout_sec,
            nographics,
            xml_path,
            screenshot_path,
        )

    async def execute_method(
        self,
        method_name: str,
        extra_args: list[str] | None = None,
        timeout_sec: int | None = None,
        nographics: bool = False,
        screenshot_path: Path | None = None,
    ) -> UnityReport:
        """Run a custom static C# method via -executeMethod (e.g. smoke test + screenshot)."""
        args = ["-quit", "-executeMethod", method_name]
        if extra_args:
            args.extend(extra_args)
        return await asyncio.to_thread(
            self._run_sync,
            "exec",
            args,
            timeout_sec or self.test_timeout_sec,
            nographics,
            None,
            screenshot_path,
        )
