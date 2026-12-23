# AIGAMERIA Universal Free Token Vault — deployment and recovery

## Configuration (all optional; defaults are safe)

Add to the VPS `.env` (see `.env.example`):

```
AIGAMERIA_ENVIRONMENT=production
AIGAMERIA_ADMIN_TOKEN=<a long random string>          # admin gate (fail-closed when empty)
AIGAMERIA_VAULT_MASTER_KEY=<a long random string>     # encrypts stored provider keys
AIGAMERIA_VAULT_REQUIRE_TLS=true                      # https only for the Vault routes
AIGAMERIA_DEEPSEEK_API_KEY=                           # provider key (env) or upload via admin API
AIGAMERIA_NVIDIA_API_KEY=                             # provider key (env) or upload via admin API
```

Tuning (defaults shown): `AIGAMERIA_VAULT_DEFAULT_CREDENTIAL_TTL_S=2592000`,
`AIGAMERIA_VAULT_REQUESTS_PER_MINUTE=20`,
`AIGAMERIA_VAULT_REQUESTS_PER_DAY=500`,
`AIGAMERIA_VAULT_TOKENS_PER_DAY=200000`,
`AIGAMERIA_VAULT_MAX_INPUT_CHARS=8000`,
`AIGAMERIA_VAULT_MAX_REQUEST_BYTES=65536`,
`AIGAMERIA_VAULT_MAX_OUTPUT_TOKENS=4096`,
`AIGAMERIA_VAULT_IDEMPOTENCY_TTL_S=86400`,
`AIGAMERIA_VAULT_STORE_MAX_PROJECTS=200`.

The admin token and master key never appear in the repository, logs, reports
or URLs. On a FreeMilk preview they are entered as API key cards
(`AIGAMERIA_ADMIN_TOKEN`, `AIGAMERIA_NVIDIA_API_KEY`,
`AIGAMERIA_DEEPSEEK_API_KEY`, `AIGAMERIA_VAULT_MASTER_KEY`) and reach the
server at the next publish.

## Network layout

- `aigameria-adk-backend` binds `127.0.0.1:8095`; Nginx terminates TLS and
  proxies `/aigameria-ai/api/` with `X-Forwarded-Proto: $scheme`, so the Vault's
  TLS check passes on https and fails on plain http.
- `aigameria-adk-redis` and `aigameria-adk-libretranslate` are internal to the
  Compose network (Redis publishes only a loopback port for operators).
- On a single-container platform (FreeMilk preview / Cloud Run) there is no
  Compose sidecar: `scripts/start.sh` starts the image's own `redis-server`
  on `127.0.0.1:6379` (append-only, `--maxmemory 64mb --maxmemory-policy
  volatile-lru`, data in `/app/redis-data`) whenever `AIGAMERIA_REDIS_URL` is
  unset or loopback, then execs uvicorn. That gives a real Redis for the
  Vault store, ledger and health, and its data survives a process restart
  inside the container; a container *replacement* (new publish) starts with
  an empty `/app/redis-data`. For storage that outlives the container, enter
  a managed TLS Redis URL (`rediss://…`, e.g. a free Upstash database) in the
  `AIGAMERIA_REDIS_URL` API key card or `.env`; the VPS Compose URL
  (`redis://aigameria-adk-redis:6379/3`) is unchanged and skips the bundled
  server.
- The Vault store lives in Redis under `aigameria_adk:token_vault:store` with
  no expiry (`ttl=0`), so `volatile-lru` never evicts credentials or usage.
- `scripts/vault_redis_acceptance.py` (CI job `vault-redis`, `redis:7-alpine`
  service) starts the real uvicorn process, drives it over real HTTP, then
  stops and restarts it to prove credentials, provider secret ciphertext,
  usage, daily quota, rate-limit keys and audit survive in Redis.

## Deploy

Existing script, unchanged in flow: `sudo bash scripts/deploy_vps.sh`. It
takes a root-only backup (with the `.aigameria-backup` marker), syncs the code
and keeps `.env`, rebuilds the Compose stack, waits for `/health`, installs
the Nginx snippet and runs the smoke checks (the admin token is read from
`.env` and given to curl on stdin — never printed).

Post-deploy verification:

```bash
# 1. liveness (no token)
curl -fsS http://127.0.0.1:8095/health | jq .status
# 2. admin status through the Vault (token on stdin, never in argv)
printf 'header = "X-Admin-Token: %s"\n' "$AIGAMERIA_ADMIN_TOKEN" \
  | curl -fsS -K - http://127.0.0.1:8095/api/v1/token-vault/admin/status | jq .secret_storage
# 3. issue a project credential (the credential is returned once)
curl -fsS -X POST http://127.0.0.1:8095/api/v1/token-vault/admin/projects \
  -H "X-Admin-Token: $AIGAMERIA_ADMIN_TOKEN" -H 'content-type: application/json' \
  -d '{"project_id":"code-studio","name":"Code Studio"}'
```

## Bootstrap the operator workflow (no secret ever pasted in a chat)

1. Put `AIGAMERIA_ADMIN_TOKEN` and `AIGAMERIA_VAULT_MASTER_KEY` (long random
   strings you generate) in `.env` (or the FreeMilk API key cards) and
   publish/deploy.
2. Put each provider key either in `.env` (`AIGAMERIA_NVIDIA_API_KEY`,
   `AIGAMERIA_DEEPSEEK_API_KEY`) or upload it via
   `PUT /api/v1/token-vault/admin/providers/{deepseek|nvidia}/key` with the
   admin token. The admin response never contains the key.
3. Verify each provider independently:
   `POST /api/v1/token-vault/admin/providers/deepseek/check` and
   `…/nvidia/check` (auth + model list + balance only; nothing is faked).
4. Issue one credential per consuming project with
   `POST /api/v1/token-vault/admin/projects` and give that project only
   `TOKEN_VAULT_BASE_URL`, `TOKEN_VAULT_PROJECT_KEY` and its `project_id`.
5. Run the live NVIDIA acceptance (`POST /api/v1/free-tokens/verify` or
   `tests/test_nvidia_live.py` with `NVIDIA_API_KEY`) once a key is in place.

## Recovery procedures

| Situation | What to do |
|---|---|
| Redis down / `store_persistence: memory-fallback` | Bring Redis up, restart the backend; in memory mode credentials issued since the outage are gone — re-issue them (`POST /admin/projects/…/rotate` or create again after revoke). |
| A project credential leaked | `POST /api/v1/token-vault/admin/projects/{project_id}/rotate` (new credential shown once; old one dies at once) or `…/revoke`. |
| A provider key leaked | Generate a new key at the provider, `PUT …/admin/providers/{provider}/key`, then revoke the old key at the provider. `DELETE …/key` removes the stored copy. |
| Master key suspected compromised | Generate a new `AIGAMERIA_VAULT_MASTER_KEY`, restart, then re-upload each provider key (`PUT …/key`). Old ciphertext becomes unreadable (`secret_error: decrypt_failed`) and is replaced. |
| A model is failing | The circuit opens automatically (exponential cooldown, bounded revalidation probes); the Vault routes only to eligible models and reports `degraded`. Inspect `GET /api/v1/token-vault/admin/status` (admin only) and `/health/nvidia` (admin only). No manual routing change is needed. |
| Bad release | `sudo bash scripts/rollback_vps.sh` (safety guards and the `.aigameria-backup` marker are validated in CI by `scripts/verify_deploy_rollback.sh`). |
| Vault should not accept traffic | Remove the `AIGAMERIA_ADMIN_TOKEN`/credentials and revoke projects; the admin API fails closed and revoked credentials answer `credential_revoked`. |

## Monitoring and alerting

- `GET /health` (public liveness): `status`, `redis`, `free_tokens` counts.
  Alert when `status != ok` or `redis != ok`.
- `POST /api/v1/token-vault/admin/providers/{provider}/check` (admin, on a
  schedule): alert when `ok` is false for a configured provider.
- `GET /api/v1/token-vault/admin/status`: `providers[].secret_error`,
  `health`, `audit` — alert on `decrypt_failed`, `master_key_missing`, or a
  provider reported `unavailable`.
- Per-project `usage.errors` growth and `429` responses in Nginx access logs.
- The live NVIDIA test job (`nvidia-live` in
  `.github/workflows/nvidia-source2.yml`) runs the real acceptance when the
  repository secret `NVIDIA_API_KEY` is set and says plainly when it is not.
