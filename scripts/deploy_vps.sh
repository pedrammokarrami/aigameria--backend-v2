#!/usr/bin/env bash
# Deploy the Aigameria ADK backend to /opt/aigameria-adk-backend on the VPS.
#
# Run it ON the VPS from the repository checkout:
#   sudo bash scripts/deploy_vps.sh
#
# It never touches other services: the backend gets its own Compose project,
# its own Redis container, its own loopback port (8095) and its own Nginx snippet.
set -euo pipefail

TARGET_DIR="${AIGAMERIA_TARGET_DIR:-/opt/aigameria-adk-backend}"
SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NGINX_SNIPPET="/etc/nginx/snippets/aigameria-ai.conf"

log() { printf '\n[deploy] %s\n' "$*"; }

if [ "$(id -u)" -eq 0 ]; then
  SUDO=""
else
  SUDO="sudo"
fi

log "1/6 preparing ${TARGET_DIR}"
$SUDO mkdir -p "$TARGET_DIR"
if [ "$(cd "$SOURCE_DIR" && pwd -P)" != "$(cd "$TARGET_DIR" && pwd -P)" ]; then
  $SUDO rsync -a --delete \
    --exclude .git --exclude .venv --exclude .venv/ \
    --exclude __pycache__ --exclude .pytest_cache \
    --exclude .env \
    "$SOURCE_DIR"/ "$TARGET_DIR"/
fi
if [ ! -f "$TARGET_DIR/.env" ]; then
  $SUDO cp "$TARGET_DIR/.env.example" "$TARGET_DIR/.env"
  log "created $TARGET_DIR/.env from .env.example (review it before production)"
fi

log "2/6 building and starting the isolated stack"
cd "$TARGET_DIR"
$SUDO docker compose up -d --build

log "3/6 waiting for /health"
healthy=0
for _ in $(seq 1 60); do
  if curl -fsS --max-time 5 http://127.0.0.1:8095/health >/dev/null 2>&1; then
    healthy=1
    break
  fi
  sleep 2
done
if [ "$healthy" -ne 1 ]; then
  log "backend did not become healthy; last 80 log lines:"
  $SUDO docker compose logs --tail=80 aigameria-adk-backend || true
  exit 1
fi
curl -fsS http://127.0.0.1:8095/health
printf '\n'

log "4/6 installing the Nginx snippet"
if [ -d /etc/nginx/snippets ]; then
  $SUDO cp "$TARGET_DIR/deploy/nginx/aigameria-ai.conf" "$NGINX_SNIPPET"
  log "installed $NGINX_SNIPPET"
  log "add this line inside the :443 server block of your site (once):"
  log "    include /etc/nginx/snippets/aigameria-ai.conf;"
  log "then run: sudo nginx -t && sudo systemctl reload nginx"
else
  log "no /etc/nginx/snippets directory found; skipping Nginx installation"
fi

log "5/6 live end-to-end smoke test"
python3 "$TARGET_DIR/scripts/smoke_test.py" --base http://127.0.0.1:8095

log "5b/6 live curl evidence (Persian + English, raw JSON saved)"
bash "$TARGET_DIR/scripts/live_curl_tests.sh" http://127.0.0.1:8095 || true

log "6/6 done. Container state:"
$SUDO docker compose ps
