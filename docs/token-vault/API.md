# AIGAMERIA Universal Free Token Vault — API specification

Base path: `/api/v1/token-vault` (public Nginx route `/aigameria-ai/api/v1/token-vault`).
Public endpoints accept only a project credential. Admin endpoints accept
only the admin token. Transport: https only.

## Public API

Authentication header on every public call:

```
Authorization: Bearer tva_<project credential>
```

### `POST /api/v1/token-vault/execute`

Request JSON:

```json
{
  "project_id": "code-studio",
  "task": "chat",
  "model_preferences": ["fast"],
  "input": "Write a one-line commit message for a cache fix.",
  "generation_parameters": {
    "max_tokens": 256,
    "language": "en",
    "timeout": 45
  }
}
```

| Field | Required | Rules |
|---|---|---|
| `project_id` | yes | `^[a-z0-9][a-z0-9._-]{1,63}$`; must equal the credential's project. |
| `task` | no (default `chat`) | one of `chat`, `reasoning`, `visible`. |
| `model_preferences` | no | up to 8 strings from `visible`, `reasoning`, `fast`, `balanced` — capability hints, not model or provider names. |
| `input` | yes | a non-empty string, or `{"text": …}` / `{"prompt": …}`; at most `AIGAMERIA_VAULT_MAX_INPUT_CHARS` (8000) characters. |
| `generation_parameters` | no | `max_tokens` (16…`AIGAMERIA_VAULT_MAX_OUTPUT_TOKENS`, default cap 4096), `language` (≤12 chars), `timeout` (0.5…120 s). Other keys are ignored. |

Optional header: `Idempotency-Key: <8–96 chars of A-Za-z0-9._->`. The first
answer for that key is stored for `AIGAMERIA_VAULT_IDEMPOTENCY_TTL_S` (24 h)
and replayed with `Idempotency-Replayed: true`; the same key with a different
request answers `409 idempotency_conflict`.

Response (always this shape):

```json
{
  "request_id": "req_9f2c…",
  "status": "ok",
  "result": {
    "text": "…",
    "visible_chars": 42,
    "reasoning_only": false,
    "finish_reason": "stop"
  },
  "usage_metadata": {
    "prompt_tokens": 23,
    "completion_tokens": 16,
    "reasoning_tokens": 0,
    "cached_tokens": 0,
    "total_tokens": 39
  }
}
```

On failure `status` is `"error"`, `result` is `null` and `error_code` is one
of the fixed codes below (a `usage_metadata` may hold exact tokens if any
were reported before the failure). HTTP status for a completed-but-failed
execute: `503` (`vault_not_configured`, `unavailable`), `504` (`timeout`),
`429` (`rate_limited`), `422` (`content_blocked`), `400` (`invalid_request`),
`502` (`upstream_error`).

### `GET /api/v1/token-vault/models`

Approved public capabilities and limits (no provider or model names):

```json
{
  "ok": true,
  "tasks": ["chat", "reasoning", "visible"],
  "preferences": ["visible", "reasoning", "fast", "balanced"],
  "limits": {"max_input_chars": 8000, "max_output_tokens": 4096},
  "request_id": "req_…"
}
```

### `GET /api/v1/token-vault/status[?project_id=…]`

Sanitized availability, kept as separate statuses:

```json
{
  "ok": true,
  "status": "available | unverified | unavailable | not_configured",
  "states": {
    "provider_api": "configured | not_configured",
    "provider_health": "ok | degraded | unavailable | not_configured",
    "model_availability": {"available": 0, "unverified": 0, "degraded": 0, "unavailable": 0},
    "capabilities": {"chat": "available", "reasoning": "unverified", "visible": "unverified"}
  },
  "project": {"project_id": "code-studio", "expires_at": "…Z", "scopes": ["execute", "models", "status", "usage"]},
  "limits": {"requests_per_minute": 20, "requests_per_day": 500, "tokens_per_day": 200000},
  "usage_today": {"day": "…", "requests": 0, "tokens": 0, "requests_remaining": 500, "tokens_remaining": 200000},
  "checked_at": "…Z",
  "request_id": "req_…"
}
```

A capability is `available` only after a live successful call was recorded
for an eligible model; a configured key with no live evidence is `unverified`.
The real provider names behind these states are admin-only.

### `GET /api/v1/token-vault/usage[?project_id=…]`

This project's own counters only (another project's `project_id` is `403
project_mismatch`):

```json
{
  "ok": true,
  "project_id": "code-studio",
  "usage": {
    "requests": 12,
    "errors": 1,
    "tokens": {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0, "cached_tokens": 0, "total_tokens": 0},
    "today": {"day": "…", "requests": 2, "tokens": 39},
    "tasks": {"chat": {"requests": 2, "total_tokens": 39}},
    "history": [{"request_id": "req_…", "at": "…Z", "task": "chat", "status": "ok", "elapsed_ms": 812, "total_tokens": 39, "error_code": ""}],
    "last_request_at": "…Z"
  },
  "limits": {"requests_per_minute": 20, "requests_per_day": 500, "tokens_per_day": 200000},
  "period": "all-time counters and today (UTC) window",
  "request_id": "req_…"
}
```

## Error codes (public, fixed vocabulary)

| `error_code` | HTTP | Meaning |
|---|---|---|
| `credential_required` | 401 | No `Authorization: Bearer` header. |
| `credential_invalid` | 401 | Unknown, malformed or rotated-away credential. |
| `credential_revoked` | 401 | The credential was revoked by the admin. |
| `credential_expired` | 401 | The credential's `expires_at` has passed. |
| `credential_scope` | 403 | The credential's scopes do not include this operation. |
| `tls_required` | 403 | Not an https request. |
| `project_mismatch` | 403 | `project_id` does not match the credential. |
| `invalid_request` | 400 | Malformed JSON, unknown task/preference, bad parameters. |
| `request_too_large` | 413 | Body or input larger than the configured limits. |
| `idempotency_conflict` | 409 | `Idempotency-Key` reused with a different request. |
| `rate_limited` | 429 | Per-project per-minute limit exceeded (`Retry-After: 60`). |
| `quota_exceeded` | 429 | Daily request or token quota exhausted. |
| `vault_not_configured` | 503 | No provider key is configured yet. |
| `unavailable` | 503 | No model currently eligible with evidence. |
| `timeout` | 504 | The model did not answer in time. |
| `upstream_error` | 502 | The model request failed (details stay internal). |
| `content_blocked` | 422 | Blocked by the model's content filter. |

Error bodies for the public API are the same envelope with `status: "error"`
and `error_code`; no upstream text, host, model or provider name is included.

## Admin API (separate; `X-Admin-Token` only)

Header on every admin call: `X-Admin-Token: <AIGAMERIA_ADMIN_TOKEN>`. With no
admin token configured the whole admin API (including these routes) answers
`401` fail-closed.

| Method | Path | Purpose |
|---|---|---|
| GET | `/admin/status` | Secret storage state, providers, projects, audit tail, health summary. |
| GET | `/admin/projects` | Project list: prefix, status, scopes, limits, counters (never hashes or credentials). |
| POST | `/admin/projects` | Create a project credential. Body `{project_id, name?, scopes?, limits?, ttl_s?}`; the new credential is returned once (`credential`, `token_prefix`, `expires_at`). `409 project_exists`. |
| POST | `/admin/projects/{project_id}/rotate` | New credential, shown once; the old one stops working at once. |
| POST | `/admin/projects/{project_id}/revoke` | Revoke the credential (`credential_revoked` afterwards). |
| PUT | `/admin/providers/{provider}/key` | Encrypt and store the provider key (`{"api_key": "…"}`); `503 master_key_required` without `AIGAMERIA_VAULT_MASTER_KEY`. The key is never logged or returned. |
| DELETE | `/admin/providers/{provider}/key` | Revoke the stored provider key (env key still applies if set). |
| POST | `/admin/providers/{provider}/check` | Verify one provider independently: auth + `GET /models` + balance (when the provider has one). `key_source: vault | environment | none`. |

Admin responses use the provider names (`deepseek`, `nvidia`); the public API
does not. Admin requests are TLS-checked as well.
