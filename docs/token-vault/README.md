# AIGAMERIA Universal Free Token Vault — documentation index

| Document | What it covers |
|---|---|
| [ARCHITECTURE.md](./ARCHITECTURE.md) | Components, request lifecycle, persistence and what the public API never returns |
| [API.md](./API.md) | Public contract (`/execute`, `/models`, `/status`, `/usage`), error codes and the separate admin API |
| [THREAT-MODEL.md](./THREAT-MODEL.md) | Assets, controls mapped to tests, residual risks |
| [DEPLOYMENT-RECOVERY.md](./DEPLOYMENT-RECOVERY.md) | Configuration, network layout, deploy/bootstrap, recovery and monitoring |
| [PROVIDER-ONBOARDING.md](./PROVIDER-ONBOARDING.md) | How to add a provider without changing any consuming project |
| [INTEGRATION.md](./INTEGRATION.md) | What a consuming project configures and how it calls the Vault (with examples) |
| [ACCEPTANCE.md](./ACCEPTANCE.md) | Real HTTP acceptance evidence and the CI run record |
| [LIVE-ACCEPTANCE.md](./LIVE-ACCEPTANCE.md) | The automated live gates: NVIDIA 7-model verification, DeepSeek independent gate, Code Studio E2E, preview operations, container redeploy persistence, and the exact owner secrets needed |

Code: `app/token_vault.py` (core), `app/token_vault_api.py` (routes),
`sdk/token_vault_client.py` (dependency-free client),
`tests/test_token_vault.py`, `tests/test_token_vault_sdk.py`.
