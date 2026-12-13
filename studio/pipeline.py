"""The AI game studio workflow.

concept (all models brainstorm → director shortlists → 🙋 producer picks)
  → design (planner GDD → reviewer critique → planner revise → 🙋 approve)
  → sprints (director plans → per task: artist / sound / programmer⇄tester⇄reviewer loop → git commit)
      → sprint review (QA playtest → director retro + role reassignment → 🙋 continue?)
  → release (README, final report, push)

State is persisted to <project>/.studio/state.json after every step so a run can be resumed.
"""
from __future__ import annotations

import asyncio
import json
import logging
import traceback
from pathlib import Path

from . import prompts as P
from .assets import synth_bgm, synth_sfx
from .context_selector import build_project_overview, select_relevant_files
from .llm import BudgetExceeded, LLMClient
from .progress_sync import ProgressSync
from .tester import run_tests
from .ui import UI
from .unity_runner import UnityReport, UnityRunner
from .util import clip, extract_json, parse_files, slugify, strip_json_blocks, summary_line
from .workspace import Workspace

log = logging.getLogger("studio")
TASK_ROLES = {"programmer", "artist", "sound"}


class Studio:
    def __init__(
        self,
        cfg: dict,
        llm: LLMClient,
        ui: UI,
        project_dir: Path,
        theme: str = "",
        project_type: str = "html5",
        import_mode: bool = False,
    ):
        self.cfg, self.llm, self.ui = cfg, llm, ui
        self.ws = Workspace(project_dir)
        self.state_path = self.ws.meta / "state.json"
        self.limits = cfg.get("limits", {})
        self.progress_sync = ProgressSync(cfg)
        if self.state_path.exists():
            self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
        else:
            initial_phase = "import" if (import_mode or project_type == "unity") else "concept"
            self.state = {
                "phase": initial_phase, "project_type": project_type,
                "theme": theme, "roster": dict(cfg["roles"]), "scores": {},
                "sprint": 0, "task_i": 0, "pending_feedback": [], "history": [],
            }

    # ================================================================ helpers
    @property
    def is_unity(self) -> bool:
        return self.state.get("project_type") == "unity"

    @property
    def roster(self) -> dict:
        return self.state["roster"]

    def save(self):
        self.state_path.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")

    def speaker(self, role: str, alias: str | None = None) -> str:
        alias = alias or self.roster.get(role, "")
        return f"{P.EMOJI.get(role, '🤖')} {role.capitalize()} · {alias}" if alias else f"{P.EMOJI.get(role, '🤖')} {role}"

    async def say(self, role: str, text: str, files: list[Path] | None = None, alias: str | None = None):
        await self.ui.say(self.speaker(role, alias), text, files)

    async def system(self, text: str, files=None):
        await self.ui.say("🤖 Studio", text, files)

    async def _sync_progress(self, task_id: str, status: str, summary: str, source_url: str | None = None):
        labels = [
            self.state.get("title", ""),
            self.state.get("theme", ""),
            self.state.get("slug", ""),
            self.ws.root.name,
        ]
        url = source_url if source_url is not None else getattr(self.ui, "last_message_url", "")
        await self.progress_sync.record(
            project_labels=labels,
            task_id=task_id,
            status=status,
            summary=summary,
            source_url=url,
        )

    async def _choose(self, task_id: str, summary: str, question: str, options: list[str]) -> tuple[int, str]:
        async def _on_wait(url: str):
            await self._sync_progress(task_id, "waiting_approval", summary, source_url=url)
        return await self.ui.choose(question, options, on_wait=_on_wait)

    async def ask(self, role: str, prompt: str, alias: str | None = None, max_tokens: int = 16000) -> str:
        alias = alias or self.roster[role]
        common = P.COMMON_UNITY if self.is_unity else P.COMMON
        system = common + "\n\n" + P.ROLES[role]
        return await self.llm.complete(alias, system, prompt, max_tokens)

    async def ask_json(self, role: str, prompt: str, alias: str | None = None):
        text = await self.ask(role, prompt, alias)
        try:
            return extract_json(text)
        except ValueError:
            text = await self.ask(
                role,
                prompt + "\n\n重要: 前回の出力はJSONとして解析できませんでした。"
                "```json で囲んだ有効なJSONだけを出力してください。",
                alias,
            )
            return extract_json(text)

    def feedback(self) -> str:
        fb = self.state.get("pending_feedback", []) + self.ui.pop_feedback()
        self.state["pending_feedback"] = fb
        return "\n".join(f"- {x}" for x in fb) or "(なし)"

    def consume_feedback(self):
        self.state.setdefault("history", []).extend(self.state.get("pending_feedback", []))
        self.state["pending_feedback"] = []

    def gdd_excerpt(self) -> str:
        return clip(self.state.get("gdd", ""), 14000)

    def record(self, role: str, alias: str, passed: bool, score: float | None = None):
        s = self.state["scores"].setdefault(f"{role}:{alias}", {"tasks": 0, "passed": 0, "score_sum": 0, "scored": 0})
        s["tasks"] += 1
        s["passed"] += int(passed)
        if isinstance(score, (int, float)):
            s["score_sum"] += score
            s["scored"] += 1

    def scoreboard(self) -> str:
        lines = []
        for k, s in sorted(self.state["scores"].items()):
            avg = f"{s['score_sum'] / s['scored']:.1f}" if s["scored"] else "-"
            lines.append(f"{k}  {s['passed']}/{s['tasks']}  avg {avg}")
        return "\n".join(lines) or "(まだ実績なし)"

    def roster_text(self) -> str:
        return "\n".join(f"{P.EMOJI.get(r, '')} {r}: {self.llm.describe(a)}" for r, a in self.roster.items())

    def available_models(self) -> list[str]:
        return [a for a, m in self.cfg["models"].items() if m.get("provider") != "mock" or self.cfg.get("allow_mock")]

    @staticmethod
    def fmt_concept(c: dict) -> str:
        return (
            f"**{c.get('title', '?')}**（{c.get('genre', '')}）\n> {c.get('pitch', '')}\n"
            f"・コアループ: {c.get('core_loop', '')}\n・面白さ: {c.get('why_fun', '')}\n"
            f"・ビジュアル: {c.get('visual_style', '')}"
        )

    @staticmethod
    def fmt_tasks(tasks: list[dict]) -> str:
        icon = {"done": "✅", "failed": "❌"}
        return "\n".join(f"{icon.get(t.get('status'), '⬜')} [{t['id']}] ({t['role']}) {t['title']}" for t in tasks)

    # ================================================================ run
    async def run(self):
        try:
            if self.state["phase"] == "import":
                await self.phase_import()
            if self.state["phase"] == "concept":
                await self.phase_concept()
            if self.state["phase"] == "design":
                await self.phase_design()
            while self.state["phase"] == "sprint":
                await self.phase_sprint()
            if self.state["phase"] == "release":
                await self.phase_release()
        except BudgetExceeded as e:
            self.save()
            await self.system(f"💸 {e}。ここで停止します（/studio resume で再開可能。config の limits を調整してください）")
            await self._sync_progress(f"PHASE-{self.state.get('phase', 'run')}", "error", "LLM呼び出し上限に達したため停止")
        except asyncio.CancelledError:
            self.save()
            raise
        except Exception as e:  # noqa: BLE001
            self.save()
            log.exception("studio crashed")
            await self.system(
                f"💥 エラーで停止しました: {e}\n```\n{clip(traceback.format_exc(), 1200)}\n```\n"
                "/studio resume で途中から再開できます。"
            )
            await self._sync_progress(f"PHASE-{self.state.get('phase', 'run')}", "error", f"実行エラーにより停止 ({type(e).__name__})")

    # ================================================================ import (existing project)
    async def phase_import(self):
        goal = self.state.get("theme") or "既存コードベースを確認し、途中からの機能追加・品質向上・テスト追加を提案"
        overview = build_project_overview(self.ws.root)
        branch = self.ws.current_branch() or "(unknown)"
        kind_label = "Unity (C#)" if self.is_unity else "HTML5 / 汎用"
        await self.system(
            f"🎮 既存プロジェクトを取り込みました！（種別: {kind_label}）\n"
            f"・作業ディレクトリ: `{self.ws.root}`\n"
            f"・作業ブランチ: `{branch}`\n"
            f"・要望/ゴール: {goal}\n"
            f"**チーム編成**\n{self.roster_text()}"
        )
        while True:
            fb = self.feedback()
            full_goal = goal + (f"\n追加要望:\n{fb}" if fb != "(なし)" else "")
            text = await self.ask("planner", P.IMPORT_ANALYZE.format(overview=overview, goal=full_goal), max_tokens=24000)
            review = await self.ask("reviewer", P.REVIEW_GDD.format(gdd=clip(text, 30000)))
            await self.say("reviewer", "計画レビュー:\n" + review)
            try:
                data = extract_json(text)
                assert isinstance(data, dict) and data.get("sprints")
            except (ValueError, AssertionError):
                data = await self.ask_json(
                    "planner",
                    "[[TASK:import_analyze]]\n次の計画から指定形式のバックログJSONだけを出力してください。\n"
                    + P.IMPORT_ANALYZE.split("2. 最後に")[1] + "\n\n" + text,
                )
            plan_md = strip_json_blocks(text)
            sprints = self._normalize_sprints(data.get("sprints", []))
            plan_txt = "\n\n".join(f"**Sprint {i + 1}: {s['goal']}**\n{self.fmt_tasks(s['tasks'])}" for i, s in enumerate(sprints))
            await self.say("planner", f"📘 Unity 開発計画\n\n{clip(plan_md, 1200)}\n\n{plan_txt}")
            idx, comment = await self._choose(
                "APPROVE-IMPORT", "取り込み計画の承認待ち",
                "この計画で開発を始めますか？", ["✅ 承認して開発開始", "✏️ 修正してほしい"],
            )
            self.consume_feedback()
            if idx == 0:
                if comment:
                    self.state["pending_feedback"].append(comment)
                break
            self.state["pending_feedback"].append(comment or "スコープを見直してほしい")

        title = data.get("title") or self.ws.root.name
        self.state.update(
            gdd=plan_md + "\n\n" + overview,
            title=title,
            slug=slugify(data.get("slug") or title),
            sprints=sprints,
            sprint=0,
            task_i=0,
            phase="sprint",
        )
        self.save()

    async def _run_project_tests(self, play_seconds: float = 3.0):
        if not self.is_unity:
            return await run_tests(self.ws.root, self.ws.meta, play_seconds=play_seconds, runtime=self.cfg.get("browser_test", True))
        ucfg = self.cfg.get("unity", {})
        if self.cfg.get("allow_mock") and ucfg.get("skip_unity_in_mock", True):
            return UnityReport(stage="mock_compile", returncode=0, duration_sec=0.1)
        runner = UnityRunner(
            self.ws.root,
            editor_path=ucfg.get("editor_path") or None,
            log_dir=self.ws.meta / "unity_logs",
            compile_timeout_sec=int(ucfg.get("compile_timeout_sec", 240)),
            test_timeout_sec=int(ucfg.get("test_timeout_sec", 300)),
        )
        rep = await runner.compile_check()
        if not rep.ok:
            return rep
        if ucfg.get("run_editmode_tests", True) and (self.ws.root / "Assets" / "Tests" / "EditMode").is_dir():
            return await runner.run_tests(platform="EditMode", nographics=True)
        return rep

    # ================================================================ concept
    async def phase_concept(self):
        theme = self.state.get("theme") or "自由（あなたが面白いと思うもの）"
        extra = ""
        await self.system(f"🎮 新規プロジェクト開始！ お題: {theme}\n**チーム編成**\n{self.roster_text()}")
        while True:
            models = [a for a in self.cfg.get("brainstorm_models", []) if a in self.cfg["models"]] or [self.roster["planner"]]
            prompt = P.CONCEPT.format(theme=theme, feedback=f"追加要望: {extra}" if extra else "")
            results = await asyncio.gather(
                *[self.ask_json("planner", prompt, alias=a) for a in models],
                return_exceptions=True,
            )
            ideas = []
            for alias, res in zip(models, results):
                if isinstance(res, BaseException):
                    await self.system(f"⚠️ {alias} の企画生成に失敗: {res}")
                    continue
                concepts = res.get("concepts", []) if isinstance(res, dict) else res
                for c in concepts[:3]:
                    c["proposed_by"] = alias
                    ideas.append(c)
                await self.say("planner", "💡 企画案\n\n" + "\n\n".join(self.fmt_concept(c) for c in concepts[:3]), alias=alias)
            if not ideas:
                raise RuntimeError("どのモデルからも企画が得られませんでした（APIキー・モデル名を確認してください）")

            pick = await self.ask_json(
                "director",
                P.DIRECTOR_PICK.format(
                    theme=theme,
                    feedback=f"プロデューサー要望: {extra}" if extra else "",
                    ideas=json.dumps(ideas, ensure_ascii=False, indent=1),
                ),
            )
            cands = (pick.get("candidates") or ideas)[:3]
            await self.say(
                "director",
                f"{pick.get('comment', '')}\n\n" + "\n\n".join(f"{i + 1}. " + self.fmt_concept(c) for i, c in enumerate(cands)),
            )
            options = [f"{i + 1}. {c.get('title', '?')}"[:80] for i, c in enumerate(cands)] + ["🔄 全部やり直し"]
            idx, comment = await self._choose("APPROVE-CONCEPT", "企画案の選択待ち", "どの企画で進めますか？", options)
            if idx >= len(cands):
                extra = comment or "まったく別の方向性で"
                continue
            self.state.update(concept=cands[idx], phase="design")
            if comment:
                self.state["pending_feedback"].append(comment)
            self.save()
            return

    # ================================================================ design
    async def phase_design(self):
        concept = json.dumps(self.state["concept"], ensure_ascii=False, indent=1)
        await self.say("planner", "GDD（設計書）を作成します…")
        while True:
            fb = self.feedback()
            draft = await self.ask("planner", P.GDD.format(concept=concept, feedback=fb), max_tokens=24000)
            review = await self.ask("reviewer", P.REVIEW_GDD.format(gdd=clip(draft, 30000)))
            await self.say("reviewer", "GDDレビュー:\n" + review)
            text = await self.ask("planner", P.GDD_REVISE.format(gdd=draft, review=review, feedback=fb), max_tokens=24000)
            try:
                data = extract_json(text)
                assert isinstance(data, dict) and data.get("sprints")
            except (ValueError, AssertionError):
                data = await self.ask_json(
                    "planner",
                    "[[TASK:gdd_json]]\n次のGDDから、指定形式のバックログJSONだけを出力してください。\n"
                    + P.GDD.split("2. 最後に")[1] + "\n\n" + text,
                )
            gdd_md = strip_json_blocks(text)
            self.ws.write_files({"GDD.md": gdd_md + "\n"})
            sprints = self._normalize_sprints(data.get("sprints", []))
            plan = "\n\n".join(f"**Sprint {i + 1}: {s['goal']}**\n{self.fmt_tasks(s['tasks'])}" for i, s in enumerate(sprints))
            await self.say(
                "planner",
                f"📘 {data.get('title', '')} GDD完成\n\n{clip(gdd_md, 1200)}\n\n{plan}",
                files=[self.ws.root / "GDD.md"],
            )
            idx, comment = await self._choose(
                "APPROVE-DESIGN", "GDD・開発計画の承認待ち",
                "この設計で開発を始めますか？", ["✅ 承認して開発開始", "✏️ 修正してほしい"],
            )
            self.consume_feedback()
            if idx == 0:
                if comment:
                    self.state["pending_feedback"].append(comment)
                break
            self.state["pending_feedback"].append(comment or "全体的に見直してほしい")
        title = data.get("title") or self.state["concept"].get("title", "game")
        self.state.update(
            gdd=gdd_md, title=title, slug=slugify(data.get("slug") or title), sprints=sprints,
            sprint=0, task_i=0, phase="sprint",
        )
        self.ws.init_git()
        self.ws.commit(f"docs: GDD for {title}", self.speaker("planner"))
        self.save()

    def _normalize_sprints(self, sprints: list) -> list[dict]:
        out = []
        for i, s in enumerate(sprints[: int(self.limits.get("max_sprints", 4))]):
            tasks = []
            for k, t in enumerate(s.get("tasks", [])[: int(self.limits.get("max_tasks_per_sprint", 8))]):
                tasks.append(self._norm_task(t, f"S{i + 1}-T{k + 1}"))
            out.append({"goal": s.get("goal", f"Sprint {i + 1}"), "tasks": tasks})
        return out

    @staticmethod
    def _norm_task(t: dict, default_id: str) -> dict:
        role = t.get("role", "programmer")
        return {
            "id": str(t.get("id") or default_id),
            "role": role if role in TASK_ROLES else "programmer",
            "title": t.get("title", "task"),
            "detail": t.get("detail", ""),
            "status": "todo",
        }

    # ================================================================ sprint
    async def phase_sprint(self):
        n = self.state["sprint"]
        sprints = self.state["sprints"]
        if n >= len(sprints):
            self.state["phase"] = "release"
            self.save()
            return
        sp = sprints[n]

        if not sp.get("planned"):
            cands = self.cfg.get("director_candidates") or []
            if self.cfg.get("director_rotation") and cands:
                self.roster["director"] = cands[n % len(cands)]
                await self.system(f"🔁 ディレクター適性テスト: Sprint {n + 1} は {self.roster['director']} がディレクターを担当します")
            plan = await self.ask_json(
                "director",
                P.SPRINT_PLAN.format(
                    n=n + 1, title=self.state["title"], goal=sp["goal"], tasks=self.fmt_tasks(sp["tasks"]),
                    feedback=self.feedback(), files=", ".join(self.ws.list_files()) or "(なし)", scores=self.scoreboard(),
                ),
            )
            drop = set(plan.get("drop_task_ids") or [])
            tasks = [t for t in sp["tasks"] if t["id"] not in drop]
            tasks += [self._norm_task(t, f"S{n + 1}-X{k + 1}") for k, t in enumerate(plan.get("add_tasks") or [])]
            order = [o for o in (plan.get("order") or []) if any(t["id"] == o for t in tasks)]
            if order:
                tasks.sort(key=lambda t: order.index(t["id"]) if t["id"] in order else len(order))
            sp["tasks"] = tasks[: int(self.limits.get("max_tasks_per_sprint", 8)) + 2]
            sp["planned"] = True
            sp["director"] = self.roster["director"]
            self.consume_feedback()
            self.save()
            await self.say(
                "director",
                f"🏁 Sprint {n + 1} 開始 — {sp['goal']}\n{plan.get('message', '')}\n\n{self.fmt_tasks(sp['tasks'])}",
            )

        while self.state["task_i"] < len(sp["tasks"]):
            t = sp["tasks"][self.state["task_i"]]
            if t.get("status") == "todo":
                ok = await self.run_task(t)
                t["status"] = "done" if ok else "failed"
            self.state["task_i"] += 1
            self.save()

        await self.sprint_review(n, sp)

    async def run_task(self, t: dict) -> bool:
        role = t["role"]
        alias = self.roster[role]
        await self.say("director", f"📋 [{t['id']}] {t['title']} → {role} ({alias})")
        try:
            if role == "artist":
                ok, score = await self.task_art(t), None
            elif role == "sound":
                ok, score = await self.task_sound(t), None
            else:
                ok, score = await self.task_code(t)
        except BudgetExceeded:
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("task failed")
            await self.system(f"⚠️ [{t['id']}] 実行中にエラー: {e}")
            self.ws.discard()
            ok, score = False, None
        self.record(role, alias, ok, score)
        await self._sync_progress(
            t["id"],
            "done" if ok else "error",
            f"{'完了' if ok else '失敗'}: {t['title']}",
        )
        return ok

    # ---------------------------------------------------------------- tasks
    async def task_code(self, t: dict) -> tuple[bool, float | None]:
        if self.is_unity and not self.ws.is_clean():
            await self.system(f"⚠️ 作業ディレクトリ `{self.ws.root}` に未コミットの変更があるため、安全のためタスク [{t['id']}] を中断します。")
            return False, None
        issues, last_score = "", None
        rounds = int(self.limits.get("max_fix_rounds", 3))
        max_ctx = int(self.limits.get("max_context_chars", 80000))
        for rnd in range(rounds + 1):
            if self.is_unity:
                _, snapshot = select_relevant_files(
                    self.ws.root,
                    query=f"{t['title']}\n{t['detail']}\n{issues}",
                    max_chars=max_ctx,
                )
            else:
                snapshot = self.ws.snapshot(max_ctx)
            prompt = P.CODE.format(
                kind="code" if rnd == 0 else "fix", gdd=self.gdd_excerpt(), tid=t["id"], title=t["title"],
                detail=t["detail"], feedback=self.feedback(), assets="\n".join(self.ws.assets()) or "(なし)",
                snapshot=snapshot,
                issues=P.FIX_SECTION.format(issues=issues) if issues else "", file_format=P.FILE_FORMAT,
            )
            text = await self.ask("programmer", prompt, max_tokens=32000)
            files = parse_files(text)
            if not files:
                issues = "ファイルが <<<FILE パス>>> ... <<<END>>> 形式で出力されていませんでした。"
                await self.say("programmer", "（出力形式エラー、再試行します）")
                continue
            written = self.ws.write_files(files)
            summary = summary_line(text) or "(要約なし)"
            await self.say("programmer", f"✍️ {'修正' if rnd else '実装'} (round {rnd + 1}): {', '.join(written)}\n{summary}")

            report = await self._run_project_tests(play_seconds=3.0)
            if getattr(report, "is_busy", False):
                self.ws.discard()
                await self.system(f"⏸️ {report.summary()}\n変更を破棄しました。Unityエディタを閉じるか worktree で再実行してください。")
                return False, None
            review = await self.ask_json(
                "reviewer",
                P.REVIEW.format(
                    tid=t["id"], title=t["title"], detail=t["detail"], summary=summary,
                    test=report.summary(), diff=self.ws.staged_diff(),
                ),
            )
            verdict = str(review.get("verdict", "")).lower()
            last_score = review.get("score") if isinstance(review.get("score"), (int, float)) else None
            must = review.get("must_fix") or []
            await self.say("tester", report.summary(), files=[report.screenshot] if report.screenshot and report.ok else None)
            await self.say(
                "reviewer",
                f"{'👍 approve' if verdict == 'approve' else '🔁 request changes'} "
                f"(score {last_score})\n{review.get('comments', '')}"
                + ("".join(f"\n- {m}" for m in must) if must else ""),
            )
            if report.ok and verdict == "approve":
                self.ws.commit(f"{t['id']}: {t['title']}\n\n{summary}", self.speaker("programmer"))
                self.consume_feedback()
                return True, last_score
            issues = (
                f"### 自動テスト\n{report.summary()}\n### レビュー\n{review.get('comments', '')}\n"
                + "\n".join(f"- {m}" for m in must)
            )
        self.ws.discard()
        await self.say("director", f"⚠️ [{t['id']}] は {rounds + 1} 回試みても完了できなかったため、変更を破棄して次へ進みます。")
        return False, last_score

    async def task_art(self, t: dict) -> bool:
        acfg = self.cfg.get("assets", {})
        mode = acfg.get("image_mode", "svg")
        files: list[Path] = []
        if mode in ("openai", "gemini"):
            try:
                spec = await self.ask_json(
                    "artist",
                    P.ART_IMAGE.format(
                        gdd=self.gdd_excerpt(), tid=t["id"], title=t["title"], detail=t["detail"],
                        assets="\n".join(self.ws.assets()) or "(なし)",
                    ),
                )
                model = acfg.get(f"{mode}_image_model")
                for img in spec.get("images", [])[:6]:
                    data = await self.llm.image(mode, model, img["prompt"])
                    files += [self.ws.root / p for p in self.ws.write_files({img["path"]: data}, allow_prefix="assets/")]
                await self.say(
                    "artist",
                    f"🖼️ {spec.get('comment', '')}\n" + "\n".join(f"{f.name}" for f in files),
                    files=files[:4],
                )
            except BudgetExceeded:
                raise
            except Exception as e:  # noqa: BLE001
                await self.say("artist", f"画像生成に失敗したので SVG で作成します ({e})")
                files = []
        if not files:
            text = await self.ask(
                "artist",
                P.ART_SVG.format(
                    gdd=self.gdd_excerpt(), tid=t["id"], title=t["title"], detail=t["detail"],
                    assets="\n".join(self.ws.assets()) or "(なし)", file_format=P.FILE_FORMAT,
                ),
                max_tokens=24000,
            )
            written = self.ws.write_files(parse_files(text), allow_prefix="assets/")
            if not written:
                await self.say("artist", "⚠️ アセットを出力できませんでした")
                return False
            await self.say("artist", f"🎨 {', '.join(written)}\n{summary_line(text)}")
        self.ws.commit(f"{t['id']}: {t['title']}", self.speaker("artist"))
        return True

    async def task_sound(self, t: dict) -> bool:
        spec = await self.ask_json(
            "sound",
            P.SOUND.format(gdd=self.gdd_excerpt(), tid=t["id"], title=t["title"], detail=t["detail"]),
        )
        out: dict[str, bytes] = {}
        for s in (spec.get("sfx") or [])[:12]:
            out[f"assets/audio/{slugify(s.get('name', 'sfx'), 'sfx').replace('-', '')}.wav"] = synth_sfx(s)
        for b in (spec.get("bgm") or [])[:2]:
            out[f"assets/audio/{slugify(b.get('name', 'bgm'), 'bgm').replace('-', '')}.wav"] = await asyncio.to_thread(synth_bgm, b)
        written = self.ws.write_files(out, allow_prefix="assets/")
        if not written:
            return False
        await self.say(
            "sound",
            f"🔊 {spec.get('comment', '')}\n{', '.join(written)}",
            files=[self.ws.root / w for w in written[:3]],
        )
        self.ws.commit(f"{t['id']}: {t['title']}", self.speaker("sound"))
        return True

    # ---------------------------------------------------------------- review
    async def sprint_review(self, n: int, sp: dict):
        report = await self._run_project_tests(play_seconds=5)
        if self.is_unity:
            _, snap = select_relevant_files(self.ws.root, query=sp["goal"], max_chars=50000)
        else:
            snap = self.ws.snapshot(60000)
        qa = await self.ask(
            "tester",
            P.PLAYTEST.format(
                n=n + 1, goal=sp["goal"], test=report.summary(), snapshot=snap,
            ),
        )
        await self.say(
            "tester",
            f"🧪 Sprint {n + 1} QA\n{report.summary()}\n\n{qa}",
            files=[report.screenshot] if report.screenshot else None,
        )

        sprints = self.state["sprints"]
        nxt = sprints[n + 1] if n + 1 < len(sprints) else None
        retro = await self.ask_json(
            "director",
            P.RETRO.format(
                n=n + 1, tasks=self.fmt_tasks(sp["tasks"]), qa=clip(qa, 4000), scores=self.scoreboard(),
                roster=self.roster_text(), models=", ".join(self.available_models()),
                next_sprint=(nxt["goal"] + "\n" + self.fmt_tasks(nxt["tasks"])) if nxt else "(予定なし)",
                feedback=self.feedback(),
            ),
        )

        done = sum(t["status"] == "done" for t in sp["tasks"])
        self.record(
            "director",
            sp.get("director", self.roster["director"]),
            done == len(sp["tasks"]),
            10 * done / max(1, len(sp["tasks"])),
        )
        msg = f"📊 Sprint {n + 1} 振り返り ({done}/{len(sp['tasks'])} 完了)\n{retro.get('summary', '')}"

        changes = []
        if self.cfg.get("auto_reassign", True):
            for role, alias in (retro.get("reassign") or {}).items():
                if role in self.roster and alias in self.available_models() and self.roster[role] != alias:
                    changes.append(f"{role}: {self.roster[role]} → {alias}")
                    self.roster[role] = alias
        if changes:
            msg += "\n\n🔀 配置転換\n" + "\n".join(changes) + f"\n理由: {retro.get('reassign_reason', '')}"

        add = [self._norm_task(t, f"S{n + 2}-F{k + 1}") for k, t in enumerate(retro.get("add_tasks") or [])]
        if add:
            if nxt is None and n + 1 < int(self.limits.get("max_sprints", 4)):
                nxt = {"goal": retro.get("next_goal") or "不具合修正と仕上げ", "tasks": []}
                sprints.append(nxt)
            if nxt is not None:
                nxt["tasks"] = add + nxt["tasks"]
                msg += "\n\n➕ 次スプリントに追加: " + ", ".join(t["title"] for t in add)
        await self.say("director", msg)
        self.ws.commit(f"chore: end of sprint {n + 1}", self.speaker("director"))
        if self.is_unity:
            push = self.ws.create_draft_pr(
                title=f"[AI Studio] {self.state['title']} (Sprint {n + 1})",
                body=f"## Sprint {n + 1}: {sp['goal']}\n\n{self.fmt_tasks(sp['tasks'])}\n\n{retro.get('summary', '')}",
            )
        else:
            push = self.ws.push(self.cfg.get("github", {}), self.state["slug"])
        self.consume_feedback()
        has_next = n + 1 < len(sprints)
        options = (
            ["▶️ 次のスプリントへ", "🏁 ここで完成（リリース）"]
            if has_next
            else ["🏁 リリースする", "➕ もう1スプリント改善する"]
        )
        idx, comment = await self._choose(
            f"APPROVE-S{n + 1}",
            f"Sprint {n + 1} 完了・次工程の判断待ち",
            f"Sprint {n + 1} 完了（{push}）。どうしますか？\n" + (f"次: {sprints[n + 1]['goal']}" if has_next else ""),
            options,
        )
        if comment:
            self.state["pending_feedback"].append(comment)
        if has_next and idx == 1:
            self.state["phase"] = "release"
        elif not has_next and idx == 1:
            sprints.append({
                "goal": "プロデューサー要望の反映と改善: " + (comment or "品質向上"),
                "tasks": [
                    self._norm_task(
                        {"role": "programmer", "title": "改善", "detail": comment or "QA指摘の改善と全体の磨き込み"},
                        f"S{n + 2}-T1",
                    )
                ],
            })
        self.state["sprint"] = n + 1
        self.state["task_i"] = 0
        self.save()

    # ================================================================ release
    async def phase_release(self):
        if not self.is_unity:
            readme = await self.ask(
                "planner",
                P.README.format(title=self.state["title"], roster=self.roster_text(), gdd=self.gdd_excerpt()),
            )
            self.ws.write_files({"README.md": readme.strip() + "\n"})
        report = await self._run_project_tests(play_seconds=5)
        all_tasks = [t for s in self.state["sprints"] for t in s["tasks"]]
        final = await self.ask(
            "director",
            P.FINAL.format(tasks=self.fmt_tasks(all_tasks), test=report.summary(), scores=self.scoreboard()),
        )
        self.ws.commit(f"release: {self.state['title']}", self.speaker("director"))
        if self.is_unity:
            push = self.ws.create_draft_pr(
                title=f"[AI Studio] {self.state['title']} (Final)",
                body=final,
            )
        else:
            push = self.ws.push(self.cfg.get("github", {}), self.state["slug"])
        self.state["phase"] = "done"
        self.save()
        await self.say(
            "director",
            f"🎉 {self.state['title']} 完成！\n\n{final}",
            files=[report.screenshot] if report.screenshot else None,
        )
        await self.system(
            f"📦 保存先: {self.ws.root}\n🐙 {push}\n📈 LLM呼び出し: {self.llm.calls} 回 {self.llm.usage}\n"
            f"🏆 成績\n```\n{self.scoreboard()}\n```"
        )
        await self._sync_progress("RELEASE", "done", f"{self.state['title']} 完了")
