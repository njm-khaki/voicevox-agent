#!/usr/bin/env bash
# テスト実行: 専用 venv を作り、pytest を実行する (実サービスには接続しない)
set -euo pipefail
cd "$(dirname "$0")/.."
VENV=".venv-test"
# ensurepip 不在などで作りかけの venv が残っている場合は作り直す
if [ ! -x "$VENV/bin/python" ] || [ ! -x "$VENV/bin/pip" ]; then
  rm -rf "$VENV"
  python3 -m venv "$VENV"
fi
# venv ディレクトリだけ残って依存が入っていない状態でも自己修復する
if ! "$VENV/bin/python" -c "import pytest, mypy" >/dev/null 2>&1; then
  "$VENV/bin/pip" install -q -r api/requirements-dev.txt
fi
"$VENV/bin/python" -m pytest api/tests -v "$@"
echo "--- 型チェック (mypy) ---"
"$VENV/bin/python" -m mypy api/app
