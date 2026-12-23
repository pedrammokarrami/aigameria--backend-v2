# NVIDIA Source #2 — production deployment

Branch `feat/nvidia-source-2` (based on the backup branch). `main` is untouched;
nothing is deployed until the owner approves the merge and the VPS run.

## 1. Secrets (never in Git)

| Secret | Where | Value | Effect when empty |
|---|---|---|---|
| `NVIDIA_API_KEY` | GitHub → Settings → Secrets and variables → Actions | the `nvapi-…` key | the live CI job skips its tests and says so |
| `AIGAMERIA_NVIDIA_API_KEY` | VPS `/opt/aigameria-adk-backend/.env` (or the app's API key card) | the same key | NVIDIA source #2 is `not_configured` (the rest keeps serving) |
| `AIGAMERIA_ADMIN_TOKEN` | VPS `.env` | a long random string | the admin endpoints stay open as before |

- Keys never appear in code, `.env.example` (empty values only), logs, the
  ledger, health output, the page, the email draft or API responses.
- Provider error text is scrubbed by `redact_secrets()` (`nvapi-…`, `sk-…`,
  `api key: ****xxxx` → `[redacted]`), and the Redis URL in the connect log
  is passed through `redact_url()`.
- `X-Provider-Key` is an optional per-request key for `run`/`check`/`verify`;
  it is not stored or logged. With `AIGAMERIA_ADMIN_TOKEN` set, those
  endpoints require `X-Admin-Token` (the page asks once and keeps it in
  `sessionStorage`, never `localStorage`).
- Create/rotate keys: https://build.nvidia.com → API keys. Add the GitHub
  secret: repo → Settings → Secrets and variables → Actions → New repository
  secret, name `NVIDIA_API_KEY`, paste the key, Add secret.

## 2. Redis (persistent ledger and health)

- Compose starts its own `aigameria-adk-redis` (7-alpine) with
  `--appendonly yes --save 60 1` and the `aigameria-adk-redis-data` volume.
- `volatile-lru`: only keys with a TTL (answer cache) are evicted under
  memory pressure. `free_tokens:ledger` and `free_tokens:health` are written
  with `ttl=0` (no expiry), so the exact counters and circuits survive.
- Keys live under `AIGAMERIA_REDIS_PREFIX` (default `aigameria_adk:`), in
  DB 3, so they never collide with other services.
- The v1 flat DeepSeek ledger is migrated on read (`cache_hit_tokens` →
  `cached_tokens`); the v2 ledger is never double-counted.
- Without Redis (for example a container without Compose) the counters live in
  memory and reset on restart; `/health` shows `"redis":"unavailable"`.
- CI `redis` job runs `tests/test_redis_live.py` against a real
  `redis:7-alpine` service: a new reservoir reads the same ledger, health
  and circuits from Redis, the keys have no expiry, and the v1 ledger migrates.

## 3. Nginx production timeouts

- `location /aigameria-ai/api/v1/free-tokens/` → `proxy_read_timeout 200s`,
  `proxy_send_timeout 200s`, `proxy_buffering off`.
- `verify` is bounded by `AIGAMERIA_NVIDIA_VERIFY_BUDGET` (150s) plus the
  20s discovery, so it answers under the 200s read timeout.
- `run` uses `nvidia_timeout` (60s) per attempt, up to 3 attempts = 180s;
  a per-request `timeout` overrides it (keep the total under 200s).
- `check` and `revalidate` finish in seconds (discovery + bounded probes).
- `location = /aigameria-ai/health` and `/aigameria-ai/health/nvidia` are
  exact matches with a 10s read timeout.
- Apply after any change:
  `sudo cp deploy/nginx/aigameria-ai.conf /etc/nginx/snippets/aigameria-ai.conf`
  `sudo nginx -t && sudo systemctl reload nginx`.

## 4. Production health checks

- `GET /health` (public `/aigameria-ai/health`): liveness + `free_tokens`
  health summary; `"redis":"ok"` when the ledger is persistent.
- `GET /health/nvidia` (public `/aigameria-ai/health/nvidia`): readiness of
  source #2 — `status` `ok` / `degraded` / `unavailable` / `not_configured`,
  model counts, `eligible_models`, `circuits_open`, discovery,
  revalidation, the labelled baseline and the exact live usage. No network
  call, no key material. `ok` is true for `ok`, `degraded` and
  `not_configured` (keyless), false only when configured and no active
  model is eligible.
- Monitor:
  `curl -fsS http://127.0.0.1:8095/health/nvidia | jq '.status, .eligible_models, .circuits_open'`
- Background revalidation probes due models every
  `AIGAMERIA_NVIDIA_REVALIDATE_INTERVAL` (6h), at most
  `AIGAMERIA_NVIDIA_REVALIDATE_BATCH` (3) per tick; manual tick:
  `POST /api/v1/free-tokens/revalidate` (add `X-Admin-Token` when set).
- Live acceptance (7 real calls): `POST /api/v1/free-tokens/verify`.

## 5. Deploy and rollback on the VPS

1. Merge the approved branch into `main` (owner only) and push.
2. On the VPS: `cd /opt/aigameria-adk-backend && sudo git pull` (or clone
   the approved commit), then:
   ```bash
   sudo bash scripts/deploy_vps.sh
   ```
   The script backs up the current target (including its `.env`) to
   `/opt/aigameria-backend-backups/<UTC stamp>` (root-only), syncs the code
   (keeping `.env`), rebuilds the isolated Compose stack, waits for `/health`,
   prints `/health/nvidia` and `/api/v1/free-tokens`, installs the Nginx
   snippet, then runs the smoke and live curl scripts.
3. Verify manually:
   ```bash
   curl -fsS http://127.0.0.1:8095/health/nvidia | jq .status
   curl -fsS http://127.0.0.1:8095/api/v1/free-tokens | jq .totals
   curl -fsS https://<domain>/aigameria-ai/health/nvidia | jq .status
   ```
4. Rollback to the backup kept by the deploy (code and `.env`):
   ```bash
   sudo bash scripts/rollback_vps.sh                       # newest backup
   sudo bash scripts/rollback_vps.sh /opt/aigameria-backend-backups/<stamp>
   ```
   It restores the target with `rsync --delete`, rebuilds the same isolated
   Compose project, waits for `/health` and reinstalls the Nginx snippet
   from the restored tree. Backups are never deleted by the scripts.

## 6. Isolation and failover

- Only `aigameria-adk-backend`, `aigameria-adk-redis` and
  `aigameria-adk-libretranslate` (own Compose project, own network, own
  volume, loopback `127.0.0.1:8095`) are touched; other services
  (`gaming-ai-router`) keep their own containers, ports and Redis.
- NVIDIA and DeepSeek (and the keyless bridge pool) are separate providers
  behind one router: a DeepSeek failure never blocks NVIDIA and the reverse.
  A provider-level class (auth/balance/forbidden) blocks only that provider
  until its cooldown; a model class opens only that model's circuit and
  routing skips it (reported in `skipped`) until `next_revalidation_at`.
- Failover: an explicit or routed model that fails (400 degraded, timeout,
  404, rate limit, 5xx) fails over to the next healthy candidate, up to
  `AIGAMERIA_NVIDIA_MAX_ATTEMPTS`; a diagnostic model is only tried when
  named or in the diagnostic revalidation, never auto-routed.
- The LEDGER is per provider: the aggregate is the sum of both provider
  ledgers plus the imported NVIDIA baseline once; cached/reasoning are
  subsets and never added twice.

## 7. Final checklist (run on the VPS after approval)

- [ ] GitHub secret `NVIDIA_API_KEY` added (or the live job is knowingly skipped).
- [ ] `.env` has `AIGAMERIA_NVIDIA_API_KEY` (and `AIGAMERIA_ADMIN_TOKEN` for a guarded admin API).
- [ ] `docker compose ps` shows the three isolated containers healthy.
- [ ] `redis` is `ok` and the ledger TTL is `-1`:
      `docker compose exec aigameria-adk-redis redis-cli -n 3 TTL aigameria_adk:free_tokens:ledger`
- [ ] `curl http://127.0.0.1:8095/health` → `status ok`, `redis ok`.
- [ ] `curl http://127.0.0.1:8095/health/nvidia` → `status ok` (or `not_configured` when no key).
- [ ] `curl http://127.0.0.1:8095/api/v1/free-tokens` → baseline 291, live totals exact.
- [ ] `sudo bash scripts/deploy_vps.sh` completed with a backup path printed.
- [ ] Nginx snippet copied, `nginx -t` clean, reloaded; `https://<domain>/aigameria-ai/health/nvidia` answers.
- [ ] The backup path printed by the deploy is noted for an emergency rollback.
- [ ] No key in `git log -p`, the ledger, `/health`, `/free-tokens` or the email draft.
