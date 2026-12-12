# VOICEVOX Agent 基本設計書

| 項目 | 内容 |
|---|---|
| 対象システム | VOICEVOX Agent v2.10.2 |
| 作成日 | 2026-12-08 |
| 関連資料 | [詳細設計書](detailed-design.md) / [API設計書](api-design.md) / [DB設計書](database-design.md) / [設計判断記録](adr.md) / [構成図](architecture.png) |

## 1. 目的と範囲

自宅内の固定IPで運用する単一ユーザー向けの音声エージェント基盤を構築する。Web画面で入力したプロンプトから AI が読み上げ原稿を生成し、VOICEVOX で音声合成して、サーバーPCに接続したスピーカーから再生する。加えて、毎朝の目覚まし＋ニュース読み上げと、家族の帰宅・外出に対する挨拶（入退室アナウンス）を、同じ基盤の上で自動実行する。

対象範囲はサーバーPC上で動作する Docker Compose 一式（Web / API / VOICEVOX Engine）と、その設定・運用手順までとする。Ubuntu のインストール自体や家庭内ネットワーク機器の設定は範囲外（前提条件として扱う）。

## 2. 機能要件

| ID | 要件 | 実装 |
|---|---|---|
| FR-01 | Web画面でプロンプトとキャラクターを指定して読み上げを依頼できる（キャラクターは省略でき、その場合は毎回ランダムに選ばれる） | 読み上げ画面、`POST /api/v1/announcements` |
| FR-02 | AIがキャラクターの話し方に沿った、読み上げ可能な原稿を生成する | Gemini API、3層プロンプト設計（詳細設計 §3） |
| FR-03 | 最新情報が必要な話題はWeb検索に基づいて生成する | Google検索グラウンディング（既定ON） |
| FR-04 | 生成音声をサーバー側スピーカーで再生し、再生後に音声ファイルを削除する | 状態マシンの CLEANING 状態で保証（詳細設計 §1） |
| FR-05 | 複数の依頼は受け付け順に1件ずつ再生する（上限なし） | 無制限 FIFO 実行キュー（詳細設計 §2） |
| FR-06 | 依頼の進捗（生成中・再生中など）を画面で確認できる | アナウンスリソースの状態をポーリング表示 |
| FR-07 | 毎朝7:00に目覚ましと主要ニュースを自動で読み上げる（話者は毎回ランダム） | API内蔵スケジューラ（詳細設計 §4） |
| FR-08 | 端末のMACアドレスと氏名をWeb画面から登録・変更・削除できる | 端末登録画面、デバイスAPI（フルCRUD） |
| FR-09 | 登録端末の在席を監視し、退出・入室を音声で知らせる。入室時は外出時間を伝える | ARPスキャン＋在席トラッカー（詳細設計 §5） |
| FR-10 | 端末登録・退出時刻はコンテナを停止しても保持される | SQLite＋名前付きボリューム（DB設計書） |
| FR-11 | API仕様を Swagger / OpenAPI で公開し、Webクライアントはそれに基づいて生成する | `/docs`、`/openapi.json`、`openapi-typescript` 生成クライアント |
| FR-12 | 長い生成文でも合成に失敗しないよう、文境界で分割して順に合成し、連結して再生する | 分割合成（詳細設計 §2、ADR-014） |

## 3. 非機能要件

| ID | 要件 | 方針 |
|---|---|---|
| NFR-01 | 可用性 | VOICEVOX Engine は `restart: unless-stopped` で常駐。API/Web も Compose で再起動可能 |
| NFR-02 | 堅牢性 | ジョブのライフサイクルを状態マシンで管理し、不正遷移を例外で検出。処理タイムアウト（既定600秒）でハングを打ち切る |
| NFR-03 | リソース保全 | 音声ファイルは順番が来て初めて生成し、再生・失敗・タイムアウトのいずれでも必ず削除する |
| NFR-04 | セキュリティ | VOICEVOX Engine はホスト内（127.0.0.1）のみ公開し LAN に出さない。Gemini APIキーは `.env`（パーミッション 600 推奨）で管理し、URLに含めない。認証は実装しないため、家庭内LAN限定で運用しインターネットへ直接公開しない |
| NFR-05 | 運用性 | `/health` で依存先の状態・キュー待ち件数・処理中ジョブ・スケジュール設定を一括確認できる |
| NFR-06 | 移植性 | ハードウェア固有の依存はホストの PulseAudio ソケットと LAN のみ。再生コマンドは設定で差し替え可能 |
| NFR-07 | テスト可能性 | 外部依存（VOICEVOX / Gemini / 再生コマンド）をモック化し、実サービスに接続せず全機能を自動テストできる（バックエンド87件、Web 15件） |

## 4. システム構成

![構成図](architecture.png)

| コンポーネント | 技術 | 責務 |
|---|---|---|
| Webコンテナ | nginx + React / TypeScript (SPA) | 画面提供（読み上げ／端末登録／入退室履歴）。`/api/`・`/docs`・`/openapi.json` を API へプロキシ |
| APIコンテナ | Python + FastAPI（hostネットワーク） | 依頼の受理と状態管理、文章生成の指示、音声合成の仲介、サーバー側再生と削除、スケジューラ、在席監視、永続化 |
| VOICEVOX Engineコンテナ | 公式イメージ `voicevox/voicevox_engine:cpu-latest` | 音声合成。127.0.0.1:50021 のみ公開 |
| ホスト音声基盤 | PulseAudio / PipeWire | APIコンテナがソケット共有で `paplay` 再生し、接続スピーカーへ出力 |
| 外部サービス | Gemini API | 読み上げ原稿の生成（Google検索グラウンディング対応） |
| 永続化データ | SQLite（名前付きボリューム `voicevox-agent-data`） | 端末登録・在席状態・退出時刻・入退室履歴 |

APIコンテナが host ネットワークを使うのは、LAN内の端末を ARP で監視するためである（判断根拠は ADR-007）。

## 5. 処理フロー（読み上げ）

```mermaid
sequenceDiagram
    actor U as 利用者
    participant W as Web (nginx)
    participant A as API
    participant G as Gemini API
    participant V as VOICEVOX Engine
    participant S as スピーカー
    U->>W: プロンプト＋キャラクターを送信
    W->>A: POST /api/v1/announcements
    A->>V: 話者の検証 (GET /speakers)
    A-->>W: 202 Accepted + Location
    loop 1秒間隔でポーリング
        W->>A: GET /api/v1/announcements/{id}
        A-->>W: 現在の状態
    end
    A->>G: 原稿生成（話し方＋読み上げ規則＋依頼）
    A->>V: /audio_query → /synthesis を文単位の断片ごとに繰り返し、WAVを連結
    A->>S: paplay で再生
    A->>A: WAVを削除し completed へ遷移
```

入退室アナウンスは文章生成を経由せず定型文を使う。定期タスクは文章生成を経由する。いずれも同じ実行キューと同じ状態遷移を通り、`source` 属性で区別する。

## 6. 画面設計

| 画面（タブ） | 主な要素 |
|---|---|
| 読み上げ | 話題プリセット（8種、選択でプロンプトへ反映・編集可）、プロンプト入力、キャラクター選択（既定は「ランダム」）、Web検索ON/OFF、実行ボタン、進捗表示、生成テキスト表示。URLクエリ `?prompt=` `&speaker_id=` `&topic=` で初期値を指定可能 |
| 入退室履歴 | 入室・退出の一覧（新しい順）、端末ごとの絞り込み、入室時の外出時間表示。削除済み端末の履歴も表示される |
| 端末登録 | 登録フォーム（MACアドレス＋氏名、入力バリデーション付き）、登録済み端末の一覧（氏名／MAC／在席状態／退出時刻）、氏名のインライン編集、削除（確認ダイアログ付き） |

画面のデザインは `web/src/styles.css` で一元管理する。グリーン基調のアクセントカラー、カード型レイアウト、ピル型タブを基本とし、色は CSS 変数で定義して OS のダークモード設定（`prefers-color-scheme`）に追従する。コンポーネント内にスタイルを直書きせず、クラスで適用する。

## 7. 設定項目（環境変数）

| 変数 | 既定値 | 説明 |
|---|---|---|
| `GEMINI_API_KEY` | （必須） | Gemini APIキー |
| `GEMINI_MODEL` | `gemini-3.8-flash` | 文章生成モデル。キーごとに利用可否が異なるため事前確認スクリプトを用意 |
| `MAX_TEXT_CHARS` | 1000 | 生成テキストの上限（文の途中で切らない。文末が手前の場合は次の文末まで延長する） |
| `SYNTHESIS_CHUNK_CHARS` | 100 | 合成1回あたりの上限文字数。長文は文境界で分割して順に合成する |
| `DEFAULT_SPEAKER_ID` | 未設定（ランダム） | 話者の既定を固定する場合のスタイルID |
| `JOB_TIMEOUT_SEC` | 600 | ジョブ処理時間の上限（キュー待ち時間は含まない） |
| `SCHEDULE_ENABLED` / `SCHEDULE_TIME` / `SCHEDULE_TIMEZONE` | true / 07:00 / Asia/Tokyo | 定期タスクの有効化・時刻・タイムゾーン |
| `SCHEDULE_SPEAKER_NAME` / `SCHEDULE_SPEAKER_STYLE` | 未設定（ランダム） | 定期タスクの話者の固定。設定した場合のみ名前＋スタイルで解決して固定する |
| `PRESENCE_SPEAKER_NAME` | 未設定（ランダム） | 入退室アナウンスの話者の固定 |
| `PRESENCE_ENABLED` | true | 入退室監視の有効化 |
| `PRESENCE_SCAN_INTERVAL_SEC` | 20 | ARPスキャンの実行間隔（秒） |
| `PRESENCE_SCAN_ENGINE` | arp-scan | スキャン方式（arp-scan バイナリ／自前実装 python） |
| `PRESENCE_LEAVE_AGING_SEC` / `PRESENCE_RETURN_CONFIRM_SCANS` | 180 / 2 | 退出確定までの不在継続時間（秒）と、入室確定までの連続検出回数 |
| `PRESENCE_SUBNET` | （自動検出） | 監視対象サブネットの上書き |
| `WEB_PORT` | 8080 | Webの公開ポート |
| `CORS_ORIGINS` | http://localhost:5173 | 開発用CORS許可オリジン（通常は同一オリジン経由で不要） |

## 8. 前提・制約・未検証事項

- サーバーPCは Ubuntu 26.04 LTS（GUI）、固定IP、Wi-Fi または有線で家庭内LANに接続されていること
- GUI自動ログインが有効でホストの音声セッションが起動していること。自動スリープは無効化されていること（7:00の定期タスクと在席監視の前提）
- Web から API へのプロキシは `host.docker.internal:host-gateway` を利用するため Docker 20.10 以降が必要
- スマホが Wi-Fi ごとにランダムMACを使う設定の場合、そのネットワーク用のMACを登録する必要がある。接続ごとにMACが変わる端末は検出できない
- 実機検証の状況（2026-12-09時点）: 実LANでのARP検出（arp-scan方式・在席/退出/入室の往復）、実スピーカー再生、実キーでのGemini疎通（gemini-3.8-flash / gemini-4-hydrogen）は確認済み。毎朝7:00の定期実行の本番発火は未確認であり、実機確認手順は README のデプロイ手順に従う
