# VOICEVOX Agent

![VOICEVOX Agent の紹介イメージ](voicevox-agent/docs/intro.png)

Webアプリで指定したプロンプトの文章を Gemini API で生成し、VOICEVOX で音声化して、**サーバーPCに接続したスピーカーから再生**する自宅向け音声エージェントです。再生が終わると音声ファイルは自動で削除されます。

できることは3つあります。

- **読み上げ**: プロンプトとキャラクターを指定すると、そのキャラクターの話し方で原稿を生成して読み上げます。文章をそのまま読み上げる「直接読み上げモード」もあります（Gemini生成を介さないため、待ち時間・APIコスト・言い回しのブレがありません）
- **毎朝の目覚まし**: 毎日7:00に、挨拶と今日の主要ニュースを自動で読み上げます（話者は毎回ランダムなキャラクター）。オーナー端末を登録すると、全オーナー端末が外出中の日は目覚ましを実行しません
- **入退室アナウンス**: 登録した端末（スマホ等）の在席を監視し、「いってらっしゃい」「おかえり（外出時間つき）」を自動で読み上げます（話者は毎回ランダムなキャラクター）

現在のバージョン: API **v2.18.2**

![VOICEVOX Agent の機能説明](voicevox-agent/docs/features.png)

## デモ

![Web画面のデモ](voicevox-agent/docs/demo.gif)

（実際のWeb画面を操作した録画です。撮影時はモックのVOICEVOX／Geminiに接続しているため、音声と生成文はダミーのものです）

## 設計資料

- [オンボーディング資料](voicevox-agent/docs/onboarding.md) — 新規参加者向けの全体像・開発手順・設計原則・ハマりどころ
- [利用者向け使い方ガイド](voicevox-agent/docs/user-guide.png) — 家族向けの説明書画像（編集用SVG: `voicevox-agent/docs/user-guide.svg`）
- [基本設計書](voicevox-agent/docs/design.md) — 目的・要件・構成・画面・設定項目
- [詳細設計書](voicevox-agent/docs/detailed-design.md) — 状態マシン、実行キュー、プロンプト設計、スケジューラ、入退室管理
- [API設計書](voicevox-agent/docs/api-design.md) — リソース設計とエンドポイント仕様（正本は OpenAPI）
- [DB設計書](voicevox-agent/docs/database-design.md) — SQLite テーブル定義とライフサイクル
- [設計判断記録（ADR）](voicevox-agent/docs/adr.md) — 主要な設計判断の根拠と代替案
- [テスト戦略](voicevox-agent/docs/test-strategy.md) — テストの階層、モック方針、E2E、自動テストの対象外と手動確認

## クイックスタート

Ubuntu と Docker の準備ができている場合は、この順で起動できます（初回は「1. 環境構築手順」から実施してください）。

```bash
cd ~/voicevox-agent
cp .env.example .env # GEMINI_API_KEY を設定し、chmod 600 .env
./scripts/check-gemini-key.sh # キーとモデルを先に確認（終了コード 0 が正常）
docker compose up -d --build
bash scripts/smoke-test.sh # /health と話者一覧を確認
```

ブラウザで `http://<固定IP>:8080/` を開けば使えます。

## 構成

![構成図](voicevox-agent/docs/architecture.png)
（編集用SVG: `voicevox-agent/docs/architecture.svg`）

```mermaid
flowchart LR
U[利用者<br/>スマホ / PCブラウザ] -->|① HTTP:8080| W
subgraph S["サーバーPC: Ubuntu 26.04 LTS GUI / 固定IP 192.168.1.50 / Docker Compose"]
W[Web: nginx + React SPA（3タブ画面）<br/>:8080 配信・プロキシ] -->|② POST /announcements（202）→状態ポーリング| A[API: FastAPI:8000<br/>3層プロンプト / 状態マシン / 実行キュー / 毎朝7:00目覚まし（話者ランダム／全オーナー外出時はOFF） / 入退室監視（arp-scan）]
A -->|④ /audio_query → /synthesis（文単位で分割）| V[VOICEVOX Engine<br/>:50021 ホスト内のみ]
A -->|⑤ paplay 再生| P[ホスト PulseAudio / PipeWire] -->|⑥ 音声出力| SP[スピーカー]
A -->|状態保存| D[(永続データ: voicevox-agent-data<br/>デバイス / 退出時刻 / 履歴)]
A -.->|⑦ ARPスキャンで監視| L[家庭内LANの登録端末]
end
A -->|③ generateContent<br/>Google検索グラウンディング 既定ON| G[Gemini API<br/>外部（思考系モデル対応）]
```

主要な決定事項（根拠の詳細は [設計判断記録](voicevox-agent/docs/adr.md)）:

| 項目 | 決定 |
|---|---|
| 音声の再生場所 | サーバー側（APIコンテナ → ホストの PulseAudio/PipeWire → スピーカー）。ブラウザ再生ではタブを閉じた時点で「再生完了後に削除」を保証できないため |
| 音声ファイルの削除 | 状態マシンの `CLEANING` 状態で必ず実行。再生失敗・タイムアウト時も同じ経路を通る |
| 同時リクエスト | 無制限の実行キュー（FIFO）に積み、ワーカーが1件ずつ処理する。音声ファイルは処理時に初めて作るため、キューに溜まるのは小さなジョブ情報のみ |
| APIサーバー | Python + FastAPI。Swagger UI（`/docs`）と OpenAPI JSON（`/openapi.json`）を自動公開 |
| Webクライアント | React + TypeScript。API呼び出しは OpenAPI から生成した型（`openapi-typescript` + `openapi-fetch`）を使用。画面スタイルは `web/src/styles.css` で一元管理し、OSのダークモード設定に追従する |
| VOICEVOX Engine | 公式イメージ `voicevox/voicevox_engine:cpu-latest`、常駐（`restart: unless-stopped`）。ポートは `127.0.0.1:50021` のみ公開し LAN へ晒さない |
| APIのネットワーク | `network_mode: host`（LAN監視のため）。Webからは `host.docker.internal` 経由で接続 |
| 永続化 | デバイス登録・退出時刻・入退室履歴を SQLite + 名前付きボリューム（`voicevox-agent-data`）に保存 |

## 使い方

主要URL（固定IPを `192.168.1.50` とした場合）:

- Webアプリ: `http://192.168.1.50:8080/`
- Swagger UI: `http://192.168.1.50:8080/docs`
- OpenAPI JSON: `http://192.168.1.50:8080/openapi.json`
- ヘルスチェック: `http://192.168.1.50:8000/health`

### 読み上げ

1. Webアプリの「読み上げ」タブを開く
2. モードを選ぶ。「AI生成」はプロンプトから原稿を作って読み上げ、「直接読み上げ」は入力した文章をそのまま読み上げます（定型の連絡などに。Gemini生成を介さないため速く、言い回しもぶれません）
3. AI生成では、話題チップ（ニュース・天気・スポーツ・市況・今日は何の日・健康・雑学・励まし）を選ぶとプロンプト欄にテンプレートが入るので、必要なら編集する（天気は地域名を自分の地域に書き換える）。もちろん自由にプロンプトを書いてもよい
4. キャラクターを選ぶ（既定は「ランダム」で、毎回キャラクターが変わります。固定したい場合だけ一覧から選ぶ）
5. 「生成して読み上げる」（直接読み上げでは「読み上げる」）を押す。進捗（キュー待ち／文章生成中／音声合成中／再生中）が表示され、完了すると読み上げた文章が表示される
6. Web検索（グラウンディング）は既定でON。モデルの知識だけで答えさせたい場合のみチェックを外す

直接読み上げの文章は最大2000文字です。長文を低速（speed_scale を下げる等）で読むと処理タイムアウト（既定600秒）に達して途中で失敗することがあります。

URLクエリで初期値を指定することもできます: `http://<固定IP>:8080/?prompt=<指示>&speaker_id=<style id>&topic=<話題id>`（直接読み上げは `?text=<文章>` で、そのモードで開きます）

### 端末登録（入退室管理）

1. 「端末登録」タブで、スマホ等の MACアドレスと氏名を登録する
2. 登録済み端末は一覧で在席状態（在室中／外出中／未確認）と退出時刻を確認できる。氏名の変更（インライン編集）と削除（確認ダイアログ付き）もここから行う
3. 「入退室履歴」タブでは、入室・退室の履歴を新しい順に50件ごとのページングで確認できます（端末・期間（開始日・終了日）での絞り込み対応。入室時は外出時間も表示。削除した端末の履歴も残ります）。上部には日別外出時間の棒グラフと外出時間帯グラフ（縦軸が時刻0:00〜24:00・横軸が日付）が表示され、どちらも端末ごとに色分けされて凡例つきです（同一時間帯に複数端末が外出していても、日付の列を端末ごとのレーンに分けて全端末が見えます）。期間未指定時は直近30日分、フィルタに連動して切り替わります。日付を跨ぐ外出は日ごとに分割して計上され、各日の数値や時間帯はグラフにマウスを重ねる（スマホはタップ）とツールチップで確認できます
4. **MACアドレスの注意**: スマホは Wi-Fi ごとにランダムMACを使う設定が既定の場合があります。自宅Wi-Fiに接続した状態で端末に表示される「このネットワーク用のMACアドレス」を登録してください。接続ごとにMACが変わる設定だと検出できません

## 仕組みの要点

詳細は [詳細設計書](voicevox-agent/docs/detailed-design.md) を参照してください。

### 状態管理と実行キュー

ジョブのライフサイクルは `api/app/state_machine.py` のステートマシンで管理します。

![読み上げジョブ状態遷移図](voicevox-agent/docs/state-machine.png)

Webクライアント側は XState v5 で状態を管理します。読み上げ画面のジョブ進捗は `web/src/announceMachine.ts`（idle → submitting → polling → completed / failed）、一覧取得は `web/src/loadMachine.ts` の取得状態マシン（loading / ready / error）で表します。XState が既定で黙って無視する不正な遷移は、`web/src/stateMachine.ts` の `sendChecked` が `InvalidTransitionError` で即座に検出します。エラー表示の判定はメッセージ文字列ではなく状態そのもので行います。マシン定義は Stately の VS Code 拡張で可視化・シミュレーションできます（公式ドキュメント上、拡張は XState v5 を完全にはサポートしていない点に注意）。

![Webクライアント状態遷移図](voicevox-agent/docs/web-state-machine.png)

- 許可されていない遷移は `InvalidTransitionError` として即座に検出します（処理順序の組み立てミスを隠さない）
- 受け付けたジョブは実行キューにすべて積まれ（上限なし）、ワーカーが FIFO で1件ずつ処理します。管理の唯一の情報源はカウンタではなくジョブ登録簿です
- アナウンスはリソースとして扱います: `POST /api/v1/announcements` は **202** で即座に受理を返し、状態は `GET /api/v1/announcements/{id}` で取得します。完了済みジョブは直近100件まで履歴に保持され、一覧 `GET /api/v1/announcements` でも確認できます。定期タスクと入退室のアナウンスも同じリソースとして記録されます（`source` で投入元を区別）
- ジョブの**処理時間**にタイムアウト（`JOB_TIMEOUT_SEC`、既定600秒）があり、固まった処理がキューを止め続けません（キュー待ち時間は含めません）。タイムアウト時は再生プロセスも終了させます
- 起動時に前回異常終了時の残留WAVも掃除します

### プロンプト設計

Gemini への入力は、Webの入力をそのまま渡さず、API側で3層に分離して組み立てます。

| 層 | 内容 |
|---|---|
| 話し方 (system) | 選択されたキャラクターを VOICEVOX の話者一覧から解決し、キャラ別プロファイル（語尾・一人称・口調。例: ずんだもん=一人称「ボク」・語尾「〜なのだ」、四国めたん=一人称「あたし」・語尾「〜わ」）とスタイル名を指定する。プロファイルは `api/app/prompts.py` の `CHARACTER_PROFILES` で管理し、未登録キャラは汎用指定にフォールバックする |
| 読み上げルール (system) | 口語体必須、本文のみ出力、見出し・箇条書き・マークダウン禁止、絵文字・記号・括弧書き（ト書き）禁止、英字略語はカタカナ読みへ、数字・日付は読み上げて自然な表記、一文は短く、など「回答をそのまま音声合成に投げて話せる」ための制約 |
| 依頼内容 (user) | ユーザー入力は `` として明示的に区切って渡し、「その文面自体を原稿に含めない」ことを指示する |

副次的な効果として、話者解決を生成前に行うため、不正な `speaker_id` は Gemini を呼ぶ前に 400 で弾かれます。

### 定期タスク（毎朝の目覚まし）

API内蔵のスケジューラが、毎日 **7:00（日本時間）** にジョブを実行キューへ自動投入します。

- 話者: **毎回ランダム**（キャラクターごとに「ノーマル」スタイルから1人を選出）。固定したい場合は `.env` の `SCHEDULE_SPEAKER_NAME` に話者名を指定する（名前+スタイルで解決するためIDの変更にも追随）
- 内容: 目覚ましの挨拶＋今日の主要ニュース3つ＋応援の言葉。ニュースのため検索グラウンディングは常時ON
- 前提: その時刻にサーバーPCが起動し、コンテナが動いていること（自動ログイン有効・スリープ無効は環境構築手順のとおり）
- コンテナ再起動が7:00から10分以内なら、その日分を遅れて実行します（グレース）。それ以上過ぎていたら翌日から
- VOICEVOXが一時的に応答しない場合は5分間隔で最大3回再試行し、それでも無理ならその日はスキップしてログに残します
- **不在時OFF**: 端末登録で「オーナー端末」にした端末（複数可）が全て外出中の場合、その日の目覚ましは実行されません。オーナー端末が未登録なら従来どおり毎日実行します。状態未確認のオーナー端末がある場合も、鳴らなさすぎを避けるため実行します。帰宅後に遅れて鳴ることはありません
- 状態は `GET /health` の `schedule`（オーナーゲート状態 `owner_gate` を含む）で確認できます
- 移行注意: 旧バージョンの `.env` で `SCHEDULE_SPEAKER_NAME=ずんだもん` を設定済みの場合は、話者は固定のままになります。ランダムにしたい場合はその行を削除するかコメントアウトしてください

設定は `.env` で変更できます: `SCHEDULE_TIME`（時刻）、`SCHEDULE_PROMPT`（文面の指示）、`SCHEDULE_ENABLED=false`（無効化）。

### 入退室管理

- 検出: APIコンテナが **arp-scan**（ホスト側での確認にも使うツール）でサブネット内を20秒ごとにスキャンし、登録MACの有無を見ます。ping ではなく ARP なのは、スリープ中のスマホでも ARP には応答しやすいためです。arp-scan が使えない環境では自前実装のARPスキャンに自動で切り替わります
- 退出判定: **3分間（エージング時間）見えなければ退出**（スキャン回数ではなく時間で判定するため、スリープ中のスマホの無応答が数分続かない限り誤判定しません）。退出時刻は**最初に見えなかった時刻**を記録します
- 入室判定: **2回連続で見えたら入室**（最大で約20秒遅れますが、電波の揺らぎで入退室を繰り返すフラッピングを防ぎます）。退出時刻から外出時間を算出し、分単位に切り捨てて読み上げます（365日以上は「約◯年」表記）
- アナウンス（話者は毎回ランダム、定型文をそのまま合成してキュー再生）:
  - 入室時: 「〇〇さん、おかえりなさい。外出時間は〇〇でした」
  - 退出時: 「〇〇さん、いってらっしゃい」
- ずんだもんが選ばれた場合のみ語尾が「なのだ」になります（他のキャラクターが「なのだ」を喋るのは不自然なため）。話者を固定したい場合は `.env` の `PRESENCE_SPEAKER_NAME` に話者名を指定します
- 起動直後の最初の観測はベースラインとして扱い、アナウンスしません（再起動のたびに「おかえり」になるのを防ぐ）。再起動前に退出していた場合は、退出時刻を引き継いで外出時間を計算します
- アナウンス時に VOICEVOX が応答しない場合は、監視を止めずにバックグラウンドで60秒間隔・最大3回再試行します
- 端末API: `GET /api/v1/devices`（一覧）、`GET /api/v1/devices/{id}`（単体）、`POST /api/v1/devices`（追加）、`PUT /api/v1/devices/{id}`（変更。MACアドレスは端末の同一性のため変更不可）、`DELETE /api/v1/devices/{id}`（削除。入退室履歴は残る）
- 履歴API: `GET /api/v1/presence/events`（一覧。`device_id`・`since`/`until`・`limit`/`offset` で絞り込み・ページングし、総件数を `X-Total-Count` で返す）、`GET /api/v1/presence/absence/daily`（日別外出時間の集計。グラフ表示用）

---

## 1. 環境構築手順（Ubuntu 26.04 LTS クリーンインストールから）

> **一括セットアップ**: Ubuntu インストールと Wi-Fi 接続が済んでいれば、以下 1-2〜1-5 と .env 作成の大部分はスクリプトでまとめて実行できます（冪等。固定IP設定と APIキー入力は手動）。
>
> ```bash
> cd voicevox-agent                    # アプリのディレクトリへ移動
> ./scripts/setup-ubuntu.sh            # 環境構築のみ
> ./scripts/setup-ubuntu.sh --with-ufw # ファイアウォール設定も行う
> ./scripts/setup-ubuntu.sh --start    # 構築後に docker compose up -d --build まで実行
> ./scripts/setup-ubuntu.sh --dry-run  # 実行せずコマンドを表示するだけ
> ```
>
> Docker 公式リポジトリが対象リリースに無い場合は Ubuntu 公式パッケージへ自動でフォールバックします。linger 有効化と自動サスペンド無効化も行います。以下は手動で行う場合の手順です。

### 1-1. Ubuntu のインストール

1. 別のPCで Ubuntu 26.04 LTS Desktop (GUI版) の ISO をダウンロードし、USBメモリへ書き込む（Rufus / balenaEtcher 等）。
2. 対象PCをUSBから起動し、インストーラで **対象ディスク全体を使う** を選んでクリーンインストールする（Windowsは消えるので事前に必要データがないか確認）。
3. ユーザーを作成する。**このユーザーの UID が 1000 になる** こと（通常、最初のユーザーは 1000）を後で使う:
```bash
id # uid=1000(...) を確認
```
UIDが1000でない場合、`docker-compose.yml` の api サービスの volume `/run/user/1000/pulse` を実際のUIDに書き換える。
4. インストール後に更新:
```bash
sudo apt update && sudo apt full-upgrade -y
```

### 1-2. スピーカー接続と確認

```bash
sudo apt install -y pulseaudio-utils alsa-utils
speaker-test -t wav -c 2 # 左右からテスト音声が聞こえればOK (Ctrl+Cで停止)
pactl list sinks short # 出力先 (sink) の確認
```
聞こえない場合は GUI の「設定 → サウンド」で出力デバイスと音量を確認する。**自動スリープは無効化**しておく（設定 → 電源 → 自動サスペンドをオフ）。再生中にスリープすると途中で止まるため。

### 1-3. Wi-Fi 接続と固定IP設定

GUIで対象のWi-Fiに接続した後、固定IPを設定する。ここでは例として
`192.168.1.50/24`、ゲートウェイ/DNS `192.168.1.1` とする（自宅ルーターの割当範囲外のアドレスを選ぶこと。ルーター側でDHCP予約ができるならそちらでも可）。

GUIの場合: 設定 → Wi-Fi → 接続中のネットワークの歯車 → IPv4 → 手動 → 上記の値を入力 → 再接続。

CLI (Netplan) の場合:
```bash
# 接続名の確認
nmcli connection show
# 固定IP化 (接続名は環境に合わせる)
sudo nmcli connection modify "<接続名>" ipv4.method manual \
ipv4.addresses 192.168.1.50/24 ipv4.gateway 192.168.1.1 ipv4.dns 192.168.1.1
sudo nmcli connection up "<接続名>"
ip a # 192.168.1.50 が付いていることを確認
```

### 1-4. Docker のインストール

```bash
sudo apt install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) stable" \
| sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
sudo usermod -aG docker,audio $USER
# 一度ログアウト→ログイン (グループ反映のため)
docker run --rm hello-world # 動作確認
docker compose version # Compose v2 の確認
```
> Ubuntu 26.04 用のリポジトリが Docker 公式から提供されていない場合は、直近の LTS の codename を代入するか、`sudo apt install -y docker.io docker-compose-v2`（Ubuntu公式パッケージ）で代替できます。本システムはどちらでも動作します。

### 1-5. ファイアウォール（任意・推奨）

```bash
sudo apt install -y ufw
sudo ufw allow OpenSSH
sudo ufw allow 8080/tcp # Web
sudo ufw allow 8000/tcp # API / Swagger (LAN内のみで使う想定。不要なら閉じる)
sudo ufw enable
```
VOICEVOX Engine の 50021 は compose 側で `127.0.0.1` バインドのみのため、開ける必要はありません。

---

## 2. デプロイ手順

### 2-1. 配置と秘密情報の設定

```bash
# この一式をサーバーへ配置 (例: git clone / scp / USB)
cd ~/voicevox-agent
cp .env.example .env
nano .env # GEMINI_API_KEY を必ず設定する (発行手順は次項)
chmod 600 .env # APIキーを含むため権限を絞る
```

`.env` の主な項目:

| 変数 | 説明 |
|---|---|
| `GEMINI_API_KEY` | Gemini APIキー（必須）。未設定の場合、読み上げジョブが 503 相当のエラーで失敗する（受理自体はされる）。発行手順は下記参照 |
| `GEMINI_MODEL` | 使用モデル。既定 `gemini-3.8-flash`（キーによって使えるモデルが異なる。使えない場合は変更する） |
| `GEMINI_MAX_OUTPUT_TOKENS` | 出力トークン上限。既定16384（思考系モデルでは思考もここから消費される） |
| `GEMINI_THINKING_LEVEL` | 思考レベル（例: `MEDIUM`）。未指定ならモデルの既定（Hydrogen は HIGH）。原稿生成では `MEDIUM` 推奨 |
| `MAX_TEXT_CHARS` | 生成文の最大文字数（既定1000。長文は読み上げ時間も長くなる。超える場合は文の途中で切らず文末で切り詰める） |
| `DEFAULT_SPEAKER_ID` | 話者の既定を固定する場合の style id（未設定なら読み上げ依頼ごとにランダム） |
| `SYNTHESIS_CHUNK_CHARS` | 合成1回あたりの上限文字数（既定100）。長文は文境界で分割して順に合成し、1つの音声に連結する |
| `WEB_PORT` | Webの公開ポート（既定 8080）。APIは host ネットワークで 8000 固定 |
| `JOB_TIMEOUT_SEC` | 1ジョブの**処理時間**のタイムアウト秒（既定600）。キュー待ち時間は含めない |
| `SCHEDULE_ENABLED` / `SCHEDULE_TIME` / `SCHEDULE_TIMEZONE` | 定期タスクの有効化（既定true）、実行時刻（既定 `07:00`）、タイムゾーン（既定 `Asia/Tokyo`） |
| `SCHEDULE_SPEAKER_NAME` / `SCHEDULE_SPEAKER_STYLE` / `SCHEDULE_PROMPT` | 定期タスクの話者の固定（未設定なら毎回ランダム）と、生成プロンプトの上書き |
| `PRESENCE_ENABLED` / `PRESENCE_SCAN_INTERVAL_SEC` / `PRESENCE_SUBNET` | 入退室監視の有効化（既定true）、スキャン間隔秒（20）、監視サブネット（空=自動検出） |
| `PRESENCE_LEAVE_AGING_SEC` / `PRESENCE_RETURN_CONFIRM_SCANS` | 退出と判定するまでの不在継続時間・秒（既定180）、入室と判定するまでの連続検出回数（既定2） |
| `PRESENCE_SCAN_ENGINE` | スキャン方式（既定 `arp-scan`。`python` で自前実装に固定） |
| `PRESENCE_SPEAKER_NAME` | 入退室アナウンスの話者の固定（未設定なら毎回ランダム） |
| `CORS_ORIGINS` | ブラウザからAPIを直接叩く送信元だけを許可する（既定 `http://localhost:5173`。通常はWebと同一オリジンなので変更不要） |

#### Gemini APIキーを発行する

1. [Google AI Studio](https://aistudio.google.com/apikey) にGoogleアカウントでログインする
2. 「APIキーを作成」からキーを発行し、表示された `AIza...` の文字列を控える（チャットやgitに貼らないこと）
3. そのキーをサーバーの `.env` の `GEMINI_API_KEY` に貼る

> 無料枠でも試せますが、キーごとに使えるモデルが異なります。既定の `gemini-3.8-flash` が使えない場合は、次項の事前チェックで利用可能なモデルを確認して `GEMINI_MODEL` を変更してください。

### 2-2. 事前チェック（キーとモデル）

再ビルドの前に、キーとモデルだけを先に確認します（生成はしないので課金は発生しません）。

```bash
./scripts/check-gemini-key.sh
```

| 終了コード | 意味 | 対処 |
|---|---|---|
| 0 | キー有効、設定中のモデルが利用可 | 次へ進む |
| 1 | `.env` がない／キーが未設定 | AI Studioでキーを発行して `.env` に貼る |
| 2 | キー無効／API未有効化 | キーの綴りとプロジェクトの有効化を確認する |
| 3 | 設定中のモデルがこのキーで使えない | スクリプトが利用可能なモデル名を一覧表示するので、`GEMINI_MODEL` をその中から選んで書き換え、再実行する |

### 2-3. OpenAPI から Web クライアントを生成する

API定義を変更したら、Web側の型を再生成します（初回は同梱済みの `web/src/api/schema.d.ts` でそのまま動きます）。

```bash
# APIだけ先に起動して openapi.json を取得できる状態にする
docker compose up -d voicevox api
curl http://localhost:8000/openapi.json # 取得できることを確認

cd web && npm ci && npm run generate:api && cd..
# → web/src/api/schema.d.ts が再生成される
```

### 2-4. 起動

```bash
docker compose up -d --build
docker compose ps # voicevox / api / web が Up (voicevoxは healthy) であること
docker compose logs -f api # ログ確認 (Ctrl+Cで抜ける。コンテナは止まらない)
```

### 2-5. 動作確認

```bash
bash scripts/smoke-test.sh # /health と話者一覧 (health で gemini_configured: true も確認)
curl http://localhost:8000/api/v1/speakers # キャラクター・style id 一覧
```
ブラウザで確認:

1. `http://192.168.1.50:8080/` を開く → キャラクターが一覧表示される
2. 話題チップを選ぶ（またはプロンプトを入力する）→「生成して読み上げる」→ 進捗が表示され、スピーカーから読み上げられ、画面に生成文が出る
3. `http://192.168.1.50:8080/docs` → Swagger UI からも `POST /api/v1/announcements` を試せる（202が返り、`Location` のURLを GET すると状態が追える）
4. 削除の確認: 再生後に `docker compose exec api ls /tmp/audio` が空であること
5. 入退室の確認: 「端末登録」タブでスマホを登録し、一覧が「在室中」になること。Wi-Fiを切って約90秒後に「いってらっしゃい」が流れ「外出中」になること。再接続で「おかえり（外出時間つき）」が流れること（話者は毎回ランダム。ずんだもんのときだけ語尾が「なのだ」になる）

---

## 3. 運用

| 操作 | コマンド |
|---|---|
| 停止 | `docker compose down` |
| 再起動 | `docker compose restart` |
| PC再起動後の自動起動 | `restart: unless-stopped` 設定済みのため自動で戻る。ただし**ホストへログインするまで PulseAudio が起動せず再生できない**ため、GUIの自動ログインを有効化しておくこと（設定 → ユーザー → 自動ログイン） |
| 更新（コード変更時） | 配置し直して `docker compose up -d --build` |
| VOICEVOXだけ更新 | `docker compose pull voicevox && docker compose up -d voicevox` |
| ログ | `docker compose logs -f api` / `docker compose logs -f voicevox` |

### トラブルシューティング

- **音が出ない**: ホスト側で `speaker-test` が鳴るか先に切り分ける。鳴るのにコンテナから出ない場合は、①自動ログイン済みか（PulseAudio起動）、②UIDとcomposeの `/run/user/<UID>/pulse` が一致しているか、③ユーザーが `audio` グループに入っているか、を確認。USBスピーカー等でALSA直再生したい場合は compose の api の `PLAYBACK_COMMAND` を `aplay` に変える。
- **読み上げが失敗し、エラーに 503 が入る**: `GEMINI_API_KEY` 未設定または無効。`.env` を直して `docker compose up -d api` で再作成する。`curl http://localhost:8000/health` で `gemini_configured: true` になっているか確認する。
- **読み上げが失敗し、エラーに 502「モデルが見つかりません」が入る**: そのキーでは `GEMINI_MODEL` のモデルが使えない。`./scripts/check-gemini-key.sh`（終了コード3）で利用可能なモデルを確認し、`.env` を変えて再作成する。
- **読み上げが失敗し、エラーに 502「VOICEVOX接続不可」が入る**: `docker compose ps` で voicevox が healthy か確認。初回はモデル読み込みに時間がかかる（start_period 30秒＋リトライ）。
- **キャラ一覧が空**: Engine起動直後の可能性があるため少し待つ。`curl http://localhost:50021/speakers`（ホストから）でも確認できる。
- **読み上げがなかなか始まらない**: キューに先行ジョブが溜まっている。`GET /api/v1/announcements/{id}` で自分の状態（キュー待ち／生成中／再生中）、`GET /health` の `queue_waiting` と `active_jobs` で全体の待ち状況が確認できる。順番に再生されるのは正常動作。
- **読み上げが失敗し、エラーに 504 が入る**: ジョブの処理タイムアウト（`JOB_TIMEOUT_SEC`、既定600秒）。Gemini／VOICEVOX／再生のいずれかが固まっている。`docker compose logs -f api` でジョブの状態遷移ログを見て、どの状態で止まったか切り分ける。
- **端末が検出されない/誤検出する**: 登録MACが「自宅Wi-Fi用のMAC」か確認する（ランダムMAC設定）。サブネットが /24 でない場合は `.env` の `PRESENCE_SUBNET` を指定する。誤って退出扱いになる場合は `PRESENCE_LEAVE_AGING_SEC` を長くする（例: 300）。
- **入退室が検出されず、ログに「raw socket が使えません」と出る**: `cap_add` のケイパビリティは root プロセスにしか渡らないため、非root起動の本コンテナでは Dockerfile 側で Python バイナリへ `setcap cap_net_raw+ep` を付与している（v2.5.3〜）。古いイメージの場合は再ビルドする。それでも直らない場合は、最終手段として Dockerfile の `USER appuser` を外して root 起動にする（家庭内LAN前提であれば実害は小さい）
- **デプロイ前にキーとモデルだけ確認したい**: `./scripts/check-gemini-key.sh`（終了コードの意味は「2-2. 事前チェック」参照）。

## 4. テスト

```bash
./scripts/run-tests.sh # バックエンド: 専用 venv (.venv-test) を作って pytest (121件) と mypy 型チェックを実行
./scripts/run-web-tests.sh # Web: vitest (52件)
```

実サービス・実スピーカーには接続しません。モックサーバー（`api/tests/mock_servers.py`、VOICEVOX と Gemini の両方）と再生ダミーで検証します。

バックエンドのテストは Python 3.12〜3.14 で実行できます（本番コンテナは Python 3.12、依存バージョンは両対応のものを固定しています）。Ubuntu で `ensurepip is not available` と出る場合は `sudo apt install python3-venv`（バージョン付きの場合は `python3.14-venv` など）が必要です。

### E2Eテスト（Maestro）

Web画面のE2Eテストに [Maestro](https://docs.maestro.dev)（Web対応はベータ、Chromiumのみ）を使います。フローは `e2e/flows/` のYAML（直接読み上げの完了、入退室履歴とグラフの表示、端末登録画面の表示）で、モック環境に対して実行します。

```bash
# 前提: Maestro CLI、Java 17+、Node.js 24 系（npm）をインストール済み
#       (curl -fsSL "https://get.maestro.mobile.dev" | bash)
./scripts/run-tests.sh      # テスト環境の構築 (初回のみ)
./scripts/run-web-tests.sh  # 同上
./scripts/run-e2e.sh        # モック+API+Viteを起動してMaestroを実行
```

`run-e2e.sh` はモックVOICEVOX/Gemini、API、Vite開発サーバーを起動し、履歴グラフ表示用のシードDBを用意してから `maestro test --headless` を実行します。実サービス・実スピーカーには接続しません。

| ファイル | 内容 |
|---|---|
| `api/tests/test_state_machine.py` | ステートマシンの単体テスト（遷移・不正遷移の検出・所要時間の固定・キューの無制限/FIFO/登録簿・履歴の保持上限） |
| `api/tests/test_text_rules.py` | 文末トリム、キャラクタープロファイル、長文の分割（文境界・読点・強制分割）と WAV 連結の純粋関数テスト |
| `api/tests/test_presence.py` | 入退室管理の単体テスト（MAC正規化、外出時間表記（年表記含む）、トラッカーのデバウンス/復帰/状態復元、SQLite永続化、ARPフレームと送信方式、arp-scan方式とフォールバック、オーナー在席集計と旧DBマイグレーション） |
| `api/tests/test_scheduler.py` | 定期タスクの時刻計算と発火ループ（予定前/グレース内/超過/実行済み、HH:MMパース、話者解決のリトライ、オーナーゲートの判定と発火スキップ） |
| `api/tests/test_api.py` | API統合テスト（202受理と状態ポーリングでの完了確認、Gemini リクエスト形式＝3層プロンプトと認証ヘッダー、検索グラウンディングのON/OFF、再生失敗時の後始末、不正話者400、タイムアウトでジョブが failed＋504、同時3件はキューで直列処理、旧 `POST /announce` の廃止確認、端末CRUDとPUTのMAC不変ルール、話者のランダム既定、長文の分割合成、入退室履歴の取得・期間絞り込み・ページング・日別外出時間集計、直接読み上げモードと排他検証、オーナー区分） |
| `web/tests/` | MAC・氏名バリデーション、話題プリセットの整合性、履歴表示の整形・期間変換・ページ数計算・グラフ表示期間と日別系列の補完、話者選択の変換、読み上げリクエストの組み立て、読み上げジョブ／データ取得ステートマシンの遷移と不正遷移の検出 |

## 5. セキュリティ上の注意

- このシステムは **家庭内LANでの利用を前提** とし、認証は付けていません。インターネットへ直接公開しないでください（Gemini APIキーが第三者に使われる恐れがあります）。外部から使いたい場合は Tailscale 等のVPN経由にするか、リバースプロキシで認証を追加してください。
- `.env`（APIキーを含む）は git にコミットしないでください（`.gitignore` 済み）。

## 6. 参考: Windows / Mac で動かす場合

本システムは **Ubuntu（Linux）ホストを前提**に設計しています。Windows / Mac の Docker Desktop でも一部は動作しますが、以下の制約があるため、あくまで参考情報として記載します（実機検証はしていません）。

### 制約

| 機能 | Windows / Mac での可否 | 理由 |
|---|---|---|
| VOICEVOX Engine・Web画面 | ○ | 通常のコンテナとして動作します |
| 文章生成（Gemini）・音声合成 | ○ | ネットワーク越しのAPI呼び出しのため問題ありません |
| スピーカー再生 | △ | コンテナからホストのスピーカーへ直接音を出す経路（PulseAudioソケット共有）が使えません |
| 入退室監視（ARPスキャン） | × | Docker Desktop のコンテナは仮想マシン内で動き、家庭内LANの端末を直接スキャンできません。`network_mode: host` もホストOSのネットワークにはなりません |

### 試す場合の調整例

- `docker-compose.yml` の api サービスから `network_mode: host`、`cap_add`、`devices`、`group_add`、Pulseソケットの `volumes` を外し、`ports: ["8000:8000"]` を追加する
- `VOICEVOX_URL` を `http://voicevox:50021` に変更する（同一Composeネットワーク内のサービス名で接続）
- `.env` で `PRESENCE_ENABLED=false` にして入退室監視を無効化する
- 再生は、APIをコンテナではなくホスト上で直接実行する方法が現実的です。Mac なら `PLAYBACK_COMMAND=afplay`、Windows なら WSL2 上の Ubuntu で実行し、WSLg の音声経由で再生する方法が考えられます（いずれも未検証）

常時稼働の自宅サーバーとして使う場合は、Ubuntu ホストでの運用を推奨します。
