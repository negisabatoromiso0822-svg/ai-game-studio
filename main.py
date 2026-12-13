"""Entry points.

  python main.py bot                       # Discord bot を起動
  python main.py local --mock              # APIキー不要のドライラン（コンソール）
  python main.py local --theme "宇宙" -i   # 実際のAIでコンソール実行（対話承認）
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import logging
import os
import sys
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).parent


def load_config(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


async def run_local(cfg: dict, args):
    from studio.context_selector import detect_project_type
    from studio.llm import LLMClient
    from studio.pipeline import Studio
    from studio.ui import ConsoleUI
    from studio.workspace import Workspace

    if args.mock:
        cfg["roles"] = {r: "mock" for r in cfg["roles"]}
        cfg["brainstorm_models"] = ["mock"]
        cfg["director_candidates"] = ["mock"]
        cfg["allow_mock"] = True
    base = Path(cfg.get("paths", {}).get("projects_dir", "projects")).resolve()
    project_type = "html5"
    import_mode = False
    import_src = args.import_project or args.import_unity
    if import_src:
        prefix = cfg.get("unity", {}).get("branch_prefix", "ai-studio")
        ws, note = Workspace.prepare_import(
            import_src, base, branch_prefix=prefix, use_worktree=not args.no_worktree,
        )
        print(f"[import] {note}")
        d = ws.root
        project_type = detect_project_type(d)
        import_mode = True
    else:
        d = base / (args.resume or dt.datetime.now().strftime("proj-%Y%m%d-%H%M%S"))
    studio = Studio(
        cfg, LLMClient(cfg), ConsoleUI(interactive=args.interactive), d, args.theme,
        project_type=project_type, import_mode=import_mode,
    )
    await studio.run()
    return studio


def main():
    load_dotenv(ROOT / ".env")
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["bot", "local"])
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    ap.add_argument("--theme", default="")
    ap.add_argument("--mock", action="store_true", help="モックAIでドライラン")
    ap.add_argument("-i", "--interactive", action="store_true", help="承認を対話で行う")
    ap.add_argument("--resume", default="", help="再開するプロジェクトフォルダ名")
    ap.add_argument("--import", dest="import_project", default="", help="既存プロジェクト（ローカルパス/GitHub URL）を取り込む")
    ap.add_argument("--import-unity", default="", help="既存の Unity 6.6 プロジェクトパスを取り込む（--import のエイリアス）")
    ap.add_argument("--no-worktree", action="store_true", help="worktree を使わず対象リポジトリ上で専用ブランチ作成")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg = load_config(args.config)

    if args.mode == "local":
        asyncio.run(run_local(cfg, args))
        return
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        sys.exit(".env に DISCORD_TOKEN を設定してください")
    from studio.discord_bot import build_bot
    build_bot(cfg).run(token, log_handler=None)


if __name__ == "__main__":
    main()
