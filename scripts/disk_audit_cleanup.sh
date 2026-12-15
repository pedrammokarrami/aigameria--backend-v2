#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Aigameria VPS — disk audit and safe cleanup (Ubuntu 24.04)
#
#   sudo bash scripts/disk_audit_cleanup.sh audit        # read-only survey
#   sudo bash scripts/disk_audit_cleanup.sh clean        # dry run, deletes nothing
#   sudo bash scripts/disk_audit_cleanup.sh clean --apply
#   sudo bash scripts/disk_audit_cleanup.sh clean --apply --aggressive
#   sudo bash scripts/disk_audit_cleanup.sh verify       # health after cleanup
#   sudo bash scripts/disk_audit_cleanup.sh all          # audit + dry run
#
# Default (`clean` without --apply) only reports what would go. With --apply
# it deletes re-creatable caches and old logs, and nothing else. It never
# touches Docker volumes, databases, .env files, git history, project sources,
# node_modules of a live project, or any backup. Every deletion is logged.
# Output: $OUT (default /var/log/aigameria-disk-audit/<timestamp>.log)
# ---------------------------------------------------------------------------
set -u
export LC_ALL=C

MODE="${1:-audit}"
shift || true
APPLY=0
AGGRESSIVE=0
for arg in "$@"; do
  case "$arg" in
    --apply) APPLY=1 ;;
    --aggressive) AGGRESSIVE=1 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_DIR="${AIGAMERIA_AUDIT_DIR:-/var/log/aigameria-disk-audit}"
if [ "$(id -u)" -ne 0 ] || ! mkdir -p "$OUT_DIR" 2>/dev/null; then
  OUT_DIR="/tmp/aigameria-disk-audit"
  mkdir -p "$OUT_DIR"
fi
OUT="$OUT_DIR/$MODE-$STAMP.log"
exec > >(tee -a "$OUT") 2>&1

BYTES_FREED=0
ITEMS_REMOVED=0
JOURNAL_KEEP="${JOURNAL_KEEP:-14d}"
LOG_KEEP_DAYS="${LOG_KEEP_DAYS:-14}"
TMP_KEEP_DAYS="${TMP_KEEP_DAYS:-7}"
DOCKER_BUILD_KEEP_HOURS="${DOCKER_BUILD_KEEP_HOURS:-168}"
PROTECTED_ROOT="/opt/aigameria-adk-backend"

say()     { printf '%s\n' "$*"; }
section() { printf '\n==================== %s ====================\n' "$*"; }
sub()     { printf '\n--- %s\n' "$*"; }
free_bytes() { df -B1 --output=avail / | tail -1 | tr -d ' '; }
size_of() { if [ -e "$1" ]; then du -sB1 -- "$1" 2>/dev/null | awk '{print $1}'; else echo 0; fi; }
h() { numfmt --to=iec --suffix=B "${1:-0}" 2>/dev/null || echo "${1:-0}B"; }
run() { say "\$ $*"; "$@"; }

# bytes docker says it could reclaim from images + build cache (estimate)
docker_reclaimable() {
  command -v docker >/dev/null 2>&1 || { echo 0; return; }
  docker info >/dev/null 2>&1 || { echo 0; return; }
  docker system df --format '{{.Type}}|{{.Reclaimable}}' 2>/dev/null | while IFS='|' read -r t r; do
    case "$t" in Images|"Build Cache") ;; *) continue ;; esac
    num=$(printf '%s' "$r" | grep -oE '^[0-9]+(\.[0-9]+)?' || echo 0)
    unit=$(printf '%s' "$r" | grep -oE '[kKMGT]?B' | head -1)
    mult=1
    case "$unit" in kB) mult=1000 ;; MB) mult=1000000 ;; GB) mult=1000000000 ;; TB) mult=1000000000000 ;; esac
    awk -v n="$num" -v m="$mult" 'BEGIN{printf "%d\n", n*m}'
  done | awk '{s+=$1} END{print s+0}'
}

is_protected() {
  case "$1" in
    ""|/) return 0 ;;
    /bin|/boot|/dev|/etc|/home|/lib|/lib32|/lib64|/media|/mnt|/opt|/proc|/root|/run|/sbin|/srv|/sys|/tmp|/usr|/var) return 0 ;;
    /var/lib|/var/lib/docker|/var/lib/docker/volumes|/var/lib/docker/volumes/*) return 0 ;;
    /var/lib/containerd|/var/lib/postgresql|/var/lib/mysql|/var/lib/redis) return 0 ;;
    /var/www|/srv/*) return 0 ;;
    "$PROTECTED_ROOT"|"$PROTECTED_ROOT"/*) return 0 ;;
    *.env|*.env.*|*/.env|*/.env.*) return 0 ;;
    *.git|*.git/*|*/.git|*/.git/*) return 0 ;;
    */node_modules|*/node_modules/*) return 0 ;;
    *) return 1 ;;
  esac
}

rm_path() {
  local p="$1" s
  [ -e "$p" ] || [ -L "$p" ] || return 0
  if is_protected "$p"; then say "SKIP (protected): $p"; return 0; fi
  s=$(size_of "$p")
  if [ "$APPLY" -eq 1 ]; then
    if rm -rf -- "$p"; then
      BYTES_FREED=$((BYTES_FREED + s))
      ITEMS_REMOVED=$((ITEMS_REMOVED + 1))
      say "REMOVED  $(h "$s")  $p"
    else
      say "FAILED   $(h "$s")  $p"
    fi
  else
    say "WOULD REMOVE  $(h "$s")  $p"
  fi
}

# report a whole directory's leftovers by finding old files, deleting each
rm_old_files() { # $1=dir  $2=days  $3..=name-patterns
  local dir="$1" days="$2"; shift 2
  [ -d "$dir" ] || return 0
  local expr=()
  local first=1
  for pat in "$@"; do
    if [ "$first" -eq 1 ]; then expr+=(\( -name "$pat"); first=0; else expr+=( -o -name "$pat"); fi
  done
  expr+=(\))
  local n=0 total=0 f s
  while IFS= read -r -d '' f; do
    s=$(stat -c %s -- "$f" 2>/dev/null || echo 0)
    if [ "$APPLY" -eq 1 ]; then
      if rm -f -- "$f"; then
        BYTES_FREED=$((BYTES_FREED + s)); ITEMS_REMOVED=$((ITEMS_REMOVED + 1)); total=$((total + s)); n=$((n + 1))
      fi
    else
      total=$((total + s)); n=$((n + 1))
    fi
  done < <(find "$dir" -xdev -type f \( "${expr[@]}" \) -mtime +"$days" -print0 2>/dev/null)
  if [ "$n" -gt 0 ]; then
    if [ "$APPLY" -eq 1 ]; then
      say "removed $n old file(s) from $dir  ($(h "$total"))"
    else
      say "would remove $n old file(s) from $dir  ($(h "$total"))"
    fi
  else
    say "nothing old in $dir"
  fi
}

# ===========================================================================
# AUDIT — read only
# ===========================================================================
do_audit() {
  section "AUDIT $(date -u '+%F %T UTC')  host=$(hostname)"
  say "kernel: $(uname -sr)   os: $(. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME")"
  say "run as: $(id -un) (uid $(id -u))"
  [ "$(id -u)" -ne 0 ] && say "!! NOT ROOT — sizes will be incomplete; run with sudo"

  section "1. DISK, PARTITIONS, INODES"
  df -hT -x tmpfs -x devtmpfs -x squashfs
  free_bytes >/dev/null
  say ""
  df -h --output=source,fstype,size,used,avail,pcent,target / | sed 's/^/  /'
  say ""
  lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINT 2>/dev/null
  say ""
  say "inodes:"; df -i / | sed 's/^/  /'

  section "2. TOP 20 DIRECTORIES (whole disk, then /opt /var /root /home /srv)"
  du -x -d1 -B1 / 2>/dev/null | sort -rn | head -21 | while read -r s p; do
    printf '  %10s  %s\n' "$(h "$s")" "$p"
  done
  for top in /opt /var /root /home /srv; do
    [ -d "$top" ] || continue
    sub "$top (depth 2)"
    du -x -d2 -B1 "$top" 2>/dev/null | sort -rn | head -12 | while read -r s p; do
      printf '  %10s  %s\n' "$(h "$s")" "$p"
    done
  done

  section "3. TOP 30 LARGEST FILES (>= 20 MB)"
  find / -xdev -type f -size +20M -printf '%s\t%TY-%Tm-%Td\t%p\n' 2>/dev/null \
    | sort -rn | head -30 | while IFS=$'\t' read -r s d p; do
      printf '  %10s  %s  %s\n' "$(h "$s")" "$d" "$p"
    done

  section "4. BACKUPS / ARCHIVES / DB DUMPS / .bak (report only, never deleted)"
  find / -xdev -maxdepth 6 -type f \
    \( -name '*.tar.gz' -o -name '*.tgz' -o -name '*.tar' -o -name '*.zip' -o -name '*.7z' \
       -o -name '*.sql' -o -name '*.sql.gz' -o -name '*.dump' -o -name '*.bak' -o -name '*.old' \
       -o -iname '*backup*' \) -size +5M -printf '%s\t%TY-%Tm-%Td\t%p\n' 2>/dev/null \
    | sort -rn | head -40 | while IFS=$'\t' read -r s d p; do
      printf '  %10s  %s  %s\n' "$(h "$s")" "$d" "$p"
    done

  section "5. LOGS"
  say "journal: $(journalctl --disk-usage 2>/dev/null | sed 's/.*take/take/')"
  du -sh /var/log 2>/dev/null | sed 's/^/  total /'
  sub "largest files under /var/log"
  find /var/log -xdev -type f -printf '%s\t%TY-%Tm-%Td\t%p\n' 2>/dev/null \
    | sort -rn | head -15 | while IFS=$'\t' read -r s d p; do
      printf '  %10s  %s  %s\n' "$(h "$s")" "$d" "$p"
    done
  sub "rotated logs older than ${LOG_KEEP_DAYS} days"
  find /var/log -xdev -type f \( -name '*.gz' -o -name '*.xz' -o -name '*.1' -o -name '*.2' -o -name '*.old' \) \
    -mtime +"$LOG_KEEP_DAYS" -printf '  %10s  %TY-%Tm-%Td  %p\n' 2>/dev/null | head -30
  say "  (sum: $(find /var/log -xdev -type f \( -name '*.gz' -o -name '*.xz' -o -name '*.1' -o -name '*.2' -o -name '*.old' \) -mtime +"$LOG_KEEP_DAYS" -printf '%s\n' 2>/dev/null | awk '{s+=$1} END{print s+0}') bytes)"

  section "6. CACHES OF PACKAGE MANAGERS AND DEV TOOLS"
  for d in /var/cache/apt/archives /var/lib/apt/lists /var/cache/debconf /var/cache/man \
           /root/.npm /root/.cache /root/.cache/pip /root/.cache/ms-playwright /root/.cache/yarn \
           /root/.local/share/pnpm /root/.pnpm-store /root/.cache/go-build /root/go/pkg/mod \
           /root/.cargo/registry /root/.rustup /root/.gradle /root/.m2 /root/.bundle \
           /home/*/.npm /home/*/.cache /home/*/.cache/pip /home/*/.cache/ms-playwright \
           /home/*/.local/share/pnpm /home/*/.pnpm-store /home/*/.cache/yarn /home/*/.cache/go-build \
           /var/lib/snapd/cache /var/cache/snapd /var/crash /var/lib/systemd/coredump; do
    [ -e "$d" ] && printf '  %10s  %s\n' "$(h "$(size_of "$d")")" "$d"
  done
  if command -v snap >/dev/null 2>&1; then
    sub "disabled snap revisions (safe to drop, report only)"
    snap list --all 2>/dev/null | awk '/disabled/{printf "  %s %s rev %s\n", $1, $2, $3}'
  fi

  section "7. DOCKER"
  if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    docker system df 2>/dev/null | sed 's/^/  /'
    sub "compose projects"; docker compose ls --all 2>/dev/null | sed 's/^/  /'
    sub "containers (all)"; docker ps -a --format '  {{.Names}} | {{.Image}} | {{.Status}} | {{.Ports}}' 2>/dev/null
    sub "running"; docker ps --format '  {{.Names}} | {{.Image}} | {{.Status}}' 2>/dev/null
    sub "images"; docker images --format '  {{.Repository}}:{{.Tag}} | {{.Size}} | {{.CreatedSince}}' 2>/dev/null | head -40
    sub "dangling images"; docker images -f dangling=true --format '  {{.ID}} | {{.Size}}' 2>/dev/null
    sub "volumes (NEVER deleted by this script)"; docker volume ls --format '  {{.Name}} | {{.Driver}}' 2>/dev/null
    sub "build cache"; docker system df -v 2>/dev/null | sed -n '/Build cache/,$p' | head -10 | sed 's/^/  /'
    sub "docker root dir"; docker info --format '  {{.DockerRootDir}}' 2>/dev/null
    du -sh "$(docker info --format '{{.DockerRootDir}}' 2>/dev/null)" 2>/dev/null | sed 's/^/  total /'
  else
    say "docker not installed or daemon not running"
  fi

  section "8. BUILDS / node_modules / dist / build / .venv — report only"
  find /opt /srv /var/www /root /home -xdev -maxdepth 6 -type d \
    \( -name node_modules -o -name dist -o -name build -o -name .next -o -name .nuxt -o -name .venv -o -name __pycache__ \) \
    -prune -printf '%p\n' 2>/dev/null > /tmp/.ag_build_dirs.$$
  while IFS= read -r d; do
    printf '%s\t%s\t%s\n' "$(size_of "$d")" "$(stat -c %y -- "$d" 2>/dev/null | cut -c1-10)" "$d"
  done < /tmp/.ag_build_dirs.$$ | sort -rn | head -25 | while IFS=$'\t' read -r s d p; do
    printf '  %10s  %s  %s\n' "$(h "$s")" "$d" "$p"
  done
  rm -f /tmp/.ag_build_dirs.$$

  section "9. TEMP AND PARTIAL DOWNLOADS"
  du -sh /tmp /var/tmp /var/backups 2>/dev/null | sed 's/^/  /'
  find /tmp /var/tmp -xdev -type f -mtime +"$TMP_KEEP_DAYS" -printf '%s\t%TY-%Tm-%Td\t%p\n' 2>/dev/null \
    | sort -rn | head -20 | while IFS=$'\t' read -r s d p; do
      printf '  %10s  %s  %s\n' "$(h "$s")" "$d" "$p"
    done

  section "10. WHAT IS LIVE — services, ports, cron, pm2, git, domains"
  sub "systemd running services"
  systemctl list-units --type=service --state=running --no-pager --no-legend 2>/dev/null \
    | awk '{print "  " $1}' | head -60
  sub "systemd failed units"
  systemctl --failed --no-pager --no-legend 2>/dev/null | sed 's/^/  /' || echo "  none"
  sub "listening ports"
  ss -ltnpH 2>/dev/null | awk '{print "  " $4 "  " $6}' | sort -u | head -40
  sub "node / python processes"
  ps -eo user,pid,etimes,rss,args --sort=-rss 2>/dev/null \
    | grep -Ei 'node|python|uvicorn|gunicorn|pm2|next|vite|redis|postgres|mongo' \
    | grep -v grep | head -20 | sed 's/^/  /'
  sub "pm2"
  if command -v pm2 >/dev/null 2>&1; then
    pm2 list --no-color 2>/dev/null | sed 's/^/  /'
  else
    say "  pm2 not on PATH"
    for u in /root /home/*; do
      [ -x "$u/.nvm/versions/node" ] && true
      ls -d "$u"/.pm2 2>/dev/null | sed 's/^/  pm2 dir: /'
    done
  fi
  sub "cron"
  crontab -l 2>/dev/null | sed 's/^/  root: /'
  for f in /etc/cron.d/*; do [ -f "$f" ] && say "  $f:" && sed 's/^/    /' "$f"; done
  grep -rhs '^[^#]' /var/spool/cron/crontabs 2>/dev/null | sed 's/^/  user: /' | head -20
  sub "systemd timers"
  systemctl list-timers --all --no-pager --no-legend 2>/dev/null | awk '{print "  " $0}' | head -20
  sub "nginx vhosts and upstreams"
  if command -v nginx >/dev/null 2>&1; then
    grep -rhsE '^\s*(server_name|proxy_pass|root)\b' /etc/nginx/sites-enabled /etc/nginx/conf.d /etc/nginx/snippets 2>/dev/null \
      | sed 's/^\s*/  /' | sort -u | head -60
  fi
  sub "git repositories (path | branch | remote | dirty files | last commit)"
  find /opt /srv /var/www /root /home -xdev -maxdepth 6 -type d -name .git -prune -printf '%h\n' 2>/dev/null \
    | sort -u | head -40 | while IFS= read -r r; do
      b=$(git -C "$r" rev-parse --abbrev-ref HEAD 2>/dev/null || echo '?')
      u=$(git -C "$r" config --get remote.origin.url 2>/dev/null || echo 'no-remote')
      n=$(git -C "$r" status --porcelain 2>/dev/null | wc -l | tr -d ' ')
      d=$(git -C "$r" log -1 --format=%cs 2>/dev/null || echo '?')
      printf '  %s | %s | %s | dirty:%s | %s\n' "$r" "$b" "$u" "$n" "$d"
    done

  section "11. PROTECTED ASSETS — presence check (must stay intact)"
  for p in /opt/aigameria-adk-backend /opt/aigameria-adk-backend/.env \
           /etc/nginx /var/lib/docker/volumes /root/.ssh; do
    if [ -e "$p" ]; then say "  present: $p"; else say "  absent : $p"; fi
  done
  say "  .env files on disk: $(find /opt /srv /var/www /root /home -xdev -maxdepth 6 -name '.env' 2>/dev/null | wc -l | tr -d ' ')"
  say "  docker volumes    : $(docker volume ls -q 2>/dev/null | wc -l | tr -d ' ')"

  section "AUDIT SUMMARY"
  say "free now            : $(h "$(free_bytes)")   (df -B1 avail /)"
  say "reclaimable estimate: $(h "$(estimate_reclaimable)")   (from the sources below)"
  say "full log            : $OUT"
}

estimate_reclaimable() {
  local e=0
  e=$((e + $(size_of /var/cache/apt/archives)))
  e=$((e + $(size_of /var/lib/apt/lists)))
  e=$((e + $(docker_reclaimable)))
  for d in /root/.npm /root/.cache/pip /root/.cache/ms-playwright /root/.cache/yarn \
           /root/.local/share/pnpm /root/.pnpm-store /home/*/.npm /home/*/.cache/pip /home/*/.cache/ms-playwright; do
    [ -e "$d" ] && e=$((e + $(size_of "$d")))
  done
  e=$((e + $(find /var/log -xdev -type f \( -name '*.gz' -o -name '*.xz' -o -name '*.1' -o -name '*.2' -o -name '*.old' \) -mtime +"$LOG_KEEP_DAYS" -printf '%s\n' 2>/dev/null | awk '{s+=$1} END{print s+0}')))
  e=$((e + $(find /tmp /var/tmp -xdev -type f -mtime +"$TMP_KEEP_DAYS" -printf '%s\n' 2>/dev/null | awk '{s+=$1} END{print int(s)}')))
  echo "$e"
}

# ===========================================================================
# CLEAN — only re-creatable caches and old logs, only with --apply
# ===========================================================================
do_clean() {
  local before after
  before=$(free_bytes)
  section "CLEAN $(date -u '+%F %T UTC')   apply=$APPLY  aggressive=$AGGRESSIVE"
  say "free before: $(h "$before")"
  [ "$APPLY" -eq 0 ] && say "DRY RUN — nothing will be deleted. Re-run with --apply to delete."

  sub "1. APT caches"
  if command -v apt-get >/dev/null 2>&1; then
    local b a; b=$(size_of /var/cache/apt/archives)
    if [ "$APPLY" -eq 1 ]; then
      apt-get clean >/dev/null 2>&1; apt-get autoclean -y >/dev/null 2>&1
      a=$(size_of /var/cache/apt/archives); BYTES_FREED=$((BYTES_FREED + b - a))
      ITEMS_REMOVED=$((ITEMS_REMOVED + 1)); say "apt-get clean: freed $(h $((b - a)))"
    else
      say "would run apt-get clean + autoclean  ($(h "$b"))"
    fi
    say "  /var/lib/apt/lists: $(h "$(size_of /var/lib/apt/lists)")  (refreshed on next apt update; left alone)"
  else
    say "apt not present"
  fi

  sub "2. journald vacuum (keep $JOURNAL_KEEP)"
  if command -v journalctl >/dev/null 2>&1; then
    local jb ja
    jb=$(journalctl --disk-usage 2>/dev/null | grep -oE '[0-9.]+[KMGT]?B' | tail -1)
    if [ "$APPLY" -eq 1 ]; then
      journalctl --vacuum-time="$JOURNAL_KEEP" 2>&1 | tail -3 | sed 's/^/  /'
      ja=$(journalctl --disk-usage 2>/dev/null | grep -oE '[0-9.]+[KMGT]?B' | tail -1)
      say "  journal before=$jb after=$ja"
      ITEMS_REMOVED=$((ITEMS_REMOVED + 1))
    else
      say "would run journalctl --vacuum-time=$JOURNAL_KEEP  (currently $jb)"
    fi
  fi

  sub "3. Rotated logs older than ${LOG_KEEP_DAYS} days under /var/log"
  rm_old_files /var/log "$LOG_KEEP_DAYS" '*.gz' '*.xz' '*.1' '*.2' '*.old' '*.log.[0-9]*'

  sub "4. Crash dumps"
  rm_old_files /var/crash "$LOG_KEEP_DAYS" '*'
  if command -v coredumpctl >/dev/null 2>&1 && [ "$APPLY" -eq 1 ]; then
    coredumpctl --vacuum-time="${LOG_KEEP_DAYS}d" 2>&1 | tail -2 | sed 's/^/  /'
  fi

  sub "5. Docker: dangling images + build cache only (NO volumes, NO -a)"
  if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    if [ "$APPLY" -eq 1 ]; then
      say "--- dangling images"; docker image prune -f 2>&1 | sed 's/^/  /'
      say "--- build cache older than ${DOCKER_BUILD_KEEP_HOURS}h"
      docker builder prune -f --filter "until=${DOCKER_BUILD_KEEP_HOURS}h" 2>&1 | sed 's/^/  /'
      ITEMS_REMOVED=$((ITEMS_REMOVED + 1))
      say "--- volumes untouched: $(docker volume ls -q | wc -l | tr -d ' ') volume(s) still present"
    else
      say "would run: docker image prune -f"
      say "would run: docker builder prune -f --filter until=${DOCKER_BUILD_KEEP_HOURS}h"
      say "dangling images now: $(docker images -f dangling=true -q 2>/dev/null | wc -l | tr -d ' ')"
    fi
  else
    say "docker not available"
  fi

  sub "6. Package-manager caches (npm, pnpm, yarn, pip, playwright)"
  if command -v npm >/dev/null 2>&1; then
    local b; b=$(size_of /root/.npm)
    if [ "$APPLY" -eq 1 ]; then
      npm cache clean --force >/dev/null 2>&1; BYTES_FREED=$((BYTES_FREED + b - $(size_of /root/.npm))); ITEMS_REMOVED=$((ITEMS_REMOVED+1))
      say "npm cache cleaned (was $(h "$b"))"
    else say "would run npm cache clean --force (root, $(h "$b"))"; fi
  fi
  if command -v pnpm >/dev/null 2>&1; then
    if [ "$APPLY" -eq 1 ]; then pnpm store prune 2>&1 | tail -2 | sed 's/^/  /'; ITEMS_REMOVED=$((ITEMS_REMOVED+1));
    else say "would run pnpm store prune ($(h "$(size_of /root/.local/share/pnpm)"))"; fi
  fi
  if command -v yarn >/dev/null 2>&1; then
    if [ "$APPLY" -eq 1 ]; then yarn cache clean >/dev/null 2>&1; ITEMS_REMOVED=$((ITEMS_REMOVED+1));
    else say "would run yarn cache clean ($(h "$(size_of /root/.cache/yarn)"))"; fi
  fi
  if command -v pip >/dev/null 2>&1 || command -v pip3 >/dev/null 2>&1; then
    local pipc; pipc=$(command -v pip3 || command -v pip)
    if [ "$APPLY" -eq 1 ]; then "$pipc" cache purge >/dev/null 2>&1; ITEMS_REMOVED=$((ITEMS_REMOVED+1));
    else say "would run pip cache purge ($(h "$(size_of /root/.cache/pip)"))"; fi
  fi
  say "playwright browsers kept ($(h "$(size_of /root/.cache/ms-playwright)")) — a live job may need them"
  for d in /home/*/.npm /home/*/.cache/pip /home/*/.cache/yarn; do
    [ -e "$d" ] && say "  user cache left alone (needs that user's own shell): $d  $(h "$(size_of "$d")")"
  done

  sub "7. Temp files older than ${TMP_KEEP_DAYS} days (files only, system dirs excluded)"
  local n=0 total=0 f s
  while IFS= read -r -d '' f; do
    case "$f" in
      /tmp/systemd-private-*|/tmp/snap-private-tmp/*|/tmp/.X11-unix/*|/tmp/*.sock|/tmp/.s.PGSQL.*) continue ;;
    esac
    s=$(stat -c %s -- "$f" 2>/dev/null || echo 0)
    if [ "$APPLY" -eq 1 ]; then
      if rm -f -- "$f" 2>/dev/null; then total=$((total+s)); n=$((n+1)); BYTES_FREED=$((BYTES_FREED+s)); ITEMS_REMOVED=$((ITEMS_REMOVED+1)); fi
    else total=$((total+s)); n=$((n+1)); fi
  done < <(find /tmp /var/tmp -xdev -type f -mtime +"$TMP_KEEP_DAYS" -print0 2>/dev/null)
  if [ "$APPLY" -eq 1 ]; then say "removed $n temp file(s), $(h "$total")"; else say "would remove $n temp file(s), $(h "$total")"; fi

  if [ "$AGGRESSIVE" -eq 1 ]; then
    section "AGGRESSIVE (opt-in): stopped containers + apt autoremove"
    say "These are the only extra steps, and both are still reversible/re-installable:"
    say "  - docker container prune  (stopped containers; composes restart theirs)"
    say "  - apt-get autoremove --purge  (packages nothing depends on any more)"
    if [ "$APPLY" -eq 1 ]; then
      say "--- stopped containers"; docker container prune -f 2>&1 | sed 's/^/  /'
      say "--- apt autoremove"; apt-get autoremove -y --purge 2>&1 | tail -6 | sed 's/^/  /'
      ITEMS_REMOVED=$((ITEMS_REMOVED + 1))
    else
      say "would run: docker container prune -f"
      say "apt-get autoremove -y --purge --simulate:"
      apt-get autoremove -y --purge --simulate 2>/dev/null | tail -8 | sed 's/^/  /'
    fi
  else
    sub "Left alone on purpose (re-run with --aggressive to consider)"
    say "  stopped docker containers, apt autoremove, playwright browsers,"
    say "  project node_modules/dist/build, git history, backups, .env files"
  fi

  sub "NEVER touched by this script"
  say "  docker volumes, databases, /var/lib/docker, .env, .git, project sources,"
  say "  $PROTECTED_ROOT, backups and archives"

  after=$(free_bytes)
  section "CLEAN RESULT"
  say "free before : $(h "$before")"
  say "free after  : $(h "$after")"
  say "delta       : $(h $((after - before)))"
  say "deleted     : $ITEMS_REMOVED item(s) / $(h "$BYTES_FREED") measured"
  say "log         : $OUT"
}

# ===========================================================================
# VERIFY — health after cleanup
# ===========================================================================
do_verify() {
  section "VERIFY $(date -u '+%F %T UTC')"
  sub "disk"; df -h / | sed 's/^/  /'
  sub "failed systemd units"; systemctl --failed --no-pager --no-legend 2>/dev/null | sed 's/^/  /' || say "  none"
  sub "core units"
  for u in ssh sshd nginx docker containerd cron systemd-journald; do
    s=$(systemctl is-active "$u" 2>/dev/null || true)
    [ -n "$s" ] && printf '  %-20s %s\n' "$u" "$s"
  done
  sub "listening ports"; ss -ltnH 2>/dev/null | awk '{print "  " $4}' | sort -u | head -20
  sub "aigameria adk backend"
  curl -fsS --max-time 8 http://127.0.0.1:8095/health 2>/dev/null | sed 's/^/  /' || say "  127.0.0.1:8095/health UNREACHABLE"
  sub "public health"
  for url in https://aigameria.com/aigameria-ai/health https://aipetros.xyz/aigameria-ai/health; do
    code=$(curl -s -o /tmp/.ag_h.$$ -w '%{http_code}' --max-time 10 "$url" 2>/dev/null || echo 000)
    printf '  %-48s HTTP %s  %s\n' "$url" "$code" "$(head -c 160 /tmp/.ag_h.$$ 2>/dev/null | tr -d '\n')"
  done
  rm -f /tmp/.ag_h.$$
  sub "docker"
  if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
    docker ps --format '  {{.Names}} | {{.Image}} | {{.Status}}' 2>/dev/null
    say "  volumes: $(docker volume ls -q 2>/dev/null | wc -l | tr -d ' ')"
    say "  --- compose project aigameria-adk:"
    (cd "$PROTECTED_ROOT" 2>/dev/null && docker compose ps 2>/dev/null | sed 's/^/  /') || say "  $PROTECTED_ROOT not found"
  fi
  sub "pm2"
  if command -v pm2 >/dev/null 2>&1; then pm2 list --no-color 2>/dev/null | sed 's/^/  /'; else say "  pm2 not installed"; fi
  sub "nginx config test"
  if command -v nginx >/dev/null 2>&1; then nginx -t 2>&1 | sed 's/^/  /'; fi
  sub "protected assets intact"
  for p in /opt/aigameria-adk-backend /opt/aigameria-adk-backend/.env /etc/nginx; do
    [ -e "$p" ] && say "  ok: $p" || say "  MISSING: $p"
  done
  say "  .env files: $(find /opt /srv /var/www /root /home -xdev -maxdepth 6 -name '.env' 2>/dev/null | wc -l | tr -d ' ')"
  say "  git repos  : $(find /opt /srv /var/www /root /home -xdev -maxdepth 6 -type d -name .git -prune 2>/dev/null | wc -l | tr -d ' ')"
  section "VERIFY DONE — log: $OUT"
}

case "$MODE" in
  audit)  do_audit ;;
  clean)  do_clean ;;
  verify) do_verify ;;
  all)    do_audit; do_clean ;;
  *) echo "usage: $0 {audit|clean|verify|all} [--apply] [--aggressive]" >&2; exit 2 ;;
esac
say ""
say "log: $OUT"
