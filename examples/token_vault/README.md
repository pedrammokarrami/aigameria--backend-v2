# Token Vault consumer examples

Each folder is a copyable minimum for one AIGAMERIA project. Every example
reads only `TOKEN_VAULT_BASE_URL` and its own `TOKEN_VAULT_PROJECT_KEY`; none
holds a provider key, names a model or picks a provider.

| Folder | Project | Calls |
|---|---|---|
| `aigameria-ai-core/` | AIGAMERIA AI Core | `execute` (Python, bundled SDK) |
| `aigameria-game-archive/` | AIGAMERIA Game Archive | `execute` (Node, plain fetch) |
| `petros/` | Petros | `status` then `execute` (Python, urllib) |
| `code-studio/` | Code Studio | the real integration lives in the Code Studio repository (`server/token-vault.js`) |
| `future-project/` | a new project | the minimal template of the whole contract |

Run one with:

```bash
export TOKEN_VAULT_BASE_URL=https://aigameria.com/aigameria-ai
export TOKEN_VAULT_PROJECT_KEY=tva_...   # issued once by the Vault admin API
export TOKEN_VAULT_PROJECT_ID=aigameria-ai-core
python3 examples/token_vault/aigameria-ai-core/example.py
```

Never put the credential in a URL, a frontend bundle or a log line.
