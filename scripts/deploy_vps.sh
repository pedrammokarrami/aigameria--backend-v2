#!/usr/bin/env bash
# Deploy the Aigameria ADK backend to /opt/aigameria-adk-backend on the VPS.
#
# Run it ON the VPS from the repository checkout of the approved commit:
#   sudo bash scripts/deploy_vps.sh
#
# It never touches other services: the backend gets its own Compose project,
# its own Redis container, its own loopback port (8095) and its own Nginx
# snippet. Before changing anything it keeps a root-only copy of the current
# target directory (including its .env) under /opt/aigameria-backend-backups,
# and scripts/rollback_vps.sh restores it.
set -euo pipefail

TARGET_DIR="${AIGAMERIA_TARGET_DIR:-/opt/aigameria-adk-backend}"
BACKUP_ROOT="${AIGAMERIA_BACKUP_DIR:-/opt/aigameria-backend-backups}"
SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NGINX_SNIPPET="/etc/nginx/snippets/aigameria-ai.conf"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_DIR="${BACKUP_ROOT}/${STAMP}"

log() { printf '\n[deploy] %s\n' "$*"; }

if [ "$(id -u)" -eq 0 ]; then
  SUDO=""
else
  SUDO="sudo"
fi

log "0/8 backup of the current deployment -> ${BACKUP_DIR}"
if [ -f "$TARGET_DIR/docker-compose.yml" ]; then
  TARGET_REAL="$(cd "$TARGET_DIR" && pwd -P)"
  $SUDO mkdir -p "$BACKUP_ROOT"
  BACKUP_ROOT_REAL="$(cd "$BACKUP_ROOT" && pwd -P)"
  case "${BACKUP_ROOT_REAL}/" in
    "$TARGET_REAL"/*)
      log "WARNING: the backup ${BACKUP_ROOT_REAL} is inside the target; a later rollback would refuse it"
      ;;
  esac
  $SUDO mkdir -p "$BACKUP_DIR"
  $SUDO chmod 700 "$BACKUP_ROOT" "$BACKUP_DIR"
  $SUDO rsync -a --exclude .aigameria-backup "$TARGET_DIR"/ "$BACKUP_DIR"/
  printf 'target=%s\nstamp=%s\n' "$TARGET_DIR" "$STAMP" \
    | $SUDO tee "$BACKUP_DIR/.aigameria-backup" >/dev/null
  $SUDO chmod 600 "$BACKUP_DIR/.aigameria-backup"
  log "backup marker written (.aigameria-backup); it holds no secret"
  log "rollback: sudo bash ${TARGET_DIR}/scripts/rollback_vps.sh ${BACKUP_DIR}"
else
  log "no current deployment found; nothing to back up"
fi

log "1/8 preparing ${TARGET_DIR}"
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
if ! $SUDO grep -q '^AIGAMERIA_ADMIN_TOKEN=.' "$TARGET_DIR/.env"; then
  log "WARNING: AIGAMERIA_ADMIN_TOKEN is empty; the Free Tokens admin API fails closed (401) in production"
  log "         (development only opt-in: AIGAMERIA_ENVIRONMENT=development + AIGAMERIA_ADMIN_ALLOW_OPEN=true)"
fi
if ! $SUDO grep -q '^AIGAMERIA_NVIDIA_API_KEY=.' "$TARGET_DIR/.env"; then
  log "note: AIGAMERIA_NVIDIA_API_KEY is empty; NVIDIA source #2 stays keyless (not configured)"
fi

log "2/8 building and starting the isolated stack"
cd "$TARGET_DIR"
$SUDO docker compose up -d --build

# The admin token is read from .env and given to curl on stdin (-K -), so it
# never appears in process arguments, the history or this log.
ADMIN_TOKEN="$($SUDO grep -m1 '^AIGAMERIA_ADMIN_TOKEN=' "$TARGET_DIR/.env" | cut -d= -f2- | tr -d '\r"' || true)"
admin_curl() {
  if [ -n "${ADMIN_TOKEN:-}" ]; then
    printf 'header = "X-Admin-Token: %s"\n' "$ADMIN_TOKEN" | curl -fsS -K - "$@"
  else
    curl -fsS "$@"
  fi
}

log "3/8 waiting for /health"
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

log "3b/8 production health of NVIDIA source #2 (admin API: X-Admin-Token when set)"
if admin_curl --max-time 10 http://127.0.0.1:8095/health/nvidia; then
  printf '\n'
else
  printf '\n'
  log "note: /health/nvidia answered 401 — the admin API fails closed; set AIGAMERIA_ADMIN_TOKEN in .env"
fi

log "3c/8 Free Tokens Repository API (real state, no network call)"
if admin_curl --max-time 15 http://127.0.0.1:8095/api/v1/free-tokens \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); print("ok=", d.get("ok"), "sources=", [(s["provider"], s["configured"]) for s in d.get("sources", [])], "live_total=", d["totals"]["live"]["total_tokens"], "baseline_total=", d["totals"]["baseline"]["total_tokens"])'; then
  true
else
  log "note: /api/v1/free-tokens answered 401 — set AIGAMERIA_ADMIN_TOKEN in .env to read it"
fi

log "4/8 installing the Nginx snippet"
if [ -d /etc/nginx/snippets ]; then
  $SUDO cp "$TARGET_DIR/deploy/nginx/aigameria-ai.conf" "$NGINX_SNIPPET"
  log "installed $NGINX_SNIPPET"
  log "add this line inside the :443 server block of your site (once):"
  log "    include /etc/nginx/snippets/aigameria-ai.conf;"
  log "then run: sudo nginx -t && sudo systemctl reload nginx"
else
  log "no /etc/nginx/snippets directory found; skipping Nginx installation"
fi

log "5/8 live end-to-end smoke test"
python3 "$TARGET_DIR/scripts/smoke_test.py" --base http://127.0.0.1:8095

log "5b/8 live curl evidence (Persian + English, raw JSON saved)"
bash "$TARGET_DIR/scripts/live_curl_tests.sh" http://127.0.0.1:8095 || true

log "6/8 done. Container state:"
$SUDO docker compose ps
log "backup kept at: ${BACKUP_DIR}"
log "rollback: sudo bash ${TARGET_DIR}/scripts/rollback_vps.sh ${BACKUP_DIR}"
