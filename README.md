# 🎮 AI Game Studio — 複数AI × Discord で全自動ゲーム開発

Gemini / GPT / Claude（＋OpenAI互換の任意モデル）がDiscord上でチームを組み、
企画 → 設計 → 実装 → テスト → レビュー → 修正 → GitHubにコミット までを自動で回します。
人間（あなた＝プロデューサー）は節目でボタンを押すだけ。

## チームと流れ

| 役割 | 仕事 |
|---|---|
| 🎬 Director | スプリント計画、タスク優先度、振り返り、モデルの配置転換 |
| 📝 Planner | 企画案・GDD（設計書）・バックログ作成 |
| 💻 Programmer | HTML5/JS（Canvas または Phaser 3）で実装 |
| 🔍 Reviewer | 差分＋テスト結果をレビューし採点（1〜10） |
| 🧪 Tester | ヘッドレスChromeで実際にゲームを起動・キー入力し、エラー検出＋スクショ |
| 🎨 Artist | SVGスプライト（または画像生成APIでPNG） |
| 🎵 Sound | シンセのパラメータを設計 → WAVの効果音/BGMを生成 |

```mermaid
flowchart LR
  A["全モデルが企画ブレスト"] --> B["Directorが3案に絞る"] --> C{"🙋 企画を選ぶ"}
  C --> D["Planner: GDD"] --> E["Reviewer: 指摘"] --> F["Planner: 改訂"] --> G{"🙋 設計承認"}
  G --> H["Director: スプリント計画"] --> I["タスク実行"]
  I --> J["Programmer 実装"] --> K["自動テスト"] --> L["Reviewer"]
  L -- "NG（最大3回）" --> J
  L -- OK --> M["git commit"] --> I
  I --> N["QAプレイテスト＋振り返り＋配置転換"] --> O{"🙋 次のスプリント?"}
  O --> H
  O --> P["README・最終報告・GitHub push"]
```

- 🙋 の3か所だけ人間が承認。`approval.timeout_sec` を設定すれば無反応時に自動承認＝ほぼ完全自動。
- スレッドに書き込んだメッセージは、いつでも「プロデューサー要望」としてAIに届きます（📝リアクションが付きます）。
- 各AIは Webhook 経由で「💻 Programmer · claude」のように別名義で発言します。
- 配置転換: 役割×モデルごとの成功率とレビュー点を記録し、Directorが振り返りで担当を入れ替えます。
- ディレクター適性テスト: `director_rotation: true` でスプリントごとにDirectorを交代し、成績を比較できます。
- 失敗したタスクは変更を破棄するので、ゲームは常に「最後に動いた状態」を保ちます。
- 途中で止まっても `.studio/state.json` から再開できます。

## セットアップ

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium     # ブラウザ実行テスト用（推奨）
copy .env.example .env          # APIキーとDiscordトークンを記入
```

### まずはAPIキー無しで動作確認

```bash
python main.py local --mock
```

`projects/proj-*/` に動くゲーム（git履歴付き）が生成されます。

## Discord Bot の作成

1. https://discord.com/developers/applications で New Application → Bot → トークンを `.env` の `DISCORD_TOKEN` へ
2. Bot 設定で **MESSAGE CONTENT INTENT** をON
3. OAuth2 → URL Generator: scopes `bot`, `applications.commands` / 権限:
   Send Messages, Create Public Threads, Send Messages in Threads, Manage Webhooks, Attach Files, Add Reactions, Read Message History
4. 生成URLでサーバーに招待。`.env` の `DISCORD_GUILD_ID` にサーバーIDを入れるとコマンドが即時反映されます

```bash
python main.py bot
```

## Discord コマンド

| コマンド | 説明 |
|---|---|
| `/studio new [theme]` | 新作開始（お題なしならAIにおまかせ） |
| `/studio status` | 進捗・配置・成績（スレッド内） |
| `/studio assign role model` | 担当モデルを手動変更 |
| `/studio stop` / `/studio resume` | 停止 / 再開 |

## 設定（`config.yaml`）

- `models`: チームメンバー。モデルIDは各社の最新のものに更新してください。OpenRouter・Ollama等のOpenAI互換APIも追加可能。
- `roles`: 初期配置。`brainstorm_models`: 企画会議に参加するモデル。
- `assets.image_mode`: `svg`（追加費用なし）/ `openai` / `gemini`（画像生成API）
- `limits`: API呼び出し上限などの暴走・課金対策。まずは小さめで試してください。
- `github.owner`: 設定すると `gh` CLI で private リポジトリを自動作成して push（要 `gh auth login`）。

## 構成

```text
main.py                 起動（bot / local）
studio/pipeline.py      ワークフロー本体（フェーズ・レビューループ・配置転換）
studio/prompts.py       各役割のプロンプト（ここを編集すればチームの性格が変わる）
studio/llm.py           Gemini / OpenAI / Anthropic / 互換API クライアント
studio/discord_bot.py   Discord UI（スレッド・Webhook・承認ボタン）
studio/tester.py        静的チェック＋Playwrightでの実行テスト
studio/assets.py        WAVシンセサイザー
studio/workspace.py     ファイル操作・git
studio/mock.py          APIキー不要のモックAI
```

## 拡張アイデア

- スクリーンショットをマルチモーダルモデルに見せて見た目をレビュー
- GitHub Pages で各スプリントのビルドを自動公開し、Discordにリンク投稿
- タスクの並列実行（アート/サウンド/コードを同時進行）
