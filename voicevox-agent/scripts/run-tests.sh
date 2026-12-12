#!/usr/bin/env bash
# テスト実行: 専用 venv を作り、pytest を実行する (実サービスには接続しない)
set -euo pipefail
cd "$(dirname "$0")/.."
VENV=".venv-test"
if [ ! -d "$VENV" ]; then
  python3 -m venv "$VENV"
  "$VENV/bin/pip" install -q -r api/requirements-dev.txt
fi
"$VENV/bin/python" -m pytest api/tests -v "$@"
echo "--- 型チェック (mypy) ---"
"$VENV/bin/python" -m mypy api/app
