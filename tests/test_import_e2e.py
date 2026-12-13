"""End-to-end tests for importing existing projects (Unity worktree / non-git folder / resume)."""
from __future__ import annotations

import asyncio
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from studio.context_selector import detect_project_type
from studio.llm import LLMClient
from studio.pipeline import Studio
from studio.ui import ConsoleUI
from studio.workspace import Workspace


def _mock_cfg() -> dict:
    return {
        "providers": {"mock": {"type": "mock"}},
        "models": {"mock": {"provider": "mock", "model": "mock"}},
        "roles": {
            "director": "mock",
            "planner": "mock",
            "programmer": "mock",
            "reviewer": "mock",
            "tester": "mock",
            "artist": "mock",
            "sound": "mock",
        },
        "brainstorm_models": ["mock"],
        "director_candidates": ["mock"],
        "allow_mock": True,
        "browser_test": False,
        "limits": {"max_llm_calls": 100, "max_sprints": 2, "max_tasks_per_sprint": 4, "max_fix_rounds": 2},
        "unity": {"skip_unity_in_mock": True, "branch_prefix": "ai-studio"},
    }


def _git(cwd: Path, *args: str) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return r.stdout


class ImportProjectE2ETests(unittest.TestCase):
    def test_import_unity_git_repo_with_worktree_preserves_source(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "SampleUnityGame"
            (src / "Assets" / "Scripts").mkdir(parents=True)
            (src / "ProjectSettings").mkdir(parents=True)
            (src / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.6.9f1\n", encoding="utf-8")
            (src / "Assets" / "Scripts" / "Player.cs").write_text("public class Player {}\n", encoding="utf-8")
            (src / "README.md").write_text("# SampleUnityGame\n途中まで作ったアクションゲーム\n", encoding="utf-8")

            _git(src, "init", "-b", "main")
            _git(src, "add", "-A")
            _git(src, "-c", "user.name=Dev", "-c", "user.email=dev@example.com", "commit", "-m", "init")
            # Simulate human having an uncommitted WIP file in source repo
            wip = src / "WIP_NOTES.txt"
            wip.write_text("human editing in progress", encoding="utf-8")

            projects_dir = root / "projects"
            ws, note = Workspace.prepare_import(str(src), projects_dir, use_worktree=True)
            self.assertIn("worktree", note)
            self.assertEqual(detect_project_type(ws.root), "unity")
            self.assertTrue(ws.current_branch().startswith("ai-studio/"))

            cfg = _mock_cfg()
            studio = Studio(cfg, LLMClient(cfg), ConsoleUI(interactive=False), ws.root, "スモークテスト追加", project_type="unity", import_mode=True)
            asyncio.run(studio.run())

            self.assertEqual(studio.state["phase"], "done")
            self.assertTrue((ws.root / "Assets" / "Tests" / "EditMode" / "AiStudioSmokeTest.cs").exists())
            # Source repo's main branch & human WIP file remain untouched
            self.assertEqual(_git(src, "rev-parse", "--abbrev-ref", "HEAD").strip(), "main")
            self.assertEqual(wip.read_text(encoding="utf-8"), "human editing in progress")
            self.assertFalse((src / "Assets" / "Tests" / "EditMode" / "AiStudioSmokeTest.cs").exists())

            # Clean up git worktree metadata before TempDir cleanup on Windows
            subprocess.run(["git", "worktree", "remove", "--force", str(ws.root)], cwd=src, capture_output=True)

    def test_import_non_git_html5_folder_copies_safely(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "HalfBuiltHtml5"
            src.mkdir()
            (src / "index.html").write_text("<!doctype html><script src='game.js'></script>\n", encoding="utf-8")
            (src / "game.js").write_text("console.log('wip');\n", encoding="utf-8")
            (src / "README.md").write_text("# HalfBuiltHtml5\n途中まで作成\n", encoding="utf-8")

            projects_dir = root / "projects"
            ws, note = Workspace.prepare_import(str(src), projects_dir, use_worktree=True)
            self.assertIn("コピー", note)
            self.assertEqual(detect_project_type(ws.root), "html5")
            # Original folder must remain untouched (no .git created inside src)
            self.assertFalse((src / ".git").exists())

            cfg = _mock_cfg()
            studio = Studio(cfg, LLMClient(cfg), ConsoleUI(interactive=False), ws.root, "続きを実装", project_type="html5", import_mode=True)
            asyncio.run(studio.run())
            self.assertEqual(studio.state["phase"], "done")

    def test_resume_mid_sprint_from_state_json(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "resumed-unity"
            (proj / "Assets" / "Scripts").mkdir(parents=True)
            (proj / "ProjectSettings").mkdir(parents=True)
            (proj / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.6.9f1\n", encoding="utf-8")
            (proj / "Assets" / "Scripts" / "Core.cs").write_text("public class Core {}\n", encoding="utf-8")
            _git(proj, "init", "-b", "ai-studio/resume-test")
            _git(proj, "add", "-A")
            _git(proj, "-c", "user.name=Dev", "-c", "user.email=dev@example.com", "commit", "-m", "base")

            state_dir = proj / ".studio"
            state_dir.mkdir()
            state = {
                "phase": "sprint",
                "project_type": "unity",
                "theme": "途中再開テスト",
                "title": "Resumed Unity",
                "slug": "resumed-unity",
                "gdd": "既存GDD",
                "roster": _mock_cfg()["roles"],
                "scores": {},
                "sprints": [
                    {
                        "goal": "残りタスク完了",
                        "planned": True,
                        "director": "mock",
                        "tasks": [
                            {"id": "S1-T1", "role": "programmer", "title": "済タスク", "detail": "done", "status": "done"},
                            {"id": "S1-T2", "role": "programmer", "title": "残タスク", "detail": "Assets/Tests/EditMode/AiStudioSmokeTest.cs を追加", "status": "todo"},
                        ],
                    }
                ],
                "sprint": 0,
                "task_i": 1,
                "pending_feedback": [],
                "history": [],
            }
            (state_dir / "state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

            cfg = _mock_cfg()
            studio = Studio(cfg, LLMClient(cfg), ConsoleUI(interactive=False), proj)
            asyncio.run(studio.run())
            self.assertEqual(studio.state["phase"], "done")
            self.assertEqual(studio.state["sprints"][0]["tasks"][1]["status"], "done")
            self.assertTrue((proj / "Assets" / "Tests" / "EditMode" / "AiStudioSmokeTest.cs").exists())


if __name__ == "__main__":
    unittest.main()
