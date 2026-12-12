#!/usr/bin/env bash
set -euo pipefail
BASE="${1:-http://localhost:8000}"
curl -fsS "$BASE/health"; echo
curl -fsS "$BASE/api/v1/speakers" | head -c 400; echo
echo "Swagger UI: $BASE/docs"
