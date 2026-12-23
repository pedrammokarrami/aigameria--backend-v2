# AIGAMERIA Universal Free Token Vault — security threat model

The Vault does not rely on obscurity: every public route authenticates,
authorizes by project and scope, rate-limits and validates on its own. The
hidden names (provider, model, routing) are an extra layer, not the control.

## Assets

1. Provider API keys (DeepSeek, NVIDIA): env values or Fernet ciphertext in
   the Vault store; never in public responses, URLs, logs, frontend bundles,
   git history or CI logs.
2. The Vault master key (`AIGAMERIA_VAULT_MASTER_KEY`): env only.
3. Project credentials (`tva_…`): only the salt + salted SHA-256 hash are
   stored; the raw value is shown once at create/rotation.
4. Admin token (`AIGAMERIA_ADMIN_TOKEN`): the existing fail-closed admin gate.
5. Per-project usage and quotas, and internal routing/model registry.

## Controls and the threats they cover

| # | Threat | Control | Where it is tested |
|---|---|---|---|
| 1 | Plain-http interception | https required: `https` scheme or `X-Forwarded-Proto: https`; else `403 tls_required` (admin routes too). | `test_tls_is_required_for_vault_routes` |
| 2 | Anonymous caller uses the Vault | Per-project bearer credential on every public route; missing → `401 credential_required`. | `test_public_and_admin_apis_are_separate` |
| 3 | Guessing / replay of credentials | 256-bit random tokens (`secrets.token_urlsafe(32)`), prefix lookup + constant-time `hmac.compare_digest` on salt+SHA-256 hash; malformed → `credential_invalid`. | `test_revoked_expired_rotated_and_malformed_credentials` |
| 4 | Long-lived credential theft | Expiry (default 30 days, per-project `ttl_s`), one-call rotation and revocation; distinct errors for expired/revoked. | same test |
| 5 | One project reaches another's data or quota | Credential binds `project_id`; body/query `project_id` must match (`403 project_mismatch`); usage, history and rate counters are per project; admin list never returns credentials or hashes. | `test_project_mismatch_and_scope_least_privilege`, `test_cross_project_isolation`, `test_rate_limit_is_enforced_per_project` |
| 6 | Over-privileged credential | Scopes `execute`, `models`, `status`, `usage` chosen at creation; a missing scope → `403 credential_scope`. | `test_project_mismatch_and_scope_least_privilege` |
| 7 | Project credential reaches admin operations | Admin routes depend only on `X-Admin-Token`; a project bearer is never read there; the admin token is never accepted as a project credential. Admin stays fail-closed without its token. | `test_public_and_admin_apis_are_separate`, `test_vault_admin_fails_closed_without_an_admin_token`, `tests/test_security_admin.py` |
| 8 | Key theft from the store | Provider keys uploaded by admin are Fernet-encrypted with a key derived from `AIGAMERIA_VAULT_MASTER_KEY`; only ciphertext is stored; writes fail closed (`master_key_required`) without the master key. | `test_provider_key_is_encrypted_at_rest_and_rotatable` |
| 9 | Key rotation / revocation | Re-`PUT` replaces the ciphertext (rotation); `DELETE` revokes it; the env key still applies only if set. | same test |
| 10 | Abuse: flooding or exhausting a provider | Per-project per-minute rate limit and daily request + token quotas, counted from exact usage; optional per-project overrides; `Retry-After` on `429`. | `test_rate_limit_is_enforced_per_project`, `test_daily_request_and_token_quotas` |
| 11 | Oversized / hostile bodies | Content-Length limit (`AIGAMERIA_VAULT_MAX_REQUEST_BYTES`, default 64 KiB) in middleware and route; input length limit; strict types for every field; malformed JSON → `400 invalid_request` envelope. | `test_execute_validates_its_input_contract` |
| 12 | Double execution of a non-idempotent call | Optional `Idempotency-Key`: first answer stored and replayed, upstream not called again; different payload → `409`. The Vault adds no retry of the same model. | `test_idempotency_replays_and_rejects_a_conflicting_payload` |
| 13 | SSRF / injection | The consumer cannot pass a URL, host, header or model id: `task` and `model_preferences` are whitelisted literals; `input` is sent as plain prompt text; no provider response header is forwarded; request bodies are JSON-parsed, never evaluated. | `test_execute_validates_its_input_contract` |
| 14 | Internal detail leaks through errors | Fixed public error-code vocabulary; failure envelope never carries upstream text, status, host, model or provider; diagnostics endpoint is admin-only; `/health` no longer carries diagnostics. | `test_provider_failure_is_sanitized` |
| 15 | Secrets in logs / responses / store / CI | Admin token read from `.env` via curl stdin; provider keys never echoed; Vault store holds hashes and ciphertext only; tests assert no credential, provider key, admin token or master key in responses, store or app log; CI uses fake values only. | `test_no_secret_reaches_the_logs_audit_or_public_responses` |
| 16 | No public internal health/debug interface | `/api/v1/diagnostics` requires the admin token; Vault internal health is in admin status only; public `/health` carries liveness plus provider-name summary only (no keys, models, errors or diagnostics). | `test_public_and_admin_apis_are_separate`, `test_provider_failure_is_sanitized` |
| 17 | Claiming availability without evidence | Public status reports `available` only from a live `healthy` health entry with a closed circuit; configured but never verified is `unverified`; provider API / provider health / model availability are separate fields. | `test_status_never_claims_availability_without_evidence`, `test_execute_success_is_sanitized_and_never_exposes_internals` |
| 18 | Network exposure | Backend stays on `127.0.0.1:8095` behind Nginx; internal LibreTranslate is loopback-only; Redis is internal to the Compose network (`127.0.0.1` published only). | `docker-compose.yml`, `deploy/nginx/aigameria-ai.conf` |
| 19 | Admin credential spoofing | Admin token compared with `hmac.compare_digest`; header-only (`?admin_token=`, `Authorization: Bearer` and `X-Provider-Key` do not authenticate); trailing-slash and wrong-method paths cannot bypass the dependency. | `tests/test_security_admin.py` |

## Residual risks and operational notes

- `/health` is public by design (platform liveness) and reports the two
  provider names with configured flags and model counts. Put it behind the
  proxy allow-list if even the provider names must stay private; the Vault's
  public API never exposes them.
- A request that times out may still have been billed by the provider. The
  Free Tokens ledger records only usage the provider reported; the Vault never
  invents usage. Use `Idempotency-Key` for safe caller retries.
- The Vault store's web layer talks to Redis inside the Compose network.
  Redis auth is a deployment concern (DEPLOYMENT-RECOVERY.md).
- If Redis is down the store runs on the process's memory fallback; a restart
  loses issued project credentials and provider ciphertext in that mode.
  Keep Redis healthy (`/health` shows `"redis": "ok"`) before issuing
  credentials.
- Rotating `AIGAMERIA_VAULT_MASTER_KEY` makes stored provider keys
  undecryptable (admin status shows `secret_error: decrypt_failed`); re-upload
  each provider key after a master-key rotation.
