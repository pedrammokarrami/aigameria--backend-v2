# Token Vault live acceptance — how the live gates run

All remaining live gates are automated and repeatable over real HTTP. No
provider is mocked; when a required secret is missing the gate prints
`[SKIPPED]` and never claims PASS.

## 1. Ephemeral live gate (CI job `Token Vault live acceptance / ephemeral-live`)

Workflow: `.github/workflows/live-acceptance.yml`
Script: `scripts/live_acceptance.py --mode local`

Runs a real uvicorn process against the real `redis:7-alpine` CI service with
the provider keys from repository secrets, then:

- **NVIDIA independent check** — `POST /api/v1/token-vault/admin/providers/nvidia/check`
  (real `GET /v1/models` with the real key).
- **NVIDIA live verification** — `POST /api/v1/free-tokens/verify`: one real
  call per one of the 7 registered models. The JSON report records each
  model's `ok`, access status, HTTP status, error class, error text, latency
  (`latency_ms`), exact usage, `finish_reason`, `reasoning_only`, `recorded`
  and invariants, plus discovery and totals. A model that times out or fails
  is recorded as `unavailable` with its error — never as available.
- **DeepSeek independent gate** — `POST /api/v1/token-vault/admin/providers/deepseek/check`
  (models + balance) and one real DeepSeek completion through
  `POST /api/v1/free-tokens/run` with `provider: deepseek` and failover off,
  completely independent of NVIDIA.
- **Code Studio → Vault → provider end to end** — the real consumer code
  (`code-studio/server/agents/llm.js`, checked out from the
  `feat/token-vault-integration` branch) runs in a Node process whose
  environment holds **no provider key**, only `TOKEN_VAULT_BASE_URL`,
  `TOKEN_VAULT_PROJECT_KEY` and `TOKEN_VAULT_PROJECT_ID`. A Vault project
  credential is issued by the admin API for the run and revoked afterwards.
- **Secret hygiene** — the run fails if any API key or credential value
  appears in the printed output or the JSON report.

The JSON report is uploaded as the `live-acceptance-local` artifact.

Required repository secrets (GitHub → Settings → Secrets and variables →
Actions):

| Secret | Needed for |
|---|---|
| `NVIDIA_API_KEY` | NVIDIA check, 7-model verification, Vault E2E; without it the job prints `[SKIPPED]` |
| `DEEPSEEK_API_KEY` | DeepSeek independent gate (otherwise that gate is `SKIPPED`) |

## 2. Preview live gate (CI job `Token Vault live acceptance / preview-live`)

Script: `scripts/live_acceptance.py --mode preview --base-url https://aigameria-backend-v2-34kc--preview.freemilk.app`

Against the deployed preview with `PREVIEW_ADMIN_TOKEN` (the same value as the
server's `AIGAMERIA_ADMIN_TOKEN`):

- **Environment precondition** — the preview must answer `"redis":"ok"` and
  the admin status must report `store_persistence: "redis"` **and**
  `store_redis_scope: "external"`. Without an external Redis
  (`AIGAMERIA_REDIS_URL` pointing at e.g. a managed `rediss://…` database) no
  real credential is issued and the gate fails with the exact reason.
- **Quota** — a fresh project with `requests_per_day: 2`: two real requests
  are counted and the third answers `429 quota_exceeded`.
- **Rate limit** — a fresh project with `requests_per_minute: 3`: three
  admitted, the fourth answers `429 rate_limited`; `/usage` reports exactly 3.
- **Rotation** — old credential `401 credential_invalid` at once; the new
  credential keeps the project's usage.
- **Revocation** — revoked credential `401 credential_revoked`.
- **Expiry** — a 60 s credential answers `401 credential_expired` after it
  expires.
- **Code Studio E2E** — the real consumer code gets a real provider answer
  through the preview Vault with no provider key in its process; usage is
  recorded exactly.
- **Cleanup** — every credential the run issued is revoked at the end.
- **Secret hygiene** — printed output and report contain no secret value.

Required repository secret: `PREVIEW_ADMIN_TOKEN` (same value as the
preview's `AIGAMERIA_ADMIN_TOKEN`). Without it the job prints `[SKIPPED]`.

Preview environment requirements before this gate can pass:

1. FreeMilk API key cards entered: `AIGAMERIA_ADMIN_TOKEN`,
   `AIGAMERIA_NVIDIA_API_KEY` (and `AIGAMERIA_DEEPSEEK_API_KEY` if DeepSeek
   is in scope), `AIGAMERIA_VAULT_MASTER_KEY`, and `AIGAMERIA_REDIS_URL`
   (external managed Redis `rediss://…`).
2. The preview published after those values were entered.
3. GitHub secret `PREVIEW_ADMIN_TOKEN` set to the same admin token value.

The JSON report is uploaded as the `live-acceptance-preview` artifact.

## 3. Container recreation / redeploy persistence (workflow `Token Vault container redeploy persistence`)

Workflow: `.github/workflows/vault-redeploy.yml`
Script: `scripts/vault_redeploy_acceptance.py`

Builds the production Docker image from the `Dockerfile`, starts a separate
`redis:7-alpine` container on a Docker network, runs the app container against
that external Redis (`AIGAMERIA_REDIS_URL=redis://redis:6379/3`), issues
credentials and consumes quotas, stores a provider secret (an explicit test
fixture value, never called), then destroys the app container and starts a
brand-new container from the same image. It asserts:

- the app container did not start its bundled loopback Redis
  (`/app/redis-data/redis.pid` absent) and reports `store_redis_scope:
  "external"`;
- the external Redis holds the provider secret as Fernet ciphertext only, no
  raw credential and no fixture key plaintext; the Vault store TTL is `-1`;
- after container recreation the credential still authenticates, usage is 3
  requests (not reset), the daily quota is still `429 quota_exceeded`, the
  provider secret still decrypts from the vault, the audit trail persists,
  and the store is still TTL `-1`;
- neither container's logs nor the report/output contain a secret.

The JSON report is uploaded as the `vault-redeploy` artifact.

## 4. How to trigger after the owner enters the secrets

1. Enter the FreeMilk card values and publish the preview (see
   [ACCEPTANCE.md](./ACCEPTANCE.md) section 3).
2. Add GitHub repository secrets `NVIDIA_API_KEY`, `DEEPSEEK_API_KEY` and
   `PREVIEW_ADMIN_TOKEN`.
3. Push any small commit to `feat/universal-token-vault`, or open GitHub →
   Actions → `Token Vault live acceptance` → **Run workflow**.
4. The two jobs write their evidence to the Actions log and the artifacts
   named above; the existing `nvidia-live` job in `nvidia-source2.yml` also
   runs `tests/test_nvidia_live.py` once `NVIDIA_API_KEY` is set.
