"""Discord front-end.

Each project runs in its own thread.
Every AI speaks through a channel webhook with its own name (e.g. "💻 Programmer · claude").
Milestones are approved with buttons; any message typed in the thread is queued as producer feedback.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

from .context_selector import is_unity_project
from .llm import LLMClient
from .pipeline import Studio
from .prompts import EMOJI
from .ui import UI
from .util import chunk
from .workspace import Workspace

log = logging.getLogger("studio.discord")
MAX_FILE = 8 * 1024 * 1024
HOOK_NAME = "AI Game Studio"


class ChoiceView(discord.ui.View):
    def __init__(self, options: list[str], fut: asyncio.Future, owner_id: int):
        super().__init__(timeout=None)
        self.fut, self.owner_id = fut, owner_id
        for i, label in enumerate(options[:20]):
            btn = discord.ui.Button(
                label=label[:80],
                style=discord.ButtonStyle.primary if i == 0 else discord.ButtonStyle.secondary,
            )
            btn.callback = self._make_cb(i, label)
            self.add_item(btn)

    def _make_cb(self, idx: int, label: str):
        async def cb(interaction: discord.Interaction):
            perms = getattr(interaction.user, "guild_permissions", None)
            if interaction.user.id != self.owner_id and not (perms and perms.manage_guild):
                await interaction.response.send_message("プロジェクト開始者のみ承認できます", ephemeral=True)
                return
            for item in self.children:
                item.disabled = True
            await interaction.response.edit_message(
                content=f"{interaction.message.content}\n\n✅ {interaction.user.display_name} が「{label}」を選択",
                view=self,
            )
            if not self.fut.done():
                self.fut.set_result(idx)
            self.stop()
        return cb


class DiscordUI(UI):
    def __init__(self, thread: discord.Thread, owner_id: int, timeout_sec: int = 0):
        super().__init__()
        self.thread, self.owner_id, self.timeout = thread, owner_id, timeout_sec
        self.hook: discord.Webhook | None | bool = None

    async def _webhook(self):
        if self.hook is None:
            try:
                parent = self.thread.parent
                hooks = await parent.webhooks()
                self.hook = (
                    next((h for h in hooks if h.name == HOOK_NAME and h.token), None)
                    or await parent.create_webhook(name=HOOK_NAME)
                )
            except (discord.Forbidden, discord.HTTPException, AttributeError):
                log.warning("webhook unavailable (need Manage Webhooks); falling back to bot messages")
                self.hook = False
        return self.hook

    async def say(self, speaker, text, files=None):
        parts = chunk(text) or ["\u200b"]
        hook = await self._webhook()
        for i, part in enumerate(parts):
            fs = []
            if files and i == len(parts) - 1:
                fs = [discord.File(p) for p in files if p and Path(p).exists() and Path(p).stat().st_size < MAX_FILE][:10]
            try:
                if hook:
                    await hook.send(content=part, username=speaker[:80], thread=self.thread, files=fs, wait=True)
                else:
                    await self.thread.send(f"**{speaker}**\n{part}"[:2000], files=fs)
            except discord.HTTPException as e:
                log.warning("send failed: %s", e)

    async def choose(self, question, options):
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        await self.thread.send(
            f"<@{self.owner_id}> 🙋 **承認が必要です**\n{question}\n"
            f"-# 要望・コメントがあれば、このスレッドに書き込んでからボタンを押してください。",
            view=ChoiceView(options, fut, self.owner_id),
        )
        try:
            idx = await (asyncio.wait_for(fut, self.timeout) if self.timeout else fut)
        except asyncio.TimeoutError:
            idx = 0
            await self.thread.send(f"⏱ {self.timeout}秒応答がなかったため「{options[0]}」で進めます")
        return idx, "\n".join(self.pop_feedback())


class Project:
    def __init__(self, studio: Studio, ui: DiscordUI):
        self.studio, self.ui = studio, ui
        self.task: asyncio.Task | None = None


def build_bot(cfg: dict) -> commands.Bot:
    intents = discord.Intents.default()
    intents.message_content = True
    bot = commands.Bot(command_prefix="!studio ", intents=intents)
    projects: dict[int, Project] = {}
    projects_dir = Path(cfg.get("paths", {}).get("projects_dir", "projects")).resolve()
    group = app_commands.Group(name="studio", description="AIゲームスタジオ")

    async def launch(
        interaction: discord.Interaction,
        title: str,
        project_dir: Path,
        theme: str = "",
        project_type: str = "html5",
    ):
        channel = interaction.channel
        if isinstance(channel, discord.Thread):
            channel = channel.parent
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message("テキストチャンネルで実行してください", ephemeral=True)
            return
        await interaction.response.send_message(f"🎮 {title} を開始します。スレッドで進行します。")
        msg = await interaction.original_response()
        thread = await msg.create_thread(name=title[:90], auto_archive_duration=10080)
        ui = DiscordUI(thread, interaction.user.id, int(cfg.get("approval", {}).get("timeout_sec", 0)))
        studio = Studio(cfg, LLMClient(cfg), ui, project_dir, theme, project_type=project_type)
        proj = Project(studio, ui)
        proj.task = asyncio.create_task(studio.run())
        projects[thread.id] = proj

    @group.command(name="new", description="新しいゲーム制作を開始（お題は省略可）")
    @app_commands.describe(theme="ゲームのお題・方向性（空ならAIにおまかせ）")
    async def new(interaction: discord.Interaction, theme: str = ""):
        name = dt.datetime.now().strftime("proj-%Y%m%d-%H%M%S")
        await launch(interaction, f"🎮 {theme or 'おまかせ新作'}", projects_dir / name, theme)

    @group.command(name="import", description="既存の Unity 6.6 リポジトリを取り込んで開発を開始")
    @app_commands.describe(
        repo_path="ローカルの Unity プロジェクトパス（例: C:\\Users\\...\\RoyalJewelAcademy）",
        goal="今回のスプリントでやりたいこと・改善要望",
        use_worktree="AI専用の git worktree を自動作成して本体と分離するか（推奨: True）",
    )
    async def import_unity(
        interaction: discord.Interaction,
        repo_path: str,
        goal: str = "",
        use_worktree: bool = True,
    ):
        src = Path(repo_path).expanduser().resolve()
        if not is_unity_project(src):
            await interaction.response.send_message(
                f"Unity プロジェクトが見つかりません（Assets/ と ProjectSettings/ が必要）: `{src}`",
                ephemeral=True,
            )
            return
        ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        prefix = cfg.get("unity", {}).get("branch_prefix", "ai-studio")
        branch = f"{prefix}/{ts}"
        try:
            if use_worktree:
                wt_dir = projects_dir / f"unity-{src.name}-{ts}"
                Workspace.create_worktree(src, wt_dir, branch)
                target_dir = wt_dir
            else:
                ws = Workspace(src)
                if not ws.is_clean():
                    await interaction.response.send_message(
                        "対象リポジトリに未コミットの変更があるため停止しました。`use_worktree: True` を推奨します。",
                        ephemeral=True,
                    )
                    return
                ws.ensure_work_branch(branch)
                target_dir = src
        except Exception as e:  # noqa: BLE001
            await interaction.response.send_message(f"取り込み準備に失敗しました: {e}", ephemeral=True)
            return
        await launch(interaction, f"🎮 Unity: {src.name} ({goal[:30] or '改善'})", target_dir, goal, project_type="unity")

    @group.command(name="resume", description="中断したプロジェクトを再開")
    @app_commands.describe(project="projects/ 以下のフォルダ名")
    async def resume(interaction: discord.Interaction, project: str):
        d = projects_dir / Path(project).name
        if not (d / ".studio" / "state.json").exists():
            await interaction.response.send_message(f"{project} が見つかりません", ephemeral=True)
            return
        await launch(interaction, f"🔄 再開: {project}", d)

    @resume.autocomplete("project")
    async def resume_ac(interaction: discord.Interaction, current: str):
        names = sorted((p.name for p in projects_dir.glob("*") if (p / ".studio" / "state.json").exists()), reverse=True)
        return [app_commands.Choice(name=n, value=n) for n in names if current in n][:25]

    def current(interaction: discord.Interaction) -> Project | None:
        return projects.get(interaction.channel_id)

    @group.command(name="status", description="進行状況（プロジェクトのスレッド内で実行）")
    async def status(interaction: discord.Interaction):
        p = current(interaction)
        if not p:
            await interaction.response.send_message("このスレッドに進行中のプロジェクトはありません", ephemeral=True)
            return
        s = p.studio.state
        running = "実行中" if p.task and not p.task.done() else "停止中"
        await interaction.response.send_message(
            f"**{s.get('title', '(企画中)')}** — {running}\n"
            f"フェーズ: {s['phase']} / Sprint {s['sprint'] + 1} / task {s['task_i'] + 1}\n"
            f"LLM呼び出し: {p.studio.llm.calls}/{p.studio.llm.max_calls}\n\n"
            f"{p.studio.roster_text()}\n\n```\n{p.studio.scoreboard()}\n```"
        )

    @group.command(name="assign", description="役割の担当モデルを手動で変更")
    @app_commands.describe(role="役割", model="config の models に定義した名前")
    @app_commands.choices(role=[app_commands.Choice(name=f"{EMOJI[r]} {r}", value=r) for r in cfg["roles"]])
    async def assign(interaction: discord.Interaction, role: str, model: str):
        p = current(interaction)
        if not p or model not in cfg["models"]:
            await interaction.response.send_message(
                "プロジェクトのスレッド内で、定義済みのモデル名を指定してください: " + ", ".join(cfg["models"]),
                ephemeral=True,
            )
            return
        p.studio.roster[role] = model
        p.studio.save()
        await interaction.response.send_message(f"🔀 {role} の担当を {model} に変更しました")

    @assign.autocomplete("model")
    async def model_ac(interaction: discord.Interaction, current: str):
        return [app_commands.Choice(name=m, value=m) for m in cfg["models"] if current in m][:25]

    @group.command(name="stop", description="プロジェクトを停止（resume で再開可能）")
    async def stop(interaction: discord.Interaction):
        p = current(interaction)
        if not p or not p.task or p.task.done():
            await interaction.response.send_message("実行中のプロジェクトはありません", ephemeral=True)
            return
        p.task.cancel()
        await interaction.response.send_message(f"⏹ 停止しました。`/studio resume project:{p.studio.ws.root.name}` で再開できます")

    bot.tree.add_command(group)

    @bot.event
    async def setup_hook():
        gid = os.getenv("DISCORD_GUILD_ID")
        if gid:
            guild = discord.Object(id=int(gid))
            bot.tree.copy_global_to(guild=guild)
            await bot.tree.sync(guild=guild)
        else:
            await bot.tree.sync()

    @bot.event
    async def on_ready():
        log.info("logged in as %s", bot.user)

    @bot.event
    async def on_message(message: discord.Message):
        if message.author.bot or message.webhook_id:
            return
        p = projects.get(message.channel.id)
        if p and message.content.strip():
            p.ui.queue.append(f"{message.author.display_name}: {message.content.strip()}")
            try:
                await message.add_reaction("📝")
            except discord.HTTPException:
                pass

    return bot
