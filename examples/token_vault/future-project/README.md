# New project → Universal Free Token Vault: the minimal contract

Set only these two variables in the project and one `project_id` string:

```bash
TOKEN_VAULT_BASE_URL=https://aigameria.com/aigameria-ai
TOKEN_VAULT_PROJECT_KEY=tva_...
TOKEN_VAULT_PROJECT_ID=my-new-project
```

Ask the operator to issue the credential:

```http
POST /api/v1/token-vault/admin/projects
X-Admin-Token: <admin token>
Content-Type: application/json

{"project_id": "my-new-project", "name": "My new project"}
```

The response shows `credential` once; store it as `TOKEN_VAULT_PROJECT_KEY`.

Ask for one answer:

```http
POST /api/v1/token-vault/execute
Authorization: Bearer <TOKEN_VAULT_PROJECT_KEY>
Content-Type: application/json
Idempotency-Key: my-request-0001

{
  "project_id": "my-new-project",
  "task": "chat",
  "input": "Write one sentence about the new project.",
  "generation_parameters": {"max_tokens": 256}
}
```

Read `status`; when `"ok"` show `result.text`, otherwise handle `error_code`
(`rate_limited` with `Retry-After`, `quota_exceeded`, `timeout`,
`unavailable`, `vault_not_configured`, `invalid_request`, credential
errors). Retry a failed call with the same `Idempotency-Key`.

Rules: no provider key in this project, no provider or model name anywhere,
credential only in the Authorization header, whole contract in
`docs/token-vault/INTEGRATION.md`.
