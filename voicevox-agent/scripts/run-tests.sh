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
# 依存が入っていない、または requirements が変わった場合は再インストールする。
# import の成否だけでは、古い依存が入った既存 venv で新しい固定バージョンを
# 検証できていることにならないため、requirements のハッシュで判定する
REQ_HASH=$(cat api/requirements.txt api/requirements-dev.txt | sha256sum | cut -d' ' -f1)
if ! "$VENV/bin/python" -c "import pytest, mypy" >/dev/null 2>&1 \
   || [ "$(cat "$VENV/.requirements-hash" 2>/dev/null)" != "$REQ_HASH" ]; then
  "$VENV/bin/pip" install -q -r api/requirements-dev.txt
  echo "$REQ_HASH" > "$VENV/.requirements-hash"
fi
"$VENV/bin/python" -m pytest api/tests -v "$@"
echo "--- 型チェック (mypy) ---"
"$VENV/bin/python" -m mypy api/app
