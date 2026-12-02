#!/usr/bin/env bash
# Live curl checks with raw outputs for a report.
#
#   bash scripts/live_curl_tests.sh http://127.0.0.1:8095
#   bash scripts/live_curl_tests.sh https://<domain>/aigameria-ai
#
# Writes every raw JSON body to a timestamped folder and prints the HTTP code
# and latency of each request, plus the answer language, cache tier and step
# count (when jq is available).
set -uo pipefail

BASE="${1:-http://127.0.0.1:8095}"
OUT="${2:-live-curl-$(date +%Y%m%d-%H%M%S)}"
mkdir -p "$OUT"

now_ms() { date +%s%3N; }

run() {
  local name="$1"
  shift
  local start end code
  start=$(now_ms)
  code=$(curl -sS -o "$OUT/$name.json" -w '%{http_code}' "$@")
  end=$(now_ms)
  printf '%-20s HTTP %s in %sms -> %s\n' "$name" "$code" "$((end - start))ms" "$OUT/$name.json"
  if command -v jq >/dev/null 2>&1; then
    jq -r '"  answer_language=\(.answer_language // "-")  cache_tier=\(.cache_tier // "-")  steps=\((.structured.steps // []) | length)  sources=\((.structured.sources // []) | length)"' \
      "$OUT/$name.json" 2>/dev/null || true
    jq -r '.markdown[0:400] // empty' "$OUT/$name.json" 2>/dev/null | head -12 | sed 's/^/  | /'
  fi
}

echo "== health =="
curl -sS --max-time 15 "$BASE/health" | tee "$OUT/health.json"
echo

run persian_build \
  -X POST "$BASE/api/v1/ask" \
  -H 'Content-Type: application/json' \
  --data-binary '{"question":"چطور بهترین بیلد، لوداوت و تنظیمات Meta را برای Warzone بسازم؟","game":"Call of Duty Warzone","topic":"build and settings"}'

run persian_build_repeat \
  -X POST "$BASE/api/v1/ask" \
  -H 'Content-Type: application/json' \
  --data-binary '{"question":"چطور بهترین بیلد، لوداوت و تنظیمات Meta را برای Warzone بسازم؟","game":"Call of Duty Warzone","topic":"build and settings"}'

run english_fps \
  -X POST "$BASE/api/v1/ask" \
  -H 'Content-Type: application/json' \
  --data-binary '{"question":"Best FPS settings and sensitivity for CS2?","game":"Counter-Strike 2","topic":"best settings"}'

run english_fps_repeat \
  -X POST "$BASE/api/v1/ask" \
  -H 'Content-Type: application/json' \
  --data-binary '{"question":"Best FPS settings and sensitivity for CS2?","game":"Counter-Strike 2","topic":"best settings"}'

echo
echo "Raw outputs: $OUT"
