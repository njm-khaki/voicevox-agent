# VOICEVOX Agent オンボーディング資料

新しくこのプロジェクトに参加する開発者向けの案内です。全体像から開発・検証・デプロイまでの流れをまとめています。詳細仕様は各設計書が正本です。

## 1. プロジェクト概要

使っていないWindows PC（Ubuntu 26.04 LTS）にスピーカーを接続し、家庭内LANで動かす自宅向け音声エージェントです。できることは主に3つあります。

- **読み上げ**: Web画面で指定したプロンプトを Gemini API で原稿化し、VOICEVOX で音声化してサーバーPCのスピーカーから再生する。文章をそのまま読む「直接読み上げモード」もある
- **毎朝の目覚まし**: 毎日7:00に挨拶と主要ニュースを自動で読み上げる。全オーナー端末が外出中の日は実行しない
- **入退室アナウンス**: 登録端末（スマホ等）の在席をARPスキャンで監視し、「いってらっしゃい」「おかえり（外出時間つき）」を読み上げる。履歴と日別外出時間グラフも画面で確認できる

前提として、**家庭内LAN専用**です。認証は実装していないため、インターネットへ直接公開してはいけません。

## 2. 全体像

Docker Compose で3つのコンテナを動かします。

| コンテナ | 役割 |
|---|---|
| `voicevox-engine` | VOICEVOX Engine（音声合成）。`127.0.0.1:50021` のみ公開し、LANへ出さない |
| `voicevox-agent-api` | FastAPI。文章生成・合成・再生・スケジューラ・入退室監視。ARP監視のため host ネットワークで動作 |
| `voicevox-agent-web` | nginx + React SPA（読み上げ／端末登録／入退室履歴の3タブ）。`/api/`・`/docs`・`/openapi.json` をAPIへプロキシ |

処理の流れは「Web → API（実行キュー＋状態マシン）→ Gemini生成／VOICEVOX合成 → スピーカー再生 → 音声ファイル削除」です。構成図は [README](../README.md) と `docs/architecture.png`、状態遷移図は `docs/state-machine.png`（API）と `docs/web-state-machine.png`（Web）を参照してください。

## 3. リポジトリ構成

```text
voicevox-agent/
├── api/
│   ├── app/
│   │   ├── main.py          # FastAPI生成・lifespan・ルーター登録のみ
│   │   ├── config.py        # 環境変数からの設定読み込み (Settings)
│   │   ├── runtime.py       # 実行時依存の束 (Runtime)。lifespanで生成し各所へ渡す
│   │   ├── schemas.py       # APIのリクエスト/レスポンスモデル
│   │   ├── prompts.py       # 話し方プロファイル・読み上げルール・定型文
│   │   ├── state_machine.py # ジョブ状態マシンと実行キュー
│   │   ├── services/        # 生成・合成・再生・話者解決・ワーカー・スケジューラ・入退室監視（presence/ パッケージ）
│   │   └── routes/          # HTTPエンドポイント (announcements / devices)
│   └── tests/               # pytest（モックサーバー含む）
├── web/
│   ├── src/
│   │   ├── main.tsx         # 読み上げ画面
│   │   ├── devices.tsx      # 端末登録画面
│   │   ├── history.tsx      # 入退室履歴画面
│   │   ├── charts.tsx       # 日別外出時間・外出時間帯グラフ（色分け・凡例・レーン分割）
│   │   ├── announceMachine.ts / loadMachine.ts / stateMachine.ts  # XState の状態管理
│   │   └── api/             # OpenAPI から生成した型とクライアント
│   └── tests/               # vitest
├── docs/                    # 設計書・図・説明画像
├── scripts/                 # テスト実行・疎通確認スクリプト
├── docker-compose.yml
└── .env.example
```

## 4. 開発環境のセットアップ

必要なものは Node.js 24 系と Python 3.12〜3.14 です（本番コンテナは 3.12、ホストのテストは 3.14 でも可）。実機（スピーカー・実LAN・実APIキー）がなくても、モック可能な機能を検証できます。実機の音声経路・ARPスキャン・再起動跨ぎなど自動化対象外の項目は手動確認とします（[テスト戦略](test-strategy.md) §7）。

```bash
# バックエンドテスト（専用venvを作って pytest + mypy）
./scripts/run-tests.sh

# Webテスト（vitest。node_modules がなければ npm ci する）
./scripts/run-web-tests.sh

# Webの型チェック込みビルド
cd web && npm run build
```

画面を触って確認したい場合は、モックサーバー＋API＋Vite開発サーバーを起動します。

```bash
# 1. モックVOICEVOX / Gemini（50121 / 50122番ポート）
.venv-test/bin/python api/tests/mock_servers.py

# 2. API（モックへ向ける）
cd api && VOICEVOX_URL=http://127.0.0.1:50121 GEMINI_API_KEY=test \
  GEMINI_BASE_URL=http://127.0.0.1:50122 SCHEDULE_ENABLED=false \
  PRESENCE_ENABLED=false PRESENCE_DB_PATH=/tmp/dev.db PLAYBACK_COMMAND=true \
  ../.venv-test/bin/python -m uvicorn app.main:app --port 8000

# 3. Web（/api は localhost:8000 へプロキシされる）
cd web && npx vite --port 5173 --host 127.0.0.1
```

APIの定義を変更したら、Web側の型を再生成します（正本は OpenAPI）。

```bash
# API起動中に
cd web && npm run generate:api   # src/api/schema.d.ts が再生成される
```

## 5. コードの読み方

- **ジョブのライフサイクル**は `state_machine.py` が正本です。pending → generating → synthesizing → playing → cleaning → completed / failed と遷移し、不正な遷移は例外で即座に失敗します。音声ファイルの削除は cleaning 状態で保証されます
- **読み上げの入口**は `POST /api/v1/announcements`（202受理＋ポーリング）。`prompt`（AI生成）と `text`（直接読み上げ）は排他で、`mode` フィールドで区別します。入退室の定型文も同じリソースを通ります（`source` で投入元を区別）
- **プロンプト設計**は3層（話し方／読み上げ規則／依頼内容）で、`prompts.py` の `CHARACTER_PROFILES` にキャラクター別の口調を定義しています
- **入退室監視**は `services/presence/` パッケージ（tracker=在席判定の純ロジック、scan=ARPスキャン、store=SQLite永続化・集計、monitor=監視ループ）。不在180秒で退出確定、2回連続検出で入室確定というデバウンスがあります
- **APIの依存関係**は routes → services → 外部（Gemini / VOICEVOX / 再生コマンド / ARP）の一方向です。設定・HTTPクライアント・キュー・永続化は lifespan で `Runtime` に束ねてサービスへ渡し、モジュールグローバルに状態を持ちません。設定値は `config.py` の `Settings` 経由で参照します
- **Webの状態管理**は XState v5 です。XState が黙って無視する不正遷移は `sendChecked` が例外に変換します。フォーム入力値そのものは状態マシンの対象外です

設計判断の経緯は [ADR](adr.md) に集約されています。特に ADR-014（分割合成）、ADR-019（途中終了の失敗扱い）、ADR-022（XState採用）、ADR-023（直接読み上げ）、ADR-024（オーナーゲート）、ADR-026（判断・状態・境界）は現在の挙動を理解するうえで重要です。

## 6. 設計原則

- **状態は状態マシンで管理し、不正遷移は隠さない**。API側もWeb側も同じ方針です。エラー表示の判定をメッセージ文字列の部分一致で行わないこと
- **判断は材料がそろった場所で一度だけ完結させる**（ADR-026）。サービス層は HTTP を知らず失敗を `AnnounceError` で表し、HTTP変換は routes / worker が担います。ジョブの mode は投入時点で確定し、表現側で再判定しません。永続化層は型付きレコード（`DeviceRecord` / `OwnerStatus`）を返し、受け手に dict や 0/1 の解釈をさせません。レビューでは「この判断はどこで終わっているか」「境界の向こうで再判定していないか」を確認します
- **話者は既定で毎回ランダム**。固定は環境変数（`DEFAULT_SPEAKER_ID`、`SCHEDULE_SPEAKER_NAME`、`PRESENCE_SPEAKER_NAME`）でのみ行います
- **安全側に倒す**。オーナー未登録・在席状態不明・監視無効のときは目覚ましを実行します（鳴らない失敗より、余分に鳴る失敗を選ぶ）
- **生成文を途中で切って読み上げない**。Geminiの途中終了（トークン上限・セーフティ停止）は失敗として扱います
- **外部依存はモック化してテストする**。実サービス・実スピーカーに接続しないと検証できない変更は、検証範囲を明示してください

## 7. 機能追加の手順

1. APIを変更する場合は、まず [API設計書](api-design.md) の方針（リソース設計、ステータスコード）に沿って設計し、実装とテストを追加する
2. OpenAPIからWeb側の型を再生成する（`npm run generate:api`）
3. Web画面を実装し、純粋関数に切り出せるロジックは単体テストを書く
4. バックエンド・Web両方のテストと型チェックを通す（終了コードを直接確認すること。出力のgrepで成功判定しない）
5. ドキュメントを更新する（README、基本設計書の機能要件、詳細設計書、API設計書の変更履歴、必要ならADRと図）
6. バージョンを上げる場合は、API（`main.py`）・README・設計書ヘッダー・`web/package.json`（lockfile含む）を揃える。GitHubリポジトリ直下のREADMEも同じ内容に更新する

## 8. デプロイと運用

```bash
cd ~/voicevox-agent
cp .env.example .env
nano .env          # GEMINI_API_KEY を必ず設定する
chmod 600 .env
docker compose up -d --build
bash scripts/smoke-test.sh
```

- 状態確認は `GET /health`（依存先・キュー・スケジュール・オーナーゲート状態）と `docker compose logs -f api` が入口です。ただし `/health` は音声経路（PulseAudio）までは確認しません
- 端末登録・在席状態・入退室履歴は名前付きボリューム `voicevox-agent-data` の SQLite に保存されます。ボリュームを消すと全て初期化されます
- 配布用zipを作る場合は、ファイル644／ディレクトリ755／`scripts/*.sh` 755にパーミッションを正規化し、全エントリを確認してから渡してください（権限が絞られたファイルは非rootのコンテナユーザーが読めず、起動ループの原因になります）

## 9. ハマりどころ

過去に実機で起きた障害と教訓です。同じ轍を踏まないために共有します。

- **非rootコンテナの落とし穴**: zip内のファイル権限、名前付きボリュームの所有権、`cap_add` のケイパビリティが非rootプロセスに届かない問題（ARPスキャンには `setcap cap_net_raw+ep` が必要）が連鎖しました。rootで動く検証環境では見逃しやすいので、権限まわりは実機条件で確認してください
- **PulseAudioソケットの陳腐化**: ホストのセッション再起動で、コンテナにマウントした音声ソケットが古くなり再生が失敗します。対策として `loginctl enable-linger` を有効化済みです。再発したら `docker compose restart api` で復旧します
- **ランダムMAC**: スマホのWi-Fi用MACアドレスがランダム化・ローテーションすると入退室検出が静かに壊れます。オーナー端末は固定MAC設定を前提にしてください
- **思考系モデルのトークン消費**: gemini-4-hydrogen 等は思考トークンも出力予算を消費します。`GEMINI_MAX_OUTPUT_TOKENS` の既定は16384、`GEMINI_THINKING_LEVEL=MEDIUM` がコストと品質のバランス点です
- **Chromeのローカルネットワーク権限**: 別端末のChromeから開けない場合は、サーバー側ではなくブラウザの権限設定が原因のことがあります

## 10. まず読む順番

1. [README](../README.md) — 概要・クイックスタート・運用
2. [基本設計書](design.md) — 目的・機能要件・構成・画面
3. [詳細設計書](detailed-design.md) — 状態マシン・キュー・プロンプト・スケジューラ・入退室管理
4. [API設計書](api-design.md) — リソース設計とエンドポイント仕様
5. [ADR](adr.md) — 主要な設計判断の根拠と代替案
6. [テスト戦略](test-strategy.md) — テストの階層と運用ルール
7. [DB設計書](database-design.md) — テーブル定義とライフサイクル

利用者向けの説明は [使い方ガイド](user-guide.png)、機能の一覧は [機能説明画像](features.png) を参照してください。

## 11. 用語集

| 用語 | 意味 |
|---|---|
| アナウンス | 読み上げジョブのリソース。投入元（`source`）と方式（`mode`）を持つ |
| オーナー端末 | 目覚ましの実行可否を決める端末。全オーナー外出中は目覚ましを実行しない |
| オーナーゲート | 目覚まし発火時にオーナー在席を判定する仕組み。状態は `/health` の `schedule.owner_gate` で確認できる |
| 定型文ジョブ | Gemini生成を介さず、決まった文面を合成するジョブ（入退室・直接読み上げ） |
| 分割合成 | 長文を文境界で分割して順に合成し、WAVを連結する方式 |
| 在席トラッカー | 検出結果から入室・退出を確定するデバウンス付きの純ロジック |
