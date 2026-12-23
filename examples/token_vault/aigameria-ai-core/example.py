"""AIGAMERIA AI Core → Universal Free Token Vault (Python, bundled SDK)."""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))

from sdk.token_vault_client import TokenVaultClient  # noqa: E402


def main() -> int:
    vault = TokenVaultClient.from_env()
    answer = vault.execute(
        project_id=os.environ.get("TOKEN_VAULT_PROJECT_ID", "aigameria-ai-core"),
        task="chat",
        input=os.environ.get("VAULT_PROMPT", "Write one short line about AIGAMERIA."),
        generation_parameters={"max_tokens": 128},
        idempotency_key=os.environ.get("VAULT_IDEMPOTENCY_KEY") or None,
    )
    if answer.get("status") != "ok":
        print("vault error:", answer.get("error_code"))
        return 1
    print(answer["result"]["text"])
    print("usage:", answer["usage_metadata"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
