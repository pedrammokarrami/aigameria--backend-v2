# Code Studio → Universal Free Token Vault

Code Studio's real integration lives in the Code Studio repository:

- `server/token-vault.js` — the Vault adapter (request body, headers, error
  mapping, `completeWithVault`)
- `server/agents/llm.js` — `complete()` routes through the Vault when
  `TOKEN_VAULT_BASE_URL` + `TOKEN_VAULT_PROJECT_KEY` are set; the direct
  OpenAI-compatible provider path is unchanged otherwise
- `server/config.js` — reads `TOKEN_VAULT_BASE_URL`,
  `TOKEN_VAULT_PROJECT_KEY`, `TOKEN_VAULT_PROJECT_ID`
- `tests/token-vault.test.js` — contract tests over a real local HTTP stub
- `.github/workflows/token-vault-tests.yml` — the CI job that runs them

Configuration on the server or the published container:

```
TOKEN_VAULT_BASE_URL=https://aigameria.com/aigameria-ai
TOKEN_VAULT_PROJECT_KEY=tva_...            # issued by the Vault admin API for code-studio
TOKEN_VAULT_PROJECT_ID=code-studio
PROVIDER_BASE_URL=                         # optional: unused while the Vault is on
PROVIDER_API_KEY=                          # no provider key is stored here
```

`GET /api/system` answers `vault: { configured: true, projectId: "code-studio" }`
without ever returning the credential.
