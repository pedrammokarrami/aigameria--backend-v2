# AIGAMERIA Universal Free Token Vault — real HTTP acceptance report

**Final status: PARTIAL** (not PASS, not production-ready). Every security,
isolation, quota and CI gate passes, and the persistence gate is now verified
against a real Redis with a real service restart (section 4); the two live
gates — a real NVIDIA verification with a provider key and a live
credential-authenticated Vault call from a project — are blocked by
credentials the owner has not entered yet. Nothing was faked or marked
healthy without evidence.

- Tested code commit: `a304f3009ee27f6a23ac01fe558665c4cdde048d` on
  `feat/universal-token-vault` (branch created from
  `56aeddebd618ba5e63777b8cbe3bb77e3c95d688`; backup branch
  `backup/pre-token-vault-2026-12-23` at `56aedde`). `main` untouched
  (`0856250`). No merge, no deploy.
- Backend CI run: https://github.com/pedrammokarrami/aigameria--backend-v2/actions/runs/51420041542
  — **6 jobs passed**: `offline` (`158885991519`), `security` (`158885991262`,
  7 tests), `ops` (`158885991295`, 12 deploy/rollback assertions), `vault`
  (`158885990542`, **20 passed**), `redis` (`158885991716`, 3 passed on
  `redis:7-alpine`), `nvidia-live` (`158886406708`, passed as **skipped**:
  `NVIDIA_API_KEY` repository secret not set — nothing faked).
- Consumer (Code Studio) commit `1f8c91257b74337112a1e0ec03fca6a543ea7bf9` on
  `feat/token-vault-integration`; CI run
  https://github.com/pedrammokarrami/code-studio/actions/runs/51421215538 job
  `158890033192` — **passed, 5/5 tests** (`node --test
  tests/token-vault.test.js`, real local HTTP stub; modules pass
  `node --check`).

## 1. Live preview: real HTTP probes

Preview published from the repository files at the tested commit:
https://aigameria-backend-v2-34kc--preview.freemilk.app

| Probe | HTTP | Body (real) |
|---|---|---|
| `GET /health` | 200 | `{"status":"ok","service":"aigameria-adk-backend","version":"1.0.0",…,"redis":"unavailable","free_tokens":{"sources":[{"provider":"deepseek","configured":false,"state":"not_configured","models":{"unverified":1,…}},{"provider":"nvidia","configured":false,"state":"not_configured","models":{"unverified":7,…}}]}}` — no `diagnostics` key |
| `GET /api/v1/token-vault/models` (no credential) | 401 | `{"request_id":"req_35fc…","status":"error","result":null,"usage_metadata":{"prompt_tokens":0,…},"error_code":"credential_required"}` |
| `GET /api/v1/token-vault/status` (no credential) | 401 | same envelope, `error_code: credential_required` |
| `POST /api/v1/token-vault/execute` `{}` (no credential) | 401 | same envelope, `error_code: credential_required` |
| `GET /api/v1/token-vault/admin/status` (no admin token) | 401 | `{"detail":"admin token is not configured"}` (fail-closed) |
| `GET /api/v1/diagnostics` (no admin token) | 401 | `{"detail":"admin token is not configured"}` (no longer public) |
| `GET /health/nvidia` (no admin token) | 401 | `{"detail":"admin token is not configured"}` |
| `POST /api/v1/free-tokens/verify` (no admin token) | 401 | `{"detail":"admin token is not configured"}` |
| `GET /api/v1/free-tokens` (no admin token) | 401 | `{"detail":"admin token is not configured"}` |
| `GET /free-tokens`, `/audit`, `/` | 200 | page shells / service index unchanged |

The public Vault routes also prove the TLS check passes through the preview
proxy (`X-Forwarded-Proto: https`) without a bypass, and that no provider,
model or key appears in any public response.

## 2. Acceptance gates

| Gate | Result | Evidence |
|---|---|---|
| All existing CI jobs pass | **PASS** | CI run 51420041542: offline, security, ops, vault, redis, nvidia-live (skipped) all green |
| Existing security tests remain green | **PASS** | `security` job `158885991262` (7 tests, 13s) |
| Live NVIDIA verification passes when credentials are available | **BLOCKED** | No NVIDIA key entered (`AIGAMERIA_NVIDIA_API_KEY` card "not entered yet") and GitHub secret `NVIDIA_API_KEY` not set → `nvidia-live` skipped with its exact message; preview `/health` shows nvidia `configured:false`, 7 models `unverified` |
| Every registered model has a truthful verification status | **PASS** | Registry: 7 active (verified 2026-12-22), 26 diagnostic with recorded failure classes; public status reports `available` only from a live healthy entry (`test_execute_success_is_sanitized…`), `unverified` for a configured key without evidence (`test_status_never_claims_availability_without_evidence`), `not_configured` without a key |
| Public API cannot access admin operations | **PASS** | Tests `test_public_and_admin_apis_are_separate`, `test_vault_admin_fails_closed_without_an_admin_token`; live preview 401s above |
| No credentials appear in public responses | **PASS** | `test_no_secret_reaches_the_logs_audit_or_public_responses` (credential, provider key, admin token, master key absent from responses, store and app log) |
| Cross-project isolation passes | **PASS** | `test_cross_project_isolation`, `test_project_mismatch_and_scope_least_privilege`, `test_rate_limit_is_enforced_per_project` |
| Rate limiting works | **PASS** | `test_rate_limit_is_enforced_per_project` (per-minute 429 with `Retry-After: 60`, independent per project) |
| Secret rotation and revocation work | **PASS** | `test_provider_key_is_encrypted_at_rest_and_rotatable` (provider key rotate/delete, ciphertext only), `test_revoked_expired_rotated_and_malformed_credentials` (project rotate/revoke/expiry) |
| Provider failure does not expose internal details | **PASS** | `test_provider_failure_is_sanitized` (502 `upstream_error`, no upstream text/host/model/provider; `/health` carries no diagnostics) |
| One real consuming project uses the API | **PARTIAL** | Code Studio (`server/token-vault.js` + `server/agents/llm.js`) is wired to the public contract and its 5 CI tests pass over real HTTP; the live call against the deployed preview is blocked because issuing a project credential needs the admin token |
| Mobile and desktop admin interfaces remain functional | **PARTIAL** | Pages unchanged and answer 200 on the live preview (`/free-tokens`, `/audit`); the Free Tokens admin screens need the admin token that is not configured, and no browser click-through was run this mission |

### Vault test coverage (CI `vault` job, 20 passed)

`tests/test_token_vault.py` (17 tests, real HTTP through the FastAPI app, no
network): public/admin separation, fail-closed admin, credential hashed at
rest and shown once, project mismatch and scopes, revoked/expired/rotated/
malformed credentials, TLS required, per-minute rate limit, daily request and
token quotas, sanitized success, sanitized provider failure, idempotency
replay/conflict, encrypted provider key rotation/revocation, independent
provider check, truthful status without evidence, input validation, cross-
project isolation, no secret in logs/store/responses.
`tests/test_token_vault_sdk.py` (3 tests, real local HTTP stub): request
contract, error envelope, environment configuration names.

## 3. Exact missing configuration (owner)

None of these values was visible to the agent; nothing was substituted.

| Setting | Where | State | Needed for |
|---|---|---|---|
| `AIGAMERIA_ADMIN_TOKEN` | FreeMilk API key card (server env) | **not entered yet** | Admin API, issuing the first project credential, `/health/nvidia`, `verify`, `/api/v1/free-tokens`, diagnostics |
| `AIGAMERIA_NVIDIA_API_KEY` | FreeMilk API key card (server env) | **not entered yet** | Vault execution through NVIDIA, live NVIDIA verification on the preview |
| `AIGAMERIA_DEEPSEEK_API_KEY` | FreeMilk API key card (server env) | **not entered yet** | DeepSeek independent verification and Vault routing |
| `AIGAMERIA_VAULT_MASTER_KEY` | FreeMilk API key card (new, server env) | **entered by the owner** in the card (reaches the preview on the next publish; not yet observable through the admin API because the admin token is not configured) | Encrypted provider key storage (`PUT /admin/providers/{p}/key`); env provider keys work without it |
| `NVIDIA_API_KEY` | GitHub repository secret | **not set** | The `nvidia-live` CI job (logs: "Repository secret NVIDIA_API_KEY is not set; live NVIDIA tests were skipped (nothing faked).") |
| Redis | Preview runtime + CI | CI: `PASS` in job `vault-redis` (real redis:7-alpine, restart persistence verified — section 4). Preview: bundled loopback Redis, `"redis":"ok"` over HTTP; survives a process restart inside the container but not a container replacement | Durable storage across preview/container replacements needs an external Redis URL |
| `AIGAMERIA_REDIS_URL` | FreeMilk API key card (new, server env) | **not entered yet** | Durable Redis for the preview (e.g. Upstash `rediss://…`); without it the preview uses its bundled loopback Redis |

### Secure unblock workflow (no secret pasted in chat)

1. In the FreeMilk app enter the four API key card values above (the admin
   token and vault master key are long random strings you choose; the NVIDIA
   and DeepSeek keys come from build.nvidia.com / platform.deepseek.com).
   Optionally also enter `AIGAMERIA_REDIS_URL` (a free Upstash `rediss://…`
   URL) so the preview's Vault store, quotas and credentials outlive a
   container replacement instead of using the bundled loopback Redis.
2. In GitHub → repository → Settings → Secrets and variables → Actions add
   `NVIDIA_API_KEY`.
3. Publish the preview; the Vault's `status` should move from
   `not_configured` to `unverified` (configured, no live evidence yet).
4. With the admin token, issue a project credential for Code Studio
   (`POST /api/v1/token-vault/admin/projects`), set
   `TOKEN_VAULT_BASE_URL` + `TOKEN_VAULT_PROJECT_KEY` on Code Studio, then
   have Code Studio make one `execute` call (the real consumer).
5. Run `POST /api/v1/free-tokens/verify` with `X-Admin-Token` (or the
   `nvidia-live` CI job) and read `/health/nvidia` and
   `GET /api/v1/token-vault/status` for the per-model evidence.

Only after steps 4–5 answer with real evidence can this report move from
PARTIAL to PASS.


## 4. Persistence gate — PASS (real Redis, real HTTP, real restart)

- Commit `046d4ca290b3710626524f770bafe4ec7d036435`; CI run
  https://github.com/pedrammokarrami/aigameria--backend-v2/actions/runs/51424816657
  — **7 jobs passed**, including new job `vault-redis`
  (`158902325057`, 1m 40s) against the `redis:7-alpine` service.
- `scripts/vault_redis_acceptance.py` starts the real uvicorn process, drives
  it over real HTTP sockets (https enforced through `X-Forwarded-Proto`), then
  kills and restarts the process and continues. All 29 `[PASS]` lines passed:
  - real Redis PING; real uvicorn healthy with `redis ok`;
  - plain http → `403 tls_required`; admin without token → `401`, wrong token
    → `403`; three project credentials issued (`201`), none stored raw in
    Redis; no secret in the harness output;
  - daily quota: two counted requests (`503 vault_not_configured` with no
    provider key — honest, no fake provider), the third `429 quota_exceeded`;
  - rate limit: 3/3 admitted, the 4th `429 rate_limited`; `/usage` reports
    exactly 3 requests, 3 errors, 3 history rows;
  - provider key via admin `PUT` → not echoed; stored as Fernet ciphertext
    (`gAAAA…`) in Redis; Vault store TTL `-1` (no expiry); rate keys present;
  - **restart**: service stopped and started again → credential issued before
    the restart still authenticates, usage still 3 requests (not reset), daily
    quota still `429 quota_exceeded` (not reset), provider ciphertext still
    `stored_secret: true` / `key_source: vault`, store persistence `redis`,
    audit trail persisted;
  - credential rotation → old credential `401 credential_invalid` at once,
    new credential keeps the same project usage; revocation → `401
    credential_revoked`; expiry (60 s TTL) → `401 credential_expired`; store
    stayed in Redis without expiry through the run.
- **Preview (real HTTP):** after publishing `046d4ca`, `GET /health` answers
  `200` with `"status":"ok"` and `"redis":"ok"` — the bundled loopback
  `redis-server` started by `scripts/start.sh` is connected and serving. No
  real project credential was issued on the preview yet (its store is still
  container-scoped until `AIGAMERIA_REDIS_URL` points at durable Redis, and
  the admin token is not configured).
- **Still blocked on owner input:** `NVIDIA_API_KEY` GitHub secret remains
  unset (the `nvidia-live` job in this run passed as *skipped* with its exact
  message), and all FreeMilk card values remain "not entered yet" — see the
  exact list below.


## 5. Final live acceptance preparation — gates automated, waiting only on secrets

- Commit `8fdad6dbe59d02545705f220485410f26f82c705` on
  `feat/universal-token-vault`. All 10 CI checks passed on it:
  - base workflow (offline, security, ops, vault, redis, vault-redis,
    nvidia-live as skipped) — green;
  - `Token Vault container redeploy persistence` run
    https://github.com/pedrammokarrami/aigameria--backend-v2/actions/runs/51432326089
    job `158928170627` — **PASS (2m 19s)**: production Docker image built,
    separate `redis:7-alpine` container, app container #1 healthy against the
    external Redis (`store_redis_scope: "external"`, bundled loopback Redis
    not started), credential issued, quota and rate limit enforced, fixture
    provider secret stored as Fernet ciphertext only (no raw credential or
    key in Redis, TTL `-1`), container removed and a brand-new container
    started from the same image: credential still authenticates, usage still
    3 (not reset), daily quota still `429 quota_exceeded`, provider secret
    still vault-sourced, audit persisted, logs of both containers hold no
    secret (26 `[PASS]` lines, artifact `vault-redeploy`);
  - `Token Vault live acceptance` run
    https://github.com/pedrammokarrami/aigameria--backend-v2/actions/runs/51432325981
    — both jobs ran their full setup (real `code-studio` checkout at
    `1f8c91257b74337112a1e0ec03fca6a543ea7bf9`, Python, Node) and printed
    `[SKIPPED]` because the repository secrets were not set yet; artifacts
    `live-acceptance-local` and `live-acceptance-preview` uploaded.
- Preview republished at this commit: `GET /health` → `200`,
  `{"status":"ok", …, "redis":"ok"}`, both providers `configured:false`
  (1 and 7 models `unverified`), no `diagnostics` key.
- Gate status right now:
  | Gate | Status |
  |---|---|
  | Persistence — process restart (real Redis+HTTP) | **PASS** (section 4) |
  | Persistence — container recreation/redeploy (external real Redis, production image) | **PASS** (section 5, job `158928170627`) |
  | Preview Redis connected over HTTP | **PASS** (`"redis":"ok"`, bundled loopback; external durable Redis card not entered yet) |
  | NVIDIA live 7-model verification | **BLOCKED** — prepared and automated in `live-acceptance.yml` (job `ephemeral-live`) and the preview job; `NVIDIA_API_KEY` repository secret not set, `AIGAMERIA_NVIDIA_API_KEY` card not entered |
  | DeepSeek independent live gate | **BLOCKED** — prepared in the same job; `DEEPSEEK_API_KEY` repository secret and `AIGAMERIA_DEEPSEEK_API_KEY` card not entered |
  | Code Studio → Vault → provider live E2E (no stub) | **BLOCKED** — automated in both jobs using the real Code Studio code from `feat/token-vault-integration`; needs the provider key and, on the preview, the admin token |
  | Preview quota / rate limit / rotation / revocation / expiry | **BLOCKED** — automated in `preview-live`; needs `PREVIEW_ADMIN_TOKEN`, `AIGAMERIA_ADMIN_TOKEN` on the preview and `AIGAMERIA_REDIS_URL` (external Redis) entered |

### Short owner instruction to unblock every live gate

1. **FreeMilk app → API key cards** (values are entered only there):
   - `AIGAMERIA_ADMIN_TOKEN` — any long random string you choose (keep it;
     the GitHub secret `PREVIEW_ADMIN_TOKEN` must hold the same value).
   - `AIGAMERIA_NVIDIA_API_KEY` — your real key from build.nvidia.com.
   - `AIGAMERIA_DEEPSEEK_API_KEY` — optional, only if DeepSeek is in scope.
   - `AIGAMERIA_REDIS_URL` — your durable Redis URL (e.g. free Upstash
     `rediss://default:…@host:port`); required before preview acceptance
     issues any real credential.
   - (`AIGAMERIA_VAULT_MASTER_KEY` is already entered.)
2. **GitHub → repository → Settings → Secrets and variables → Actions → New
   repository secret**:
   - `NVIDIA_API_KEY` = the same NVIDIA key.
   - `DEEPSEEK_API_KEY` = the DeepSeek key (optional).
   - `PREVIEW_ADMIN_TOKEN` = the same value as `AIGAMERIA_ADMIN_TOKEN`.
3. **Publish the preview** (Run / Publish in the app) so the card values
   reach the server.
4. **Trigger the live gates**: push any small commit to
   `feat/universal-token-vault`, or GitHub → Actions → `Token Vault live
   acceptance` → **Run workflow** (both `ephemeral-live` and `preview-live`
   run; reports are attached as artifacts, and the existing `nvidia-live`
   job runs `tests/test_nvidia_live.py` on every push once `NVIDIA_API_KEY`
   exists).
5. The live gates then record the real per-model evidence; only then does
   Mission 10 move from PARTIAL to COMPLETE.
