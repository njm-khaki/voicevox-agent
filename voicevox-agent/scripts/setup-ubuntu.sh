#!/usr/bin/env bash
# VOICEVOX Agent の Ubuntu 環境構築をまとめて行うセットアップスクリプト。
#
# 実施すること（すべて冪等。何度実行してもよい）:
#   1. 音声確認用ツール（pulseaudio-utils / alsa-utils）のインストール
#   2. Docker Engine + Compose プラグインのインストール（公式リポジトリ。
#      対象リリース用が無い場合は Ubuntu 公式パッケージへフォールバック）
#   3. 現在のユーザーを docker / audio グループへ追加
#   4. linger 有効化（ログアウト・再起動後もユーザーセッションと
#      PulseAudio ソケットを維持し、定期アナウンスの再生失敗を防ぐ）
#   5. 自動サスペンドの無効化（GUI セッションがある場合のみ）
#   6. .env の作成（無ければ .env.example からコピー。権限は常に 600 に揃える）
#
# 実施しないこと（環境依存のため手動）:
#   - 固定IPの設定（ルーターの割当範囲に依存する。README 1-3 参照）
#   - GEMINI_API_KEY の入力（.env を編集すること）
#   - ファイアウォール設定（--with-ufw を付けた場合のみ ufw を有効化する）
#
# 使い方:
#   ./scripts/setup-ubuntu.sh              # 環境構築のみ
#   ./scripts/setup-ubuntu.sh --with-ufw   # ufw（8080/8000/OpenSSH 許可）も設定
#   ./scripts/setup-ubuntu.sh --start      # 構築後に docker compose up -d --build まで実行
#   ./scripts/setup-ubuntu.sh --dry-run    # 実行せず、実行するコマンドを表示するだけ
set -euo pipefail

WITH_UFW=0
START=0
DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --with-ufw) WITH_UFW=1 ;;
    --start) START=1 ;;
    --dry-run) DRY_RUN=1 ;;
    -h|--help)
      sed -n '2,28p' "$0" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    *)
      echo "不明なオプション: $arg（--help で使い方を表示）" >&2
      exit 2 ;;
  esac
done

run() {
  if [ "$DRY_RUN" = 1 ]; then
    printf '[dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

log() { printf '\n==> %s\n' "$*"; }

# --- 前提確認 -------------------------------------------------------------
if [ ! -r /etc/os-release ]; then
  echo "/etc/os-release が読めません。Ubuntu 環境で実行してください。" >&2
  exit 1
fi
# shellcheck disable=SC1091
. /etc/os-release
if [ "${ID:-}" != "ubuntu" ]; then
  echo "このスクリプトは Ubuntu 専用です（検出: ${ID:-不明}）。" >&2
  echo "Windows / Mac の場合は README の「参考: Windows / Mac で動かす場合」を参照してください。" >&2
  exit 1
fi
if [ "$(id -u)" = 0 ] && [ "$DRY_RUN" != 1 ]; then
  echo "root では実行しないでください（グループ追加と linger の対象がずれます）。通常ユーザーで実行してください。" >&2
  exit 1
fi

USER_NAME="${USER:-$(id -un)}"
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
log "対象: Ubuntu ${VERSION_ID:-?} (${VERSION_CODENAME:-?}) / ユーザー $USER_NAME (uid=$(id -u)) / $PROJECT_DIR"

if [ "$(id -u)" != 1000 ]; then
  echo "注意: UID が 1000 ではありません。docker-compose.yml の /run/user/1000/pulse を"
  echo "      /run/user/$(id -u)/pulse に書き換えてください（音声再生に必要です）。"
fi

# --- 1. 基本パッケージ ------------------------------------------------------
log "基本パッケージをインストールします"
run sudo apt-get update
run sudo apt-get install -y ca-certificates curl pulseaudio-utils alsa-utils

# --- 2. Docker --------------------------------------------------------------
if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
  log "Docker と Compose は導入済みです（$(docker --version 2>/dev/null || echo docker)）"
else
  log "Docker をインストールします"
  run sudo install -m 0755 -d /etc/apt/keyrings
  if [ "$DRY_RUN" = 1 ]; then
    run sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
    run sudo chmod a+r /etc/apt/keyrings/docker.asc
    echo "[dry-run] Docker 公式リポジトリを /etc/apt/sources.list.d/docker.list に登録"
  else
    sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
    sudo chmod a+r /etc/apt/keyrings/docker.asc
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
      | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
  fi
  # 対象リリース用の公式リポジトリが無い場合は Ubuntu 公式パッケージへ落とす
  if run sudo apt-get update && run sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin; then
    log "Docker 公式パッケージをインストールしました"
  else
    log "公式リポジトリが使えないため、Ubuntu 公式パッケージで代替します"
    run sudo rm -f /etc/apt/sources.list.d/docker.list
    run sudo apt-get update
    run sudo apt-get install -y docker.io docker-compose-v2
  fi
fi

# --- 3. グループ追加 ----------------------------------------------------------
log "ユーザー $USER_NAME を docker / audio グループへ追加します"
run sudo usermod -aG docker,audio "$USER_NAME"

# --- 4. linger ----------------------------------------------------------------
log "linger を有効化します（再起動・ログアウト後も音声経路を維持するため）"
run sudo loginctl enable-linger "$USER_NAME"

# --- 5. 自動サスペンド無効化 ----------------------------------------------------
if command -v gsettings >/dev/null 2>&1; then
  log "自動サスペンドを無効化します"
  run gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type 'nothing' || true
  run gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-battery-type 'nothing' || true
else
  echo "gsettings が無いため自動サスペンド設定はスキップします（GUI の 設定 → 電源 で無効化してください）。"
fi

# --- 6. ファイアウォール（任意） --------------------------------------------------
if [ "$WITH_UFW" = 1 ]; then
  log "ufw を設定します（OpenSSH / 8080 / 8000 を許可）"
  run sudo apt-get install -y ufw
  run sudo ufw allow 22/tcp   # OpenSSH プロファイルは openssh-server 未導入だと存在しないためポートで指定
  run sudo ufw allow 8080/tcp
  run sudo ufw allow 8000/tcp
  run sudo ufw --force enable
fi

# --- 7. .env ------------------------------------------------------------------
if [ -f "$PROJECT_DIR/.env" ]; then
  log ".env は既にあります（上書きしません。権限だけ 600 に揃えます）"
  # APIキーを含むため、既存ファイルでも権限は毎回 600 に揃える
  run chmod 600 "$PROJECT_DIR/.env"
else
  log ".env を作成します（GEMINI_API_KEY の入力が必要です）"
  run cp "$PROJECT_DIR/.env.example" "$PROJECT_DIR/.env"
  run chmod 600 "$PROJECT_DIR/.env"
fi

# --- 8. 起動（任意） --------------------------------------------------------------
if [ "$START" = 1 ]; then
  if [ "$DRY_RUN" = 0 ]; then
    # 未設定と、.env.example のプレースホルダのままを弾く（末尾まで一致させる。
    # AIzaSyx で始まる実キーまで弾かないため）
    if ! grep -q '^GEMINI_API_KEY=.\+' "$PROJECT_DIR/.env" \
       || grep -qE '^GEMINI_API_KEY=AIzaSyx+$' "$PROJECT_DIR/.env"; then
      echo "GEMINI_API_KEY が未設定（またはプレースホルダのまま）のため起動を中止します。.env を編集してから再実行してください。" >&2
      exit 1
    fi
    # キーとモデルの事前チェック（生成しないので課金なし）。失敗したら起動しない
    log "GEMINI_API_KEY とモデルを事前チェックします"
    if ! "$PROJECT_DIR/scripts/check-gemini-key.sh"; then
      echo "事前チェックに失敗したため起動を中止します（終了コードの意味は README 2-2 参照）。" >&2
      exit 1
    fi
  fi
  log "docker compose up -d --build を実行します"
  if docker info >/dev/null 2>&1; then
    run docker compose --project-directory "$PROJECT_DIR" up -d --build
  else
    # グループ反映前は sudo 経由で起動する
    echo "docker グループが未反映のため sudo で起動します。"
    run sudo docker compose --project-directory "$PROJECT_DIR" up -d --build
  fi
fi

log "完了しました。残りの手動作業:"
cat <<EOF
  1. 固定IPの設定（README 1-3。ルーターの割当範囲外のアドレスを選ぶ）
  2. .env に GEMINI_API_KEY を入力:  nano $PROJECT_DIR/.env
  3. キーとモデルの事前チェック:      $PROJECT_DIR/scripts/check-gemini-key.sh
  4. 一度ログアウトして再ログイン（docker / audio グループ反映のため）
  5. 起動:                            cd $PROJECT_DIR && docker compose up -d --build
  6. 動作確認:                        bash $PROJECT_DIR/scripts/smoke-test.sh
     ブラウザで http://<固定IP>:8080/ を開き、読み上げが鳴ることを確認
EOF
