"""The lightweight Vault client against a real local HTTP stub (real sockets).

The stub is a plain http.server on 127.0.0.1 implementing the Vault's public
contract; the tests prove what the client sends (credential, idempotency key,
body) and how it reads both the success envelope and the error envelope.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Iterator, List

import pytest

from sdk.token_vault_client import TokenVaultClient, TokenVaultError


class _StubHandler(BaseHTTPRequestHandler):
    calls: List[Dict[str, Any]] = []

    def log_message(self, *args: Any) -> None:  # keep the test output clean
        return

    def _send(self, status: int, body: Dict[str, Any]) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802 - http.server naming
        _StubHandler.calls.append(
            {
                "method": "GET",
                "path": self.path,
                "auth": self.headers.get("Authorization"),
            }
        )
        if self.path.startswith("/api/v1/token-vault/models"):
            self._send(
                200,
                {
                    "ok": True,
                    "tasks": ["chat", "reasoning", "visible"],
                    "preferences": ["visible", "reasoning", "fast", "balanced"],
                    "request_id": "req_stub",
                },
            )
            return
        if self.path.startswith("/api/v1/token-vault/usage"):
            self._send(
                200,
                {
                    "ok": True,
                    "project_id": "code-studio",
                    "usage": {"requests": 0},
                    "request_id": "req_stub",
                },
            )
            return
        self._send(404, {"error_code": "not_found"})

    def do_POST(self) -> None:  # noqa: N802 - http.server naming
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        body = json.loads(raw.decode("utf-8") or "{}")
        _StubHandler.calls.append(
            {
                "method": "POST",
                "path": self.path,
                "auth": self.headers.get("Authorization"),
                "idempotency": self.headers.get("Idempotency-Key"),
                "body": body,
            }
        )
        if body.get("input") == "denied":
            self._send(
                401,
                {
                    "request_id": "req_stub",
                    "status": "error",
                    "result": None,
                    "usage_metadata": {},
                    "error_code": "credential_invalid",
                },
            )
            return
        self._send(
            200,
            {
                "request_id": "req_stub",
                "status": "ok",
                "result": {"text": "stub answer"},
                "usage_metadata": {"total_tokens": 5},
            },
        )


@pytest.fixture()
def vault_stub() -> Iterator[str]:
    _StubHandler.calls = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def test_the_client_needs_only_the_base_url_and_the_project_credential(
    vault_stub: str,
) -> None:
    client = TokenVaultClient(
        vault_stub, "tva_test_credential_value", project_id="code-studio"
    )
    models = client.models()
    assert models["ok"] is True
    assert "result" not in models
    answer = client.execute(
        input="write one line",
        task="chat",
        generation_parameters={"max_tokens": 64},
        idempotency_key="idem-key-1234",
    )
    assert answer["status"] == "ok"
    assert answer["result"]["text"] == "stub answer"
    assert answer["usage_metadata"]["total_tokens"] == 5
    usage = client.usage()
    assert usage["ok"] is True
    calls = _StubHandler.calls
    assert calls[0]["method"] == "GET"
    assert calls[0]["path"] == "/api/v1/token-vault/models"
    assert calls[0]["auth"] == "Bearer tva_test_credential_value"
    execute_call = calls[1]
    assert execute_call["path"] == "/api/v1/token-vault/execute"
    assert execute_call["auth"] == "Bearer tva_test_credential_value"
    assert execute_call["idempotency"] == "idem-key-1234"
    assert execute_call["body"] == {
        "project_id": "code-studio",
        "task": "chat",
        "input": "write one line",
        "generation_parameters": {"max_tokens": 64},
    }
    assert calls[2]["path"] == "/api/v1/token-vault/usage?project_id=code-studio"
    joined = json.dumps(calls)
    assert "nvidia" not in joined.lower()
    assert "deepseek" not in joined.lower()


def test_execute_returns_the_error_envelope_and_reads_raise(vault_stub: str) -> None:
    client = TokenVaultClient(
        vault_stub, "tva_test_credential_value", project_id="code-studio"
    )
    denied = client.execute(input="denied")
    assert denied["status"] == "error"
    assert denied["error_code"] == "credential_invalid"
    assert denied["request_id"] == "req_stub"
    with pytest.raises(TokenVaultError) as caught:
        client.status()
    assert caught.value.status == 404
    assert caught.value.code == "not_found"


def test_from_env_reads_only_the_two_variable_names() -> None:
    client = TokenVaultClient.from_env(
        {
            "TOKEN_VAULT_BASE_URL": "https://vault.example/",
            "TOKEN_VAULT_PROJECT_KEY": "tva_env_credential",
            "TOKEN_VAULT_PROJECT_ID": "code-studio",
        }
    )
    assert client.base_url == "https://vault.example"
    assert client.project_key == "tva_env_credential"
    assert client.project_id == "code-studio"
    with pytest.raises(ValueError):
        TokenVaultClient.from_env({"TOKEN_VAULT_BASE_URL": "https://vault.example"})
    with pytest.raises(ValueError):
        TokenVaultClient.from_env({"TOKEN_VAULT_PROJECT_KEY": "tva_only"})
