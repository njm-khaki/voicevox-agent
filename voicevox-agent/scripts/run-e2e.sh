#!/bin/sh
# Maestro による Web E2E テスト。
# モック VOICEVOX/Gemini + API + Vite 開発サーバーを起動し、e2e/flows の
# YAML フローをヘッドレス Chromium で実行する。実サービス・実スピーカーには接続しない。
#
# 前提: Maestro CLI (https://docs.maestro.dev) と Java 17+ がインストール済み。
#       バックエンド/Web のテスト環境 (.venv-test / web/node_modules) が無い場合は
#       先に ./scripts/run-tests.sh と ./scripts/run-web-tests.sh を実行すること。
set -eu
cd "$(dirname "$0")/.."

if ! command -v maestro >/dev/null 2>&1; then
  echo "maestro コマンドが見つかりません。https://docs.maestro.dev からインストールしてください (Java 17+ が必要です)" >&2
  exit 1
fi
if ! .venv-test/bin/python -c "import uvicorn" >/dev/null 2>&1; then
  echo "バックエンドのテスト環境が未構築です。先に ./scripts/run-tests.sh を実行してください" >&2
  exit 1
fi
if [ ! -x web/node_modules/.bin/vite ]; then
  echo "Webのテスト環境が未構築です。先に ./scripts/run-web-tests.sh を実行してください" >&2
  exit 1
fi

# 前回実行の残骸サーバーがポートを握っていると、古いサーバーに接続して
# 原因不明の失敗になるため、開始前に確認する
for port in 18000 15173 50121 50122; do
  if .venv-test/bin/python -c "import socket,sys; s=socket.socket(); sys.exit(0 if s.connect_ex(('127.0.0.1',$port))==0 else 1)"; then
    echo "ポート $port が使用中です。前回実行の残骸サーバーを終了してから再実行してください" >&2
    echo "  確認: ss -ltnp | grep -E '18000|15173|50121|50122'" >&2
    exit 1
  fi
done

TMP=$(mktemp -d)
PIDS=""
cleanup() {
  # setsid で起動したプロセスグループごと終了する (Vite の子プロセス含む)
  for pid in $PIDS; do /bin/kill -s TERM -- "-$pid" 2>/dev/null || kill "$pid" 2>/dev/null || true; done
  rm -rf "$TMP"
}
trap cleanup EXIT INT TERM

# 再生ダミー (即時成功)
printf '#!/bin/sh\nexit 0\n' > "$TMP/play.sh"
chmod +x "$TMP/play.sh"

# 履歴グラフ表示用のシードDB (直近の外出記録を1件入れる)
PRESENCE_DB_PATH="$TMP/presence.db" .venv-test/bin/python - <<'PYEOF'
import os, sys, time
sys.path.insert(0, "api")
from pathlib import Path
from app.services.presence import PresenceStore
store = PresenceStore(Path(os.environ["PRESENCE_DB_PATH"]))
now = time.time()
store.add_device("aa:bb:cc:dd:ee:01", "スマホ", is_owner=True)
store.record_event("aa:bb:cc:dd:ee:01", "スマホ", "returned", now - 3600, 8 * 3600.0)
PYEOF

# モック VOICEVOX (50121) / Gemini (50122)
for port in 50121 50122; do
  setsid .venv-test/bin/python -m uvicorn mock_servers:app --port "$port" --app-dir api/tests \
    >"$TMP/mock-$port.log" 2>&1 &
  PIDS="$PIDS $!"
done

# API
VOICEVOX_URL=http://127.0.0.1:50121 GEMINI_API_KEY=test \
GEMINI_BASE_URL=http://127.0.0.1:50122 SCHEDULE_ENABLED=false PRESENCE_ENABLED=false \
PRESENCE_DB_PATH="$TMP/presence.db" PLAYBACK_COMMAND="$TMP/play.sh" \
AUDIO_TMP_DIR="$TMP/audio" \
  setsid .venv-test/bin/python -m uvicorn app.main:app --app-dir api --host 127.0.0.1 --port 18000 \
  >"$TMP/api.log" 2>&1 &
PIDS="$PIDS $!"

# Web (Vite 開発サーバー、/api は E2E用API 18000 へプロキシ。本番コンテナの8000と衝突させない)
VITE_API_PROXY_TARGET=http://127.0.0.1:18000 setsid web/node_modules/.bin/vite web --host 127.0.0.1 --port 15173 >"$TMP/web.log" 2>&1 &
PIDS="$PIDS $!"

# 起動待ち
for url in http://127.0.0.1:50121/version http://127.0.0.1:18000/health http://127.0.0.1:15173/; do
  i=0
  until curl -fsS -o /dev/null "$url" 2>/dev/null; do
    i=$((i + 1))
    if [ "$i" -gt 60 ]; then
      echo "起動待ちタイムアウト: $url" >&2
      cat "$TMP"/*.log >&2 || true
      exit 1
    fi
    sleep 1
  done
done

# OpenJDK 17 が JIT/G1 GC で SIGSEGV で落ちることがあるため、インタプリタ実行+Serial GCで回避する
JAVA_TOOL_OPTIONS="${JAVA_TOOL_OPTIONS:-} -Xint -XX:+UseSerialGC" \
MAESTRO_CLI_NO_ANALYTICS=1 maestro test --headless --screen-size 1280x1600 \
  -e BASE_URL=http://127.0.0.1:15173 e2e/flows
