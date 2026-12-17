#!/bin/sh
# Web フロントエンドのテスト (vitest) を実行する。実サービスには接続しない。
set -e
cd "$(dirname "$0")/../web"
# node_modules が途中までしか無い状態でも自己修復する
if [ ! -x node_modules/.bin/vitest ]; then
  npm ci
fi
npm test
