# AIGAMERIA Universal Free Token Vault — architecture

The Vault is the one server-side capability through which AIGAMERIA and Petros
projects reach the free AI providers. A consuming project knows only
`TOKEN_VAULT_BASE_URL` and its own project credential; provider names, provider
keys, the model registry and every routing decision stay inside this service.

```
consuming project (e.g. Code Studio)
   │  Authorization: Bearer tva_…            (its own project credential)
   ▼
POST /api/v1/token-vault/execute            ← public API (app/token_vault_api.py)
   │
   ├─ TLS check              https only (X-Forwarded-Proto / https scheme)
   ├─ authenticate           credential prefix + salted SHA-256 hash, hmac.compare_digest
   │                         active / not revoked / not expired
   ├─ authorize              scope: execute | models | status | usage
   ├─ validate               project_id, task, preferences, input, generation_parameters
   ├─ idempotency            optional Idempotency-Key: replay or 409 conflict
   ├─ admit                  per-project per-minute rate limit + daily request/token quota
   ├─ private router         app/token_vault.py → app/free_tokens.py → app/token_providers.py
   │                         (provider registry + model capability registry +
   │                          health/availability monitor + circuit breakers +
   │                          failover + exact usage ledger)
   └─ sanitize               one public envelope, fixed error-code vocabulary
   ▼
{request_id, status, result, usage_metadata, error_code?}
```

## Components

| Component | Where | What it does |
|---|---|---|
| Provider registry | `app/token_vault.py` (`_default_provider`, `_ensure_provider`, `check_provider`) + `app/token_providers.py` | The providers that exist (DeepSeek #1, NVIDIA #2), their env keys, their model registries (7 active NVIDIA models, 26 diagnostic) and their exact-usage parsing. Never shown by the public API. |
| Encrypted secret manager | `SecretManager` in `app/token_vault.py` | Provider keys uploaded by the admin are encrypted at rest with Fernet; the encryption key is derived (SHA-256) from `AIGAMERIA_VAULT_MASTER_KEY`, which is itself never stored. Rotation replaces the ciphertext; DELETE revokes it. |
| Project store | `TokenVault` (`create_project`, `rotate_project`, `revoke_project`, `authenticate`) | Per-project credential (raw value shown once at issue/rotation; only a random salt and salted SHA-256 hash are stored), expiry (default 30 days, per-project `ttl_s`), revocation, scopes, limits, exact usage, history and audit log. Persisted in Redis under `aigameria_adk:token_vault:store` with no expiry (`ttl=0`), with an in-process fallback while Redis is unavailable. |
| Private routing engine | `TokenVault.run_private`, `_internal_task`, `FreeTokenReservoir.run` | Maps the public `task` and `model_preferences` onto the reservoir's own routed request. The reservoir selects only verified active models, ranks them, and fails over along its candidate chain. The public response never carries the provider, the model id, the attempts or the skipped list. |
| Model capability registry | `NVIDIA_ACTIVE_MODELS` / `NVIDIA_DIAGNOSTIC_MODELS` in `app/token_providers.py`; `TokenVault.public_models`, `_capability_states` | The public vocabulary is capability names only: tasks `chat`, `reasoning`, `visible`; preferences `visible`, `reasoning`, `fast`, `balanced`. |
| Health and availability monitor | `HealthTracker` in `app/token_providers.py`; `TokenVault.public_status` | Keeps provider health (API configured / provider health), model availability counts and per-task capability state separately. A task is `available` only when a model's live entry is `healthy` and its circuit is closed; a configured key with no live evidence is `unverified`. |
| Quota and rate limit manager | `TokenVault.admit`, `record_outcome`, `app/cache.py::incr` | Per-project per-minute fixed-window counter (Redis `INCR`/`EXPIRE`, in-process fallback), daily request quota and daily token quota counted from exact usage. Optional per-project `limits` override the defaults. |
| Authentication and authorization | `TokenVault.authenticate`, `require_scope`, `require_project`, `require_tls`; admin routes via `app/main.py::require_admin` | Every public request authenticates with the project credential; the admin API is separate and uses the existing fail-closed `X-Admin-Token` gate. A project credential never opens an admin route and the admin token never opens a public route. |
| Usage and audit logging | `TokenVault.record_outcome`, `_audit`; `FreeTokenReservoir` ledger | Per-project exact token counters (live totals, today, per task, last 20 sanitized request records) and an admin audit trail (project created/rotated/revoked, provider key set/cleared). No secret value is written to either. |
| Failover and recovery engine | `FreeTokenReservoir._plan`, `HealthTracker`, `revalidate`, `app/token_vault.py::run_private` | Circuit breakers per model with exponential cooldown, bounded background revalidation, failover to the next eligible model, idempotent replay for caller retries. |

## Request lifecycle (execute)

1. `require_tls` — plain http is refused unless it arrived through a proxy that
   says `X-Forwarded-Proto: https` (configurable for local tests only).
2. `authenticate` — `Authorization: Bearer tva_…`; the credential is matched
   by its 12-character prefix and constant-time hash comparison; revoked and
   expired credentials are refused with distinct fixed codes.
3. `require_scope("execute")` — a credential issued without `execute` cannot
   run anything.
4. Body size limit (middleware and route), JSON parse, `parse_execute`
   validation: `project_id` must match the credential, `task` and
   `model_preferences` must be in the approved public vocabulary, `input`
   must be a non-empty string (or `{"text"|"prompt": …}`) within the size
   limit, `generation_parameters` accepts only `max_tokens`, `language`,
   `timeout` within their bounds.
5. `Idempotency-Key` (optional, 8–96 chars of `A-Za-z0-9._-`): a stored
   answer for the same project + key + request fingerprint is replayed with
   `Idempotency-Replayed: true` and the upstream is not called again; the
   same key with a different request is `409 idempotency_conflict`.
6. `admit` — daily request/token quota and per-minute rate limit, counted per
   project.
7. `run_private` — provider keys are the decrypted Vault secrets where the
   admin stored one, else the service's own env keys. The reservoir routes,
   calls, records exact usage and updates health. No retry of the same model
   is added by the Vault; the candidate chain is one call per distinct
   eligible model and the caller's retries are covered by `Idempotency-Key`.
8. `record_outcome` — exact usage into the project's counters and sanitized
   history; the public envelope is built from the winner's exact usage and
   text only.

## Persistence and isolation

- The Vault store shares this service's Redis DB and prefix
  (`aigameria_adk:token_vault:store`), written with no expiry so
  `volatile-lru` memory pressure cannot evict credentials, audit or usage.
- Without Redis the store, rate counters and the Free Tokens ledger live in
  process memory; the admin status reports `store_persistence:
  memory-fallback`. After a restart in that mode, issued credentials are gone
  and must be re-issued (documented in DEPLOYMENT-RECOVERY.md).
- The internal LibreTranslate container stays loopback-only; the backend keeps
  binding `127.0.0.1:8095` behind Nginx.

## What the public API never returns

Provider names, provider keys or key fragments, model ids, routing decisions,
attempt/skip chains, upstream response headers, upstream error text, internal
addresses, secret storage paths and the Vault master key. The admin API (the
existing `X-Admin-Token` gate) is the only place where provider names appear
in Vault responses.
