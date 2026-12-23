"""Petros → Universal Free Token Vault (Python, urllib only).

Reads the sanitized status first, then asks for one answer. The credential
travels only in the Authorization header.
"""

from __future__ import annotations

import json
import os
import urllib.request

BASE = os.environ.get("TOKEN_VAULT_BASE_URL", "").rstrip("/")
KEY = os.environ.get("TOKEN_VAULT_PROJECT_KEY", "")
PROJECT = os.environ.get("TOKEN_VAULT_PROJECT_ID", "petros")


def call(method: str, path: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Authorization": f"Bearer {KEY}", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=90) as response:
        return json.loads(response.read().decode("utf-8") or "{}")


def main() -> int:
    if not BASE or not KEY:
        print("Set TOKEN_VAULT_BASE_URL and TOKEN_VAULT_PROJECT_KEY")
        return 2
    status = call("GET", f"/api/v1/token-vault/status?project_id={PROJECT}")
    print("vault status:", status.get("status"), status.get("states", {}).get("capabilities"))
    if status.get("status") in ("not_configured", "unavailable"):
        return 1
    answer = call(
        "POST",
        "/api/v1/token-vault/execute",
        {
            "project_id": PROJECT,
            "task": "chat",
            "input": "Suggest one next step for a pet care plan.",
            "generation_parameters": {"max_tokens": 256},
        },
    )
    if answer.get("status") != "ok":
        print("vault error:", answer.get("error_code"))
        return 1
    print(answer["result"]["text"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
