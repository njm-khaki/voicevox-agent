#!/bin/sh
# Web フロントエンドのテスト (vitest) を実行する。実サービスには接続しない。
set -e
cd "$(dirname "$0")/../web"
# node_modules が途中までしか無い、または package-lock が変わった場合は
# 再インストールする (古い依存のままテストしないため、ロックのハッシュで判定)
LOCK_HASH=$(sha256sum package-lock.json | cut -d' ' -f1)
if [ ! -x node_modules/.bin/vitest ] \
   || [ "$(cat node_modules/.package-lock-hash 2>/dev/null)" != "$LOCK_HASH" ]; then
  npm ci
  echo "$LOCK_HASH" > node_modules/.package-lock-hash
fi
npm test
