#!/bin/sh
# Web フロントエンドのテスト (vitest) を実行する。実サービスには接続しない。
set -e
cd "$(dirname "$0")/../web"
if [ ! -d node_modules ]; then
  npm ci
fi
npm test
