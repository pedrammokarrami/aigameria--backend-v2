#!/usr/bin/env bash
# Validate deploy_vps.sh and rollback_vps.sh without Docker, Nginx or a server.
#
# Run in CI (as root):  sudo bash scripts/verify_deploy_rollback.sh
#
# Stubs docker, curl and python3 in a temp PATH, runs the real deploy of this
# repository into a temp target, breaks the target, runs the real rollback and
# checks that code and .env are restored and that no token is printed. The
# token values below are fake test values, not real secrets.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

TARGET="$WORK/target"
BACKUPS="$WORK/backups"
BIN="$WORK/bin"
mkdir -p "$TARGET" "$BACKUPS" "$BIN"

OLD_ADMIN="test-admin-token-1"
OLD_NVIDIA="test-nvidia-key-1"

fail() { printf '[FAIL] %s\n' "$*" >&2; exit 1; }
pass() { printf '[PASS] %s\n' "$*"; }

# --- stubs ------------------------------------------------------------------
cat > "$BIN/docker" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "docker $*" >> "${AIGAMERIA_STUB_LOG:-/dev/null}"
exit 0
EOF
cat > "$BIN/curl" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "curl $*" >> "${AIGAMERIA_STUB_LOG:-/dev/null}"
case "$*" in
  *-K*) cat > /dev/null 2>&1 || true ;;
esac
body=""
for arg in "$@"; do
  case "$arg" in
    *"/health/nvidia"*) body='{"ok":true,"status":"not_configured"}' ;;
    *"/api/v1/free-tokens"*) body='{"ok":true,"totals":{"live":{"total_tokens":0},"baseline":{"total_tokens":291}}}' ;;
    *"/health"*) body='{"status":"ok"}' ;;
  esac
done
[ -n "$body" ] && printf '%s\n' "$body"
exit 0
EOF
cat > "$BIN/python3" <<'EOF'
#!/usr/bin/env bash
# The deploy script only uses python3 for smoke_test.py and the JSON print.
cat > /dev/null 2>&1 || true
exit 0
EOF
chmod +x "$BIN/docker" "$BIN/curl" "$BIN/python3"

STUB_LOG="$WORK/stub.log"
export AIGAMERIA_STUB_LOG="$STUB_LOG"
export PATH="$BIN:$PATH"

# --- the state before the deploy --------------------------------------------
printf 'old release\n' > "$TARGET/release.txt"
printf 'services:\n  test: {}\n' > "$TARGET/docker-compose.yml"
{
  printf 'AIGAMERIA_ENVIRONMENT=production\n'
  printf 'AIGAMERIA_ADMIN_TOKEN=%s\n' "$OLD_ADMIN"
  printf 'AIGAMERIA_NVIDIA_API_KEY=%s\n' "$OLD_NVIDIA"
  printf 'AIGAMERIA_DEEPSEEK_API_KEY=test-deepseek-key-1\n'
} > "$TARGET/.env"

# --- the deploy -------------------------------------------------------------
DEPLOY_LOG="$WORK/deploy.log"
AIGAMERIA_TARGET_DIR="$TARGET" AIGAMERIA_BACKUP_DIR="$BACKUPS" \
  bash "$REPO_DIR/scripts/deploy_vps.sh" > "$DEPLOY_LOG" 2>&1 \
  || { cat "$DEPLOY_LOG"; fail "deploy_vps.sh exited non-zero"; }
pass "deploy_vps.sh ran to completion"

BACKUP_MADE="$(ls -1d "$BACKUPS"/*/ 2>/dev/null | head -1 || true)"
[ -n "$BACKUP_MADE" ] || fail "no backup created"
[ -f "$BACKUP_MADE/release.txt" ] || fail "backup is missing the old release.txt"
grep -q "AIGAMERIA_ADMIN_TOKEN=$OLD_ADMIN" "$BACKUP_MADE/.env" \
  || fail "backup is missing the old .env"
pass "pre-deploy backup holds the old code and .env"

grep -q "AIGAMERIA_ADMIN_TOKEN=$OLD_ADMIN" "$TARGET/.env" \
  || fail "deploy replaced the target .env"
[ -f "$TARGET/Dockerfile" ] || fail "deploy did not sync the code"
[ ! -e "$TARGET/release.txt" ] || fail "deploy did not remove files absent from the source"
pass "deploy kept .env and synced the code"

if grep -q "$OLD_ADMIN" "$DEPLOY_LOG" || grep -q "$OLD_NVIDIA" "$DEPLOY_LOG"; then
  fail "deploy printed the admin token or the provider key"
fi
if grep -q "$OLD_ADMIN" "$STUB_LOG" || grep -q "$OLD_NVIDIA" "$STUB_LOG"; then
  fail "the token reached a process argument (stub log)"
fi
pass "deploy output and process arguments hold no token"

# --- simulate a bad deploy, then roll back ----------------------------------
printf 'broken release\n' > "$TARGET/release.txt"
printf 'AIGAMERIA_ADMIN_TOKEN=bad\n' > "$TARGET/.env"

ROLLBACK_LOG="$WORK/rollback.log"
AIGAMERIA_TARGET_DIR="$TARGET" AIGAMERIA_BACKUP_DIR="$BACKUPS" \
  bash "$REPO_DIR/scripts/rollback_vps.sh" > "$ROLLBACK_LOG" 2>&1 \
  || { cat "$ROLLBACK_LOG"; fail "rollback_vps.sh exited non-zero"; }
pass "rollback_vps.sh ran to completion (newest backup by default)"

[ "$(cat "$TARGET/release.txt")" = "old release" ] \
  || fail "rollback did not restore release.txt"
grep -q "AIGAMERIA_ADMIN_TOKEN=$OLD_ADMIN" "$TARGET/.env" \
  || fail "rollback did not restore .env"
[ -d "$BACKUP_MADE" ] || fail "rollback removed the backup"
[ ! -e "$TARGET/.aigameria-backup" ] \
  || fail "the backup marker leaked into the target"
pass "rollback restored code and .env and kept the backup"

grep -q "docker compose up -d --build" "$STUB_LOG" \
  || fail "rollback did not rebuild the stack"
pass "rollback rebuilt the isolated Compose stack"

if grep -q "$OLD_ADMIN" "$ROLLBACK_LOG" || grep -q "$OLD_NVIDIA" "$ROLLBACK_LOG"; then
  fail "rollback printed the admin token or the provider key"
fi
pass "rollback output prints no token"

AIGAMERIA_TARGET_DIR="$TARGET" AIGAMERIA_BACKUP_DIR="$BACKUPS" \
  bash "$REPO_DIR/scripts/rollback_vps.sh" "$BACKUP_MADE" >/dev/null 2>&1 \
  || fail "an explicit backup dir was refused"
EMPTY="$WORK/empty-backup"
mkdir -p "$EMPTY"
if AIGAMERIA_TARGET_DIR="$TARGET" AIGAMERIA_BACKUP_DIR="$BACKUPS" \
  bash "$REPO_DIR/scripts/rollback_vps.sh" "$EMPTY" >/dev/null 2>&1; then
  fail "rollback accepted a directory without docker-compose.yml"
fi
pass "rollback takes an explicit backup and refuses one without docker-compose.yml"

# --- rollback safety guards ------------------------------------------------
NO_MARKER="$WORK/no-marker"
mkdir -p "$NO_MARKER"
cp "$BACKUP_MADE/docker-compose.yml" "$NO_MARKER/docker-compose.yml"
if AIGAMERIA_TARGET_DIR="$TARGET" AIGAMERIA_BACKUP_DIR="$BACKUPS" \
  bash "$REPO_DIR/scripts/rollback_vps.sh" "$NO_MARKER" >/dev/null 2>&1; then
  fail "rollback accepted a folder without the .aigameria-backup marker"
fi
AIGAMERIA_ROLLBACK_FORCE=1 AIGAMERIA_TARGET_DIR="$TARGET" \
  AIGAMERIA_BACKUP_DIR="$BACKUPS" \
  bash "$REPO_DIR/scripts/rollback_vps.sh" "$NO_MARKER" >/dev/null 2>&1 \
  || fail "AIGAMERIA_ROLLBACK_FORCE=1 did not override the missing marker"
pass "rollback needs the backup marker unless AIGAMERIA_ROLLBACK_FORCE=1"

if AIGAMERIA_TARGET_DIR="$TARGET" AIGAMERIA_BACKUP_DIR="$BACKUPS" \
  bash "$REPO_DIR/scripts/rollback_vps.sh" "$TARGET" >/dev/null 2>&1; then
  fail "rollback accepted the target itself as the backup"
fi
INSIDE="$TARGET/inside-backup"
mkdir -p "$INSIDE"
cp -a "$BACKUP_MADE/." "$INSIDE/"
if AIGAMERIA_TARGET_DIR="$TARGET" AIGAMERIA_BACKUP_DIR="$BACKUPS" \
  bash "$REPO_DIR/scripts/rollback_vps.sh" "$INSIDE" >/dev/null 2>&1; then
  fail "rollback accepted a backup inside the target"
fi
[ -f "$INSIDE/.aigameria-backup" ] || fail "the inside backup was lost"
pass "rollback refuses the target itself and a backup inside the target"

bash -n "$REPO_DIR/scripts/deploy_vps.sh" || fail "deploy_vps.sh has a syntax error"
bash -n "$REPO_DIR/scripts/rollback_vps.sh" || fail "rollback_vps.sh has a syntax error"
pass "both scripts parse (bash -n)"

printf '\nAll deploy/rollback checks passed.\n'
