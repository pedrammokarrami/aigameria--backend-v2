#!/bin/sh
# Container entrypoint for the Aigameria ADK backend.
#
# The VPS Compose stack sets AIGAMERIA_REDIS_URL to its own dedicated
# aigameria-adk-redis service, so nothing local is started there.
#
# A single-container deployment (FreeMilk preview / Cloud Run) has no Compose
# sidecar. When AIGAMERIA_REDIS_URL is unset or points at loopback, the
# bundled redis-server is started on 127.0.0.1:6379 with append-only
# persistence, so the Token Vault store, ledger and health state are real
# Redis keys instead of the in-process fallback. Its data lives on the
# container filesystem (/app/redis-data), so it survives a process restart
# inside the container but not a container replacement; point
# AIGAMERIA_REDIS_URL at an external Redis (for example a managed TLS
# rediss:// URL) for storage that outlives the container.
set -eu

REDIS_URL="${AIGAMERIA_REDIS_URL:-redis://127.0.0.1:6379/3}"

case "$REDIS_URL" in
  ""|redis://127.0.0.1*|redis://localhost*|rediss://127.0.0.1*|rediss://localhost*)
    if command -v redis-server >/dev/null 2>&1; then
      DATA_DIR="${AIGAMERIA_LOCAL_REDIS_DIR:-/app/redis-data}"
      mkdir -p "$DATA_DIR"
      if ! redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1; then
        redis-server \
          --bind 127.0.0.1 --port 6379 \
          --appendonly yes --appendfsync everysec \
          --save 60 1 \
          --dir "$DATA_DIR" \
          --logfile "$DATA_DIR/redis.log" \
          --pidfile "$DATA_DIR/redis.pid" \
          --maxmemory 64mb --maxmemory-policy volatile-lru \
          --daemonize yes || true
        tries=0
        while [ "$tries" -lt 25 ]; do
          if redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1; then
            break
          fi
          tries=$((tries + 1))
          sleep 0.2
        done
      fi
    fi
    ;;
esac

exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8080}" \
  --proxy-headers --forwarded-allow-ips='*'
