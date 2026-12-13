"""Offline mock "AI" used for dry runs / tests (provider type: mock). No API keys needed."""
from __future__ import annotations

import json
import re

GAME_HTML = """<!DOCTYPE html>
<html lang="ja"><head><meta charset="utf-8"><title>Star Catcher</title>
<style>body{margin:0;background:#111;display:flex;justify-content:center;align-items:center;height:100vh}</style>
</head><body><canvas id="c" width="960" height="720"></canvas>
<script src="game.js"></script></body></html>"""

GAME_JS = """const c = document.getElementById('c');
const ctx = c.getContext('2d');
const img = new Image(); img.src = 'assets/images/player.svg';
const sfx = new Audio('assets/audio/catch.wav');
const keys = {};
addEventListener('keydown', e => keys[e.code] = true);
addEventListener('keyup', e => keys[e.code] = false);
const player = { x: 480, y: 650 };
let stars = [], score = 0, t = 0;
function loop() {
  t++;
  if (keys.ArrowLeft || keys.KeyA) player.x -= 6;
  if (keys.ArrowRight || keys.KeyD) player.x += 6;
  player.x = Math.max(32, Math.min(928, player.x));
  if (t % 40 === 0) stars.push({ x: Math.random() * 920 + 20, y: -20 });
  stars.forEach(s => s.y += 4);
  stars = stars.filter(s => {
    if (Math.abs(s.x - player.x) < 40 && Math.abs(s.y - player.y) < 40) { score++; sfx.play().catch(() => {}); return false; }
    return s.y < 740;
  });
  ctx.fillStyle = '#112'; ctx.fillRect(0, 0, 960, 720);
  ctx.fillStyle = '#ff0'; stars.forEach(s => ctx.fillRect(s.x - 8, s.y - 8, 16, 16));
  if (img.complete) ctx.drawImage(img, player.x - 32, player.y - 32, 64, 64);
  SCORE
  requestAnimationFrame(loop);
}
loop();
"""

_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">
<circle cx="32" cy="32" r="28" fill="#4cf"/><circle cx="24" cy="26" r="5" fill="#fff"/><circle cx="40" cy="26" r="5" fill="#fff"/>
</svg>"""


def _j(obj) -> str:
    return "```json\n" + json.dumps(obj, ensure_ascii=False, indent=1) + "\n```"


def respond(system: str, prompt: str) -> str:
    m = re.search(r"\[\[TASK:(\w+)\]\]", prompt)
    kind = m.group(1) if m else ""
    concept = {
        "title": "Star Catcher", "genre": "アクション", "pitch": "落ちる星を集める",
        "core_loop": "移動→キャッチ→スコア", "why_fun": "シンプルで爽快", "visual_style": "ネオン",
        "scope": "移動・星・スコア",
    }
    if kind == "concept":
        return _j({"concepts": [concept, {**concept, "title": "Comet Dodge", "pitch": "彗星を避ける"}]})
    if kind == "director_pick":
        return _j({"comment": "シンプルで完成させやすい案を選びました。", "candidates": [concept, {**concept, "title": "Comet Dodge"}]})
    if kind in ("gdd", "gdd_revise", "gdd_json"):
        return "# Star Catcher GDD\n\n落ちてくる星を左右移動でキャッチする。\n\n" + _j({
            "title": "Star Catcher", "slug": "star-catcher",
            "sprints": [
                {"goal": "動くプロトタイプ", "tasks": [
                    {"id": "S1-T1", "role": "artist", "title": "プレイヤー画像", "detail": "assets/images/player.svg"},
                    {"id": "S1-T2", "role": "sound", "title": "効果音", "detail": "assets/audio/catch.wav"},
                    {"id": "S1-T3", "role": "programmer", "title": "コア実装", "detail": "移動と星"},
                ]},
                {"goal": "スコア表示", "tasks": [
                    {"id": "S2-T1", "role": "programmer", "title": "スコア表示", "detail": "左上にスコア"},
                ]},
            ],
        })
    if kind == "import_analyze":
        return "# Unity プロジェクト分析メモ\n\n既存スクリプト構成を確認しました。\n\n" + _j({
            "title": "Unity 改善スプリント", "slug": "unity-sprint",
            "sprints": [
                {"goal": "最小スモークテスト追加と検証", "tasks": [
                    {"id": "S1-T1", "role": "programmer", "title": "スモークテスト雛形追加",
                     "detail": "Assets/Tests/EditMode/AiStudioSmokeTest.cs を追加し基本アサーションを確認"},
                ]},
            ],
        })
    if kind == "review_gdd":
        return "- スコープは適切\n- 難易度上昇があると良い"
    if kind == "director_sprint":
        return _j({"message": "予定通り進めます。", "drop_task_ids": [], "add_tasks": [], "order": []})
    if kind == "art_svg":
        return f"<<<FILE assets/images/player.svg>>>\n{_SVG}\n<<<END>>>\nSUMMARY: プレイヤー画像を作成"
    if kind == "sound":
        return _j({
            "comment": "明るいキャッチ音",
            "sfx": [{"name": "catch", "wave": "square", "freq_start": 600, "freq_end": 1200, "duration": 0.15, "volume": 0.3}],
            "bgm": [{"name": "bgm_main", "bpm": 140, "loops": 1, "tracks": [
                {"wave": "square", "volume": 0.1, "notes": ["C5:0.5", "E5:0.5", "G5:0.5", "R:0.5"] * 2},
            ]}],
        })
    if kind in ("code", "fix"):
        if "AiStudioSmokeTest.cs" in prompt or "Unity (C#)" in system:
            cs = (
                "using NUnit.Framework;\n\n"
                "public class AiStudioSmokeTest\n{\n"
                "    [Test]\n"
                "    public void BasicAssertionPasses()\n"
                "    {\n"
                "        Assert.IsTrue(true);\n"
                "    }\n"
                "}\n"
            )
            return f"<<<FILE Assets/Tests/EditMode/AiStudioSmokeTest.cs>>>\n{cs}<<<END>>>\nSUMMARY: EditMode スモークテスト雛形を追加"
        broken = kind == "code" and "スコア表示" in prompt  # exercise the fix loop once
        score = "ctx.fillStyle = '#fff'; ctx.font = '24px sans-serif'; ctx.fillText('Score: ' + score, 16, 32);"
        if "スコア表示" not in prompt:
            score = ""
        js = GAME_JS.replace("SCORE", score + (" ctx.fillText(" if broken else ""))
        return (
            f"<<<FILE index.html>>>\n{GAME_HTML}\n<<<END>>>\n<<<FILE game.js>>>\n{js}<<<END>>>\n"
            f"SUMMARY: {'スコア表示を追加' if score else 'コアループを実装'}"
        )
    if kind == "review":
        ok = "✅ PASS" in prompt
        return _j({
            "verdict": "approve" if ok else "request_changes",
            "score": 8 if ok else 3,
            "comments": "問題ありません。" if ok else "テストが失敗しています。",
            "must_fix": [] if ok else ["構文エラー修正"],
        })
    if kind == "playtest":
        return "- ゴール達成\n- 難易度カーブを追加すると良い"
    if kind == "retro":
        return _j({"summary": "順調に進みました。", "reassign": {}, "reassign_reason": "", "add_tasks": [], "next_goal": ""})
    if kind == "readme":
        return "# Star Catcher\n\n矢印キーで移動して星を集めよう。"
    if kind == "final_report":
        return "完成しました。Star Catcher はプレイ可能です。"
    return "OK"
