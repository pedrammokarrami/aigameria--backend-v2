#!/usr/bin/env bash
# Roll the Aigameria ADK backend on the VPS back to a deploy backup.
#
#   sudo bash scripts/rollback_vps.sh                 # the newest backup
#   sudo bash scripts/rollback_vps.sh /opt/aigameria-backend-backups/<stamp>
#
# Restores the target directory exactly as it was before a deploy (code and
# its .env), rebuilds the isolated Compose project and waits for /health.
# It never touches other services or Nginx.
set -euo pipefail

TARGET_DIR="${AIGAMERIA_TARGET_DIR:-/opt/aigameria-adk-backend}"
BACKUP_ROOT="${AIGAMERIA_BACKUP_DIR:-/opt/aigameria-backend-backups}"
NGINX_SNIPPET="/etc/nginx/snippets/aigameria-ai.conf"

log() { printf '\n[rollback] %s\n' "$*"; }

if [ "$(id -u)" -eq 0 ]; then
  SUDO=""
else
  SUDO="sudo"
fi

BACKUP_DIR="${1:-}"
if [ -z "$BACKUP_DIR" ]; then
  BACKUP_DIR="$(ls -1d "${BACKUP_ROOT}"/*/ 2>/dev/null | sort | tail -1 || true)"
  BACKUP_DIR="${BACKUP_DIR%/}"
fi
if [ -z "$BACKUP_DIR" ] || [ ! -d "$BACKUP_DIR" ]; then
  log "no backup directory found under ${BACKUP_ROOT}; nothing rolled back"
  exit 1
fi
if [ ! -f "$BACKUP_DIR/docker-compose.yml" ]; then
  log "${BACKUP_DIR} has no docker-compose.yml; refusing to restore it"
  exit 1
fi

log "1/5 restoring ${TARGET_DIR} from ${BACKUP_DIR}"
$SUDO mkdir -p "$TARGET_DIR"
$SUDO rsync -a --delete "$BACKUP_DIR"/ "$TARGET_DIR"/

log "2/5 rebuilding and starting the isolated stack"
cd "$TARGET_DIR"
$SUDO docker compose up -d --build

log "3/5 waiting for /health"
healthy=0
for _ in $(seq 1 60); do
  if curl -fsS --max-time 5 http://127.0.0.1:8095/health >/dev/null 2>&1; then
    healthy=1
    break
  fi
  sleep 2
done
if [ "$healthy" -ne 1 ]; then
  log "backend did not become healthy after rollback; last 80 log lines:"
  $SUDO docker compose logs --tail=80 aigameria-adk-backend || true
  exit 1
fi
curl -fsS http://127.0.0.1:8095/health
printf '\n'

log "4/5 reinstalling the Nginx snippet from the restored tree"
if [ -d /etc/nginx/snippets ] && [ -f "$TARGET_DIR/deploy/nginx/aigameria-ai.conf" ]; then
  $SUDO cp "$TARGET_DIR/deploy/nginx/aigameria-ai.conf" "$NGINX_SNIPPET"
  log "installed $NGINX_SNIPPET; run: sudo nginx -t && sudo systemctl reload nginx"
fi

log "5/5 done. Container state:"
$SUDO docker compose ps
log "restored from: ${BACKUP_DIR}"
