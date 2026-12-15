# VOICEVOX Agent DB設計書

| 項目 | 内容 |
|---|---|
| 対象システム | VOICEVOX Agent v2.15.6 |
| 関連資料 | [基本設計書](design.md) / [詳細設計書](detailed-design.md) |

## 1. 概要

- 入退室管理に関するデータのみを永続化する。読み上げジョブの履歴はインメモリ保持（直近100件）であり、再起動で消えることを仕様とする
- DBMS は SQLite。単一ユーザー・低頻度の読み書きであり、外部DBサーバーの運用を持ち込まない（ADR-010）
- 配置: APIコンテナの `/data/presence.db`。Docker 名前付きボリューム `voicevox-agent-data` をマウントし、コンテナの停止・再作成をまたいで保持される
- アクセスは `PresenceStore` が単一コネクションを保持し、スレッドロックで直列化する（監視ループとAPIリクエストが並行するため）

## 2. テーブル定義

### 2.1 devices（登録端末）

| カラム | 型 | 制約 | 説明 |
|---|---|---|---|
| id | INTEGER | PRIMARY KEY, AUTOINCREMENT | 端末ID。APIのリソース識別子 |
| mac | TEXT | NOT NULL, UNIQUE | MACアドレス。正規化済み（小文字・コロン区切り）で保存 |
| name | TEXT | NOT NULL | 氏名。前後空白を除去し、1–50文字 |
| is_owner | INTEGER | NOT NULL, DEFAULT 0 | オーナー端末かどうか。全オーナー端末が外出中だと目覚ましを実行しない。旧DBには起動時に自動で列追加（既存端末は 0） |
| created_at | REAL | NOT NULL | 登録時刻（UNIX時刻） |

### 2.2 presence_state（在席状態）

| カラム | 型 | 制約 | 説明 |
|---|---|---|---|
| mac | TEXT | PRIMARY KEY | devices.mac と対応する状態のキー |
| present | INTEGER | NOT NULL | 1=在席、0=外出 |
| left_at | REAL | NULL可 | 退出時刻（最初に未検出だった時刻）。在席中は NULL |
| last_seen | REAL | NULL可 | 最後に検出した時刻 |

### 2.3 events（入退室履歴）

| カラム | 型 | 制約 | 説明 |
|---|---|---|---|
| id | INTEGER | PRIMARY KEY, AUTOINCREMENT | 履歴ID |
| mac | TEXT | NOT NULL | 対象端末のMAC |
| name | TEXT | NOT NULL | イベント発生時点の氏名（後の改名では書き換えない） |
| kind | TEXT | NOT NULL | `left`（退出）/ `returned`（入室） |
| at | REAL | NOT NULL | イベント時刻（UNIX時刻） |
| absence_sec | REAL | NULL可 | 入室時の外出時間（秒）。退出イベントでは NULL |

`at` にはインデックス（`idx_events_at`）を張り、履歴の期間検索と日別外出時間の集計を高速化する。日別集計は退出時刻（`at - absence_sec`）から帰宅時刻までの区間を日本時間の日ごとに分割して算出するため、集計用の追加カラムは持たない。

## 3. データのライフサイクル

| 操作 | devices | presence_state | events |
|---|---|---|---|
| 端末登録 | 1行追加 | 初回観測時に作成 | — |
| 氏名・オーナー区分変更（PUT） | name / is_owner を更新 | 変更なし（キーはMACのため影響しない） | 変更なし（過去の氏名は履歴に残る） |
| 端末削除 | 1行削除 | 対応する状態も削除し、監視トラッカーの状態も破棄する | **削除しない**（履歴として残す） |
| 退出確定 | — | present=0、left_at=最初の未検出時刻 | `left` を記録 |
| 入室確定 | — | present=1、left_at=NULL、last_seen 更新 | `returned` を absence_sec 付きで記録 |

## 4. 整合性と復元

- MACの重複登録は UNIQUE 制約で検出し、APIは 409 を返す（制約違反のうち重複のみを 409 に写像する）
- 起動時、presence_state の内容を在席トラッカーへ読み込み、再起動をまたいだ外出時間の算出を可能にする
- 初回観測が「不在」の場合も left_at を含めて状態を保存する。保存漏れがあると再起動で外出開始時点が消えるため、詳細設計 §5.2 の規則として明示している
