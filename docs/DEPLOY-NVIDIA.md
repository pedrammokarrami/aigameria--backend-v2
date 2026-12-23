# NVIDIA Source #2 — production deployment

Branch `feat/nvidia-source-2` (based on the backup branch). `main` is untouched;
nothing is deployed until the owner approves the merge and the VPS run.

## 1. Secrets (never in Git)

| Secret | Where | Value | Effect when empty |
|---|---|---|---|
| `NVIDIA_API_KEY` | GitHub → Settings → Secrets and variables → Actions | the `nvapi-…` key | the live CI job skips its tests and says so |
| `AIGAMERIA_NVIDIA_API_KEY` | VPS `/opt/aigameria-adk-backend/.env` (or the app's API key card) | the same key | NVIDIA source #2 is `not_configured` (the rest keeps serving) |
| `AIGAMERIA_ADMIN_TOKEN` | VPS `.env` | a long random string | the admin API **fails closed**: every Free Tokens admin endpoint answers 401 “admin token is not configured” |
| `AIGAMERIA_ENVIRONMENT` | VPS `.env` | `production` (default) | — (development is the only environment that can opt in) |
| `AIGAMERIA_ADMIN_ALLOW_OPEN` | VPS `.env` | `false` (default) | with `AIGAMERIA_ENVIRONMENT=development` **and** this `true`, the admin API stays open without a token |

- The GitHub secret `NVIDIA_API_KEY` maps to the live test env `NVIDIA_API_KEY`
  (read by `tests/test_nvidia_live.py`); the server reads
  `AIGAMERIA_NVIDIA_API_KEY` from `.env`, and the provider also accepts a
  plain `NVIDIA_API_KEY` env on the server as the fallback. The two names are
  checked in `app/token_providers.py` (`NvidiaProvider.key`) and in
  `AIGAMERIA_NVIDIA_API_KEY` of the `Settings` class.
- Keys never appear in code, `.env.example` (empty values only), logs, the
  ledger, health output, the page, the email draft or API responses.
- Provider error text is scrubbed by `redact_secrets()` (`nvapi-…`, `sk-…`,
  `api key: ****xxxx` → `[redacted]`), and the Redis URL in the connect log
  is passed through `redact_url()`.

### Fail-closed admin gate (production)

- Every Free Tokens admin endpoint requires `X-Admin-Token` to match
  `AIGAMERIA_ADMIN_TOKEN`: `GET /api/v1/free-tokens`, `/models`, `/email`,
  `POST run`, `check`, `revalidate`, `verify`, `GET /health/nvidia` (it
  carries the exact usage totals), `GET /api/v1/diagnostics` and the whole
  Token Vault admin API (`/api/v1/token-vault/admin/*`).
- All of them go through one FastAPI dependency (`require_admin` in
  `app/main.py`); none has its own check and none is left out.
- With `AIGAMERIA_ADMIN_TOKEN` empty the gate **fails closed** in production:
  401 `admin token is not configured`. Wrong token: 403 `admin token rejected`;
  missing token: 401 `admin token required`.
- Development is the only exception, and only with the explicit opt-in:
  `AIGAMERIA_ENVIRONMENT=development` **and** `AIGAMERIA_ADMIN_ALLOW_OPEN=true`
  (both together, with no token configured). Either alone stays closed.
- No other bypass: query params, `Authorization`, `X-Provider-Key`, a trailing
  slash redirect or another HTTP method do not authenticate.
- Public and unchanged: `/health`, `/free-tokens` (the page shell), `/audit`,
  `/api/v1/ask`, `/translate`, `/say`, `/voice`, `/speak`, `/v1/models`,
  `/v1/chat/completions`, `/api/v1/audit/code`. `/api/v1/diagnostics` is now
  admin-gated; `/health` no longer carries the diagnostics list (it keeps
  liveness, redis and the free-tokens summary). The Token Vault public API
  (`/api/v1/token-vault/execute`, `/models`, `/status`, `/usage`) is
  authenticated by the project credential, never by the admin token.
- `X-Provider-Key` is still the optional per-request provider key for
  `run`/`check`/`verify` only; it is not admin auth and is not stored or
  logged. The page asks once for the admin token and keeps it in
  `sessionStorage` (never `localStorage`).
- Regression suite: `tests/test_security_admin.py` (CI `security` job) — real
  HTTP through the FastAPI app: valid token, wrong token, missing token,
  no token configured in production, dev opt-in on/off, no token in any
  response/header/log, no alternative path (trailing slash, query, headers,
  other method), and `/health` staying public.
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
  health summary; `"redis":"ok"` when the ledger is persistent. No token.
- `GET /health/nvidia` (public path `/aigameria-ai/health/nvidia`, **admin**:
  `X-Admin-Token` required): readiness of source #2 — `status` `ok` /
  `degraded` / `unavailable` / `not_configured`, model counts,
  `eligible_models`, `circuits_open`, discovery, revalidation, the labelled
  baseline and the exact live usage. No network call, no key material. `ok` is
  true for `ok`, `degraded` and `not_configured` (keyless), false only when
  configured and no active model is eligible.
- Monitor (the admin token goes to curl on stdin, never in the arguments):
  ```bash
  printf 'header = "X-Admin-Token: %s"\n' "$AIGAMERIA_ADMIN_TOKEN" \
    | curl -fsS -K - http://127.0.0.1:8095/health/nvidia \
    | jq '.status, .eligible_models, .circuits_open'
  ```
  Without the token the endpoint answers 401 (fail-closed) — that is the gate,
  not a health failure; use `/health` for an unauthenticated probe.
- Background revalidation probes due models every
  `AIGAMERIA_NVIDIA_REVALIDATE_INTERVAL` (6h), at most
  `AIGAMERIA_NVIDIA_REVALIDATE_BATCH` (3) per tick; manual tick:
  `POST /api/v1/free-tokens/revalidate` (with `X-Admin-Token`).
- Live acceptance (7 real calls): `POST /api/v1/free-tokens/verify`
  (with `X-Admin-Token`, and `X-Provider-Key` only if no key is configured).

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
   checks `/health/nvidia` and `/api/v1/free-tokens` with the admin token read
   from `.env` (given to curl on stdin, never printed), installs the Nginx
   snippet, then runs the smoke and live curl scripts. With an empty
   `AIGAMERIA_ADMIN_TOKEN` those two checks report 401 (fail-closed) and the
   deploy still succeeds.
3. Verify manually (with the admin token on stdin):
   ```bash
   T="$AIGAMERIA_ADMIN_TOKEN"
   printf 'header = "X-Admin-Token: %s"\n' "$T" | curl -fsS -K - http://127.0.0.1:8095/health/nvidia | jq .status
   printf 'header = "X-Admin-Token: %s"\n' "$T" | curl -fsS -K - http://127.0.0.1:8095/api/v1/free-tokens | jq .totals
   curl -fsS http://127.0.0.1:8095/health | jq .status
   ```
   A request without `X-Admin-Token` must answer 401 when a token is set.
4. Rollback to the backup kept by the deploy (code and `.env`):
   ```bash
   sudo bash scripts/rollback_vps.sh                       # newest backup
   sudo bash scripts/rollback_vps.sh /opt/aigameria-backend-backups/<stamp>
   ```
   It restores the target with `rsync --delete`, rebuilds the same isolated
   Compose project, waits for `/health` and reinstalls the Nginx snippet
   from the restored tree. Backups are never deleted by the scripts, and the
   rollback refuses unsafe targets: a folder without `docker-compose.yml`,
   the target itself, a backup inside the target, the filesystem root, or a
   folder without the `.aigameria-backup` marker (`deploy_vps.sh` writes it;
   `AIGAMERIA_ROLLBACK_FORCE=1` overrides the marker check). The marker
   never lands in the target and holds no secret. CI validates both scripts
   (stubbed docker/curl/python3, fake tokens) with
   `sudo bash scripts/verify_deploy_rollback.sh` in the `ops` job.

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
- [ ] `.env` has `AIGAMERIA_NVIDIA_API_KEY`, `AIGAMERIA_ADMIN_TOKEN` (long random) and `AIGAMERIA_ENVIRONMENT=production`.
- [ ] `docker compose ps` shows the three isolated containers healthy.
- [ ] `redis` is `ok` and the ledger TTL is `-1`:
      `docker compose exec aigameria-adk-redis redis-cli -n 3 TTL aigameria_adk:free_tokens:ledger`
- [ ] `curl http://127.0.0.1:8095/health` → `status ok`, `redis ok` (no token).
- [ ] `curl http://127.0.0.1:8095/api/v1/free-tokens` without `X-Admin-Token` → 401 `admin token is not configured/required`; with it → 200, baseline 291, live totals exact.
- [ ] `curl http://127.0.0.1:8095/health/nvidia` with `X-Admin-Token` → `status ok` (or `not_configured` when no key); without → 401.
- [ ] A wrong `X-Admin-Token` → 403 `admin token rejected`; `X-Provider-Key`/`Authorization`/query do not authenticate.
- [ ] `sudo bash scripts/deploy_vps.sh` completed with a backup path printed.
- [ ] Nginx snippet copied, `nginx -t` clean, reloaded; `https://<domain>/aigameria-ai/health/nvidia` answers (with the admin token).
- [ ] The backup path printed by the deploy is noted for an emergency rollback.
- [ ] No key or admin token in `git log -p`, the ledger, `/health`, `/free-tokens`, the log or the email draft.
