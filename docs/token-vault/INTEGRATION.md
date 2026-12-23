# AIGAMERIA Universal Free Token Vault — project integration guide

A consuming project uses **only** two things:

- `TOKEN_VAULT_BASE_URL` (for example `https://aigameria.com/aigameria-ai` or
  the service's own base URL ending where `/api/v1/token-vault/...` starts)
- its own authorized project credential (`TOKEN_VAULT_PROJECT_KEY`), plus the
  `project_id` it was issued for.

A consuming project does **not**: store NVIDIA or DeepSeek keys, pick a
provider or model, implement provider fallback, call a provider directly when
it uses the Vault, or depend on internal Vault details. Model names are not
part of the contract — only tasks and capability preferences.

## Request contract (any language)

```http
POST {TOKEN_VAULT_BASE_URL}/api/v1/token-vault/execute
Authorization: Bearer {TOKEN_VAULT_PROJECT_KEY}
Content-Type: application/json
Idempotency-Key: optional-stable-key-for-a-retry

{
  "project_id": "code-studio",
  "task": "chat",
  "model_preferences": ["fast"],
  "input": "Write a one-line commit message for a cache fix.",
  "generation_parameters": {"max_tokens": 256}
}
```

Read `status` and, when `"ok"`, `result.text`; otherwise `error_code` (see
`docs/token-vault/API.md`). On `429`/`503`/`504` retry with the same
`Idempotency-Key` and backoff; never retry with a new key.

## Python (bundled SDK)

`sdk/token_vault_client.py` is dependency-free (standard library only).

```python
from sdk.token_vault_client import TokenVaultClient

vault = TokenVaultClient.from_env()  # TOKEN_VAULT_BASE_URL + TOKEN_VAULT_PROJECT_KEY
answer = vault.execute(
    input="Summarize this changelog in one paragraph.",
    task="chat",
    generation_parameters={"max_tokens": 256},
    idempotency_key="changelog-2026-12-23",
)
if answer["status"] == "ok":
    print(answer["result"]["text"])
else:
    print(answer["error_code"])
```

`vault.models()`, `vault.status()` and `vault.usage()` read the sanitized
capability, availability and own-usage endpoints.

## Node / browser-backend (no dependency)

```js
const answer = await fetch(`${process.env.TOKEN_VAULT_BASE_URL}/api/v1/token-vault/execute`, {
  method: 'POST',
  headers: {
    authorization: `Bearer ${process.env.TOKEN_VAULT_PROJECT_KEY}`,
    'content-type': 'application/json',
    ...(idempotencyKey ? { 'idempotency-key': idempotencyKey } : {}),
  },
  body: JSON.stringify({
    project_id: 'code-studio',
    task: 'chat',
    input: prompt,
    generation_parameters: { max_tokens: 512 },
  }),
});
const body = await answer.json();
if (body.status === 'ok') return body.result.text;
throw new Error(body.error_code || 'vault request failed');
```

## curl

```bash
curl -fsS -X POST "$TOKEN_VAULT_BASE_URL/api/v1/token-vault/execute" \
  -H "Authorization: Bearer $TOKEN_VAULT_PROJECT_KEY" \
  -H 'content-type: application/json' \
  -d '{"project_id":"code-studio","task":"chat","input":"hello"}'
```

Colons inside JSON are fine; never put the credential in a URL.

## Examples in this repository

`examples/token_vault/` holds copyable examples per consumer:

- `aigameria-ai-core/` — a Python example calling `execute`
- `aigameria-game-archive/` — a Node example calling `execute`
- `petros/` — a Python example calling `status` then `execute`
- `code-studio/` — the real integration in the Code Studio repository
  (`server/token-vault.js`, wired into `server/agents/llm.js` when
  `TOKEN_VAULT_BASE_URL` and `TOKEN_VAULT_PROJECT_KEY` are set)
- `future-project/` — the minimal template with the whole contract

## Consumer checklist

- [ ] Only `TOKEN_VAULT_BASE_URL` and the project credential are configured;
      no provider key exists in the project's env, code or frontend bundle.
- [ ] Requests carry the credential in the `Authorization: Bearer` header
      (never a URL or query string).
- [ ] `project_id` equals the one the credential was issued for.
- [ ] Only capability names (`chat`/`reasoning`/`visible`,
      `visible`/`reasoning`/`fast`/`balanced`) are sent; no model names.
- [ ] `status`/`error_code` are handled without retrying blindly; retries use
      the same `Idempotency-Key`.
- [ ] The Vault responses are not logged with the credential attached.

## Admin-side onboarding of a project (operator)

1. `POST /api/v1/token-vault/admin/projects` with the admin token
   (`X-Admin-Token`) and `{ "project_id": "code-studio", "name": "Code Studio",
   "scopes": ["execute","status","usage","models"], "limits": { … } }`. The
   response returns the credential once; store it as the project's own
   `TOKEN_VAULT_PROJECT_KEY`.
2. Rotate or revoke with `POST …/admin/projects/code-studio/rotate` and
   `…/revoke`; the old credential stops working at once.
3. The project's `GET /api/v1/token-vault/usage?project_id=code-studio` shows
   only its own counters.
