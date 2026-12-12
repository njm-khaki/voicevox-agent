#!/usr/bin/env bash
# Gemini キーとモデルを Docker ビルド前に確認する (生成はしないので課金なし)。
# 使い方:  ./scripts/check-gemini-key.sh   (voicevox-agent 直下の .env を読む)
#   終了コード: 0=キー有効かつモデル利用可 / 1=.env かキーなし / 2=キー無効 / 3=モデルがこのキーで使えない
# キーは URL に載せず x-goog-api-key ヘッダーで送る。キーを画面に出さない。
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$ROOT/.env"
if [ -f "$ENV_FILE" ]; then
  # shellcheck disable=SC1090
  set -a; . "$ENV_FILE"; set +a
fi
KEY="${GEMINI_API_KEY:-}"
MODEL="${GEMINI_MODEL:-gemini-3.8-flash}"
if [ -z "$KEY" ] || [ "$KEY" = "your-gemini-api-key-here" ]; then
  echo "NG: GEMINI_API_KEY が .env にありません。AI Studio (https://aistudio.google.com/apikey) で発行して .env に貼ってください。" >&2
  exit 1
fi
TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT
HTTP="$(curl -sS -o "$TMP" -w "%{http_code}" \
  "https://generativelanguage.googleapis.com/v1beta/models?pageSize=100" \
  -H "x-goog-api-key: $KEY")"
if [ "$HTTP" != "200" ]; then
  echo "NG: キーが無効か API が有効化されていません (HTTP $HTTP)。" >&2
  head -c 400 "$TMP"; echo >&2
  exit 2
fi
if grep -q "\"name\": \"models/${MODEL}\"" "$TMP"; then
  echo "OK: キー有効、モデル ${MODEL} はこのキーで利用可です。"
  exit 0
fi
echo "NG: モデル ${MODEL} はこのキーでは一覧にありません。利用可の generateContent 対応モデル:" >&2
grep -o '"name": "models/[^"]*"' "$TMP" | sed 's/"name": "models\///; s/"//' | sort -u | head -30 >&2
echo "→ .env の GEMINI_MODEL を上のいずれかに変えてください (例: gemini-3.8-flash が無い場合は一覧から flash 系を選ぶ)。" >&2
exit 3
