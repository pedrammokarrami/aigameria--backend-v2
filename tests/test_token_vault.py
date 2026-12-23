"""AIGAMERIA Universal Free Token Vault: real HTTP through the FastAPI app.

Every public and admin expectation is exercised over HTTP with TestClient.
No network is called: provider keys are empty (or a fake upstream provider is
injected into the reservoir), Redis points at a closed port so the Vault uses
its in-process fallback, and the live provider tests stay the job of
tests/test_nvidia_live.py.
"""

from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional

from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.token_providers import COUNTER_FIELDS, DEEPSEEK, NVIDIA, ProviderResult

ADMIN_TOKEN = "vault-admin-test-token-7d1e"
MASTER_KEY = "vault-master-test-key-5b90"
ADMIN = {"X-Admin-Token": ADMIN_TOKEN}


@contextmanager
def _client(
    monkeypatch: Any,
    *,
    tls: bool = False,
    base_url: str = "http://testserver",
    **env: str,
) -> Iterator[TestClient]:
    values = {
        "AIGAMERIA_ENVIRONMENT": "production",
        "AIGAMERIA_ADMIN_TOKEN": ADMIN_TOKEN,
        "AIGAMERIA_ADMIN_ALLOW_OPEN": "false",
        "AIGAMERIA_DEEPSEEK_API_KEY": "",
        "AIGAMERIA_NVIDIA_API_KEY": "",
        "AIGAMERIA_REDIS_URL": "redis://127.0.0.1:1/3",
        "AIGAMERIA_VAULT_MASTER_KEY": MASTER_KEY,
        "AIGAMERIA_VAULT_REQUIRE_TLS": "true" if tls else "false",
        "AIGAMERIA_CORS_ORIGINS": "*",
    }
    values.update(env)
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    get_settings.cache_clear()
    try:
        with TestClient(app, base_url=base_url) as client:
            yield client
    finally:
        get_settings.cache_clear()


def _create_project(
    client: TestClient,
    project_id: str = "aigameria-ai-core",
    *,
    extra_headers: Optional[Dict[str, str]] = None,
    **body: Any,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {"project_id": project_id, "name": "Test project"}
    payload.update(body)
    headers = dict(ADMIN)
    if extra_headers:
        headers.update(extra_headers)
    response = client.post(
        "/api/v1/token-vault/admin/projects", json=payload, headers=headers
    )
    assert response.status_code == 201, response.text
    return response.json()


def _bearer(credential: str, **extra: str) -> Dict[str, str]:
    headers = {"Authorization": f"Bearer {credential}"}
    headers.update(extra)
    return headers


class _FakeProvider:
    """A stand-in upstream for the Vault's private routing path (no network)."""

    def __init__(
        self,
        name: str,
        *,
        configured: bool = True,
        model: str = "internal-model-secret-name",
        text: str = "hello from the model",
        usage: Optional[Dict[str, int]] = None,
        ok: bool = True,
        error: str = "",
        error_class: str = "",
        status: int = 200,
    ) -> None:
        self.name = name
        self.title = name.title()
        self.source_id = 1 if name == DEEPSEEK else 2
        self.configured = configured
        self.model = model
        self.text = text
        self.ok = ok
        self.error = error
        self.error_class = error_class
        self.status = status
        self.calls: List[Dict[str, Any]] = []
        self._usage = usage or {
            "prompt_tokens": 11,
            "completion_tokens": 7,
            "reasoning_tokens": 0,
            "cached_tokens": 0,
            "total_tokens": 18,
        }

    def default_model(self) -> str:
        return self.model

    def routes(self, task: str = "chat", preferred: Optional[str] = None) -> List[str]:
        return [self.model]

    async def complete(
        self,
        *,
        model: str,
        prompt: str,
        language: str,
        max_tokens: Any = None,
        timeout: Any = None,
        key: Any = None,
    ) -> ProviderResult:
        self.calls.append({"model": model, "prompt": prompt, "key": key})
        usage = {name: int(self._usage.get(name, 0)) for name in COUNTER_FIELDS}
        return ProviderResult(
            provider=self.name,
            model=model,
            ok=self.ok,
            status=self.status,
            elapsed_ms=12,
            usage=usage,
            visible_text=self.text if self.ok else "",
            visible_chars=len(self.text) if self.ok else 0,
            reasoning_only=False,
            finish_reason="stop" if self.ok else "",
            answer={"summary": self.text} if self.ok else {},
            error="" if self.ok else self.error,
            error_class="" if self.ok else self.error_class,
            trace={},
        )


def _use_nvidia_fake(monkeypatch: Any, fake: _FakeProvider) -> None:
    services = app.state.services
    providers = dict(services.free_tokens.providers)
    providers[NVIDIA] = fake
    monkeypatch.setattr(services.free_tokens, "providers", providers)


def _store_json() -> str:
    return json.dumps(app.state.services.token_vault._memory)


def test_public_and_admin_apis_are_separate(monkeypatch: Any) -> None:
    with _client(monkeypatch) as client:
        created = _create_project(client)
        bearer = _bearer(created["credential"])
        # the public API needs the project credential, never the admin token
        missing = client.get("/api/v1/token-vault/status")
        assert missing.status_code == 401
        body = missing.json()
        assert body["status"] == "error"
        assert body["error_code"] == "credential_required"
        assert set(body) == {
            "request_id",
            "status",
            "result",
            "usage_metadata",
            "error_code",
        }
        admin_on_public = client.get(
            "/api/v1/token-vault/status", headers={"X-Admin-Token": ADMIN_TOKEN}
        )
        assert admin_on_public.status_code == 401
        assert admin_on_public.json()["error_code"] == "credential_required"
        admin_as_bearer = client.get(
            "/api/v1/token-vault/status",
            headers=_bearer(ADMIN_TOKEN),
        )
        assert admin_as_bearer.status_code == 401
        assert admin_as_bearer.json()["error_code"] == "credential_invalid"
        # the project credential works on the public API
        status = client.get("/api/v1/token-vault/status", headers=bearer)
        assert status.status_code == 200, status.text
        # ...and cannot reach the admin API
        for path in (
            "/api/v1/token-vault/admin/status",
            "/api/v1/token-vault/admin/projects",
        ):
            refused = client.get(path, headers=bearer)
            assert refused.status_code == 401, path
            allowed = client.get(path, headers=ADMIN)
            assert allowed.status_code == 200, (path, allowed.text)
        # the debugging interface is admin only now
        assert client.get("/api/v1/diagnostics").status_code == 401
        assert client.get("/api/v1/diagnostics", headers=ADMIN).status_code == 200
        # the public health probe stays public
        assert client.get("/health").status_code == 200


def test_vault_admin_fails_closed_without_an_admin_token(monkeypatch: Any) -> None:
    with _client(monkeypatch, AIGAMERIA_ADMIN_TOKEN="") as client:
        refused = client.get("/api/v1/token-vault/admin/status")
        assert refused.status_code == 401
        assert refused.json()["detail"] == "admin token is not configured"
        with_header = client.get(
            "/api/v1/token-vault/admin/projects",
            headers={"X-Admin-Token": ADMIN_TOKEN},
        )
        assert with_header.status_code == 401
        created = client.post(
            "/api/v1/token-vault/admin/projects",
            json={"project_id": "aigameria-ai-core"},
            headers=ADMIN,
        )
        assert created.status_code == 401


def test_credential_is_shown_once_and_only_a_hash_is_stored(monkeypatch: Any) -> None:
    with _client(monkeypatch) as client:
        created = _create_project(client)
        credential = created["credential"]
        assert credential.startswith("tva_")
        store = _store_json()
        assert credential not in store
        assert created["token_prefix"] in store
        listed = client.get("/api/v1/token-vault/admin/projects", headers=ADMIN)
        assert listed.status_code == 200
        assert credential not in listed.text
        assert "token_hash" not in listed.text
        assert "token_salt" not in listed.text
        status = client.get("/api/v1/token-vault/admin/status", headers=ADMIN)
        assert status.status_code == 200
        assert credential not in status.text
        assert "token_hash" not in status.text
        assert MASTER_KEY not in status.text
        assert status.json()["store_redis_scope"] == "loopback"
        # a duplicate project id is refused
        again = client.post(
            "/api/v1/token-vault/admin/projects",
            json={"project_id": "aigameria-ai-core"},
            headers=ADMIN,
        )
        assert again.status_code == 409
        assert again.json()["error"] == "project_exists"


def test_project_mismatch_and_scope_least_privilege(monkeypatch: Any) -> None:
    with _client(monkeypatch) as client:
        first = _create_project(client, "aigameria-ai-core")
        second = _create_project(
            client, "petros", scopes=["status", "usage", "models"]
        )
        bearer_first = _bearer(first["credential"])
        bearer_second = _bearer(second["credential"])
        wrong = client.post(
            "/api/v1/token-vault/execute",
            json={"project_id": "petros", "task": "chat", "input": "hi"},
            headers=bearer_first,
        )
        assert wrong.status_code == 403
        assert wrong.json()["error_code"] == "project_mismatch"
        refused = client.post(
            "/api/v1/token-vault/execute",
            json={"project_id": "petros", "task": "chat", "input": "hi"},
            headers=bearer_second,
        )
        assert refused.status_code == 403
        assert refused.json()["error_code"] == "credential_scope"
        assert client.get("/api/v1/token-vault/models", headers=bearer_second).status_code == 200
        assert client.get("/api/v1/token-vault/status", headers=bearer_second).status_code == 200
        assert client.get("/api/v1/token-vault/usage", headers=bearer_second).status_code == 200
        crossed = client.get(
            "/api/v1/token-vault/usage?project_id=aigameria-ai-core",
            headers=bearer_second,
        )
        assert crossed.status_code == 403
        assert crossed.json()["error_code"] == "project_mismatch"
        crossed_status = client.get(
            "/api/v1/token-vault/status?project_id=aigameria-ai-core",
            headers=bearer_second,
        )
        assert crossed_status.status_code == 403


def test_revoked_expired_rotated_and_malformed_credentials(monkeypatch: Any) -> None:
    with _client(monkeypatch) as client:
        created = _create_project(client)
        old = created["credential"]
        for header in (
            {},
            {"Authorization": "Bearer"},
            {"Authorization": "Bearer not-a-vault-credential"},
            {"Authorization": f"Token {old}"},
        ):
            response = client.get("/api/v1/token-vault/status", headers=header)
            assert response.status_code == 401, header
            assert response.json()["error_code"] in (
                "credential_required",
                "credential_invalid",
            )
        rotated = client.post(
            "/api/v1/token-vault/admin/projects/aigameria-ai-core/rotate",
            headers=ADMIN,
        )
        assert rotated.status_code == 200
        new_credential = rotated.json()["credential"]
        assert new_credential != old
        stale = client.get("/api/v1/token-vault/status", headers=_bearer(old))
        assert stale.status_code == 401
        assert stale.json()["error_code"] == "credential_invalid"
        ok = client.get("/api/v1/token-vault/status", headers=_bearer(new_credential))
        assert ok.status_code == 200
        vault = app.state.services.token_vault
        vault._memory["projects"]["aigameria-ai-core"]["expires_at"] = time.time() - 5
        expired = client.get("/api/v1/token-vault/status", headers=_bearer(new_credential))
        assert expired.status_code == 401
        assert expired.json()["error_code"] == "credential_expired"
        vault._memory["projects"]["aigameria-ai-core"]["expires_at"] = time.time() + 3600
        revoked = client.post(
            "/api/v1/token-vault/admin/projects/aigameria-ai-core/revoke",
            headers=ADMIN,
        )
        assert revoked.status_code == 200
        after = client.get("/api/v1/token-vault/status", headers=_bearer(new_credential))
        assert after.status_code == 401
        assert after.json()["error_code"] == "credential_revoked"


def test_tls_is_required_for_vault_routes(monkeypatch: Any) -> None:
    with _client(monkeypatch, tls=True) as client:
        created = _create_project(
            client, extra_headers={"X-Forwarded-Proto": "https"}
        )
        bearer = _bearer(created["credential"])
        plain = client.get("/api/v1/token-vault/models", headers=bearer)
        assert plain.status_code == 403
        assert plain.json()["error_code"] == "tls_required"
        forwarded = client.get(
            "/api/v1/token-vault/models",
            headers={**bearer, "X-Forwarded-Proto": "https"},
        )
        assert forwarded.status_code == 200
    with _client(monkeypatch, tls=True, base_url="https://testserver") as client:
        created = _create_project(client)
        secure = client.get(
            "/api/v1/token-vault/models", headers=_bearer(created["credential"])
        )
        assert secure.status_code == 200


def test_rate_limit_is_enforced_per_project(monkeypatch: Any) -> None:
    with _client(monkeypatch) as client:
        first = _create_project(
            client,
            "aigameria-ai-core",
            limits={"requests_per_minute": 2, "requests_per_day": 100},
        )
        second = _create_project(
            client,
            "petros",
            limits={"requests_per_minute": 1, "requests_per_day": 100},
        )
        bearer_first = _bearer(first["credential"])
        bearer_second = _bearer(second["credential"])
        payload_first = {
            "project_id": "aigameria-ai-core",
            "task": "chat",
            "input": "hello",
        }
        payload_second = {"project_id": "petros", "task": "chat", "input": "hello"}
        one = client.post(
            "/api/v1/token-vault/execute", json=payload_first, headers=bearer_first
        )
        two = client.post(
            "/api/v1/token-vault/execute", json=payload_first, headers=bearer_first
        )
        three = client.post(
            "/api/v1/token-vault/execute", json=payload_first, headers=bearer_first
        )
        assert one.status_code == 503
        assert one.json()["error_code"] == "vault_not_configured"
        assert two.status_code == 503
        assert three.status_code == 429
        assert three.json()["error_code"] == "rate_limited"
        assert three.headers.get("retry-after") == "60"
        other = client.post(
            "/api/v1/token-vault/execute", json=payload_second, headers=bearer_second
        )
        assert other.status_code == 503
        blocked = client.post(
            "/api/v1/token-vault/execute", json=payload_second, headers=bearer_second
        )
        assert blocked.status_code == 429


def test_daily_request_and_token_quotas(monkeypatch: Any) -> None:
    with _client(monkeypatch) as client:
        created = _create_project(
            client,
            "aigameria-ai-core",
            limits={"requests_per_day": 2, "requests_per_minute": 10},
        )
        bearer = _bearer(created["credential"])
        payload = {"project_id": "aigameria-ai-core", "task": "chat", "input": "hello"}
        assert (
            client.post(
                "/api/v1/token-vault/execute", json=payload, headers=bearer
            ).status_code
            == 503
        )
        assert (
            client.post(
                "/api/v1/token-vault/execute", json=payload, headers=bearer
            ).status_code
            == 503
        )
        third = client.post(
            "/api/v1/token-vault/execute", json=payload, headers=bearer
        )
        assert third.status_code == 429
        assert third.json()["error_code"] == "quota_exceeded"
    with _client(monkeypatch) as client:
        created = _create_project(
            client,
            "aigameria-ai-core",
            limits={"tokens_per_day": 15, "requests_per_minute": 10},
        )
        fake = _FakeProvider(
            NVIDIA,
            configured=True,
            usage={
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 15,
            },
        )
        _use_nvidia_fake(monkeypatch, fake)
        bearer = _bearer(created["credential"])
        payload = {"project_id": "aigameria-ai-core", "task": "chat", "input": "hello"}
        first = client.post(
            "/api/v1/token-vault/execute", json=payload, headers=bearer
        )
        assert first.status_code == 200, first.text
        assert first.json()["usage_metadata"]["total_tokens"] == 15
        blocked = client.post(
            "/api/v1/token-vault/execute", json=payload, headers=bearer
        )
        assert blocked.status_code == 429
        assert blocked.json()["error_code"] == "quota_exceeded"
        assert len(fake.calls) == 1


def test_execute_success_is_sanitized_and_never_exposes_internals(
    monkeypatch: Any,
) -> None:
    with _client(monkeypatch) as client:
        created = _create_project(client)
        fake = _FakeProvider(
            NVIDIA,
            configured=True,
            model="internal-model-secret-name",
            text="hello from the vault",
        )
        _use_nvidia_fake(monkeypatch, fake)
        bearer = _bearer(created["credential"])
        response = client.post(
            "/api/v1/token-vault/execute",
            json={
                "project_id": "aigameria-ai-core",
                "task": "chat",
                "input": "say hello",
                "generation_parameters": {"max_tokens": 64, "language": "en"},
            },
            headers=bearer,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == {"request_id", "status", "result", "usage_metadata"}
        assert body["status"] == "ok"
        assert body["request_id"].startswith("req_")
        assert body["result"]["text"] == "hello from the vault"
        assert body["usage_metadata"] == {
            "prompt_tokens": 11,
            "completion_tokens": 7,
            "reasoning_tokens": 0,
            "cached_tokens": 0,
            "total_tokens": 18,
        }
        assert len(fake.calls) == 1
        assert fake.calls[0]["prompt"] == "say hello"
        low = response.text.lower()
        assert "nvidia" not in low
        assert "deepseek" not in low
        assert "internal-model-secret-name" not in low
        assert "provider" not in low
        assert "attempts" not in low
        # after real evidence the status reports the capability as available
        status = client.get("/api/v1/token-vault/status", headers=bearer)
        assert status.status_code == 200
        status_body = status.json()
        assert status_body["status"] == "available"
        assert status_body["states"]["capabilities"]["chat"] == "available"
        assert status_body["states"]["model_availability"]["available"] >= 1
        assert "nvidia" not in status.text.lower()
        usage = client.get("/api/v1/token-vault/usage", headers=bearer)
        assert usage.status_code == 200
        usage_body = usage.json()
        assert usage_body["usage"]["requests"] == 1
        assert usage_body["usage"]["tokens"]["total_tokens"] == 18
        assert usage_body["usage"]["history"][0]["status"] == "ok"
        assert "nvidia" not in usage.text.lower()


def test_provider_failure_is_sanitized(monkeypatch: Any) -> None:
    with _client(monkeypatch) as client:
        created = _create_project(
            client, limits={"requests_per_minute": 50, "requests_per_day": 50}
        )
        fake = _FakeProvider(
            NVIDIA,
            configured=True,
            model="internal-model-secret-name",
            ok=False,
            error="HTTP 500 from nvapi-secret-upstream at 10.0.0.5",
            error_class="server_error",
            status=500,
        )
        _use_nvidia_fake(monkeypatch, fake)
        bearer = _bearer(created["credential"])
        response = client.post(
            "/api/v1/token-vault/execute",
            json={"project_id": "aigameria-ai-core", "task": "chat", "input": "fail"},
            headers=bearer,
        )
        assert response.status_code == 502, response.text
        body = response.json()
        assert body["status"] == "error"
        assert body["error_code"] == "upstream_error"
        assert body["result"] is None
        low = response.text.lower()
        assert "nvapi-secret-upstream" not in low
        assert "10.0.0.5" not in low
        assert "server_error" not in low
        assert "nvidia" not in low
        assert "internal-model-secret-name" not in low
        # the public health probe carries no diagnostics or upstream text
        health = client.get("/health")
        assert health.status_code == 200
        assert "diagnostics" not in health.json()
        assert "internal-model-secret-name" not in health.text
        assert "nvapi-secret-upstream" not in health.text


def test_idempotency_replays_and_rejects_a_conflicting_payload(
    monkeypatch: Any,
) -> None:
    with _client(monkeypatch) as client:
        created = _create_project(
            client, limits={"requests_per_minute": 50, "requests_per_day": 50}
        )
        fake = _FakeProvider(NVIDIA, configured=True)
        _use_nvidia_fake(monkeypatch, fake)
        headers = _bearer(created["credential"], **{"Idempotency-Key": "req-key-0001"})
        payload = {
            "project_id": "aigameria-ai-core",
            "task": "chat",
            "input": "once only",
        }
        first = client.post(
            "/api/v1/token-vault/execute", json=payload, headers=headers
        )
        assert first.status_code == 200, first.text
        second = client.post(
            "/api/v1/token-vault/execute", json=payload, headers=headers
        )
        assert second.status_code == 200
        assert second.json() == first.json()
        assert second.headers.get("idempotency-replayed") == "true"
        assert len(fake.calls) == 1
        conflict = client.post(
            "/api/v1/token-vault/execute",
            json={**payload, "input": "different"},
            headers=headers,
        )
        assert conflict.status_code == 409
        assert conflict.json()["error_code"] == "idempotency_conflict"
        bad = client.post(
            "/api/v1/token-vault/execute",
            json=payload,
            headers=_bearer(created["credential"], **{"Idempotency-Key": "short"}),
        )
        assert bad.status_code == 400
        assert bad.json()["error_code"] == "invalid_request"


def test_provider_key_is_encrypted_at_rest_and_rotatable(monkeypatch: Any) -> None:
    first_key = "nvapi-test-secret-value-0001"
    second_key = "nvapi-test-secret-value-0002"
    with _client(monkeypatch) as client:
        put = client.put(
            "/api/v1/token-vault/admin/providers/nvidia/key",
            json={"api_key": first_key},
            headers=ADMIN,
        )
        assert put.status_code == 200, put.text
        assert put.json()["stored"] is True
        assert put.json()["encrypted"] is True
        assert first_key not in put.text
        store = _store_json()
        assert first_key not in store
        assert "gAAAA" in store
        rotated = client.put(
            "/api/v1/token-vault/admin/providers/nvidia/key",
            json={"api_key": second_key},
            headers=ADMIN,
        )
        assert rotated.status_code == 200
        store = _store_json()
        assert first_key not in store
        assert second_key not in store
        admin_status = client.get("/api/v1/token-vault/admin/status", headers=ADMIN)
        assert admin_status.status_code == 200
        providers = {
            item["provider"]: item for item in admin_status.json()["providers"]
        }
        assert providers["nvidia"]["stored_secret"] is True
        assert providers["nvidia"]["key_source"] == "vault"
        assert providers["deepseek"]["configured"] is False
        assert first_key not in admin_status.text
        assert second_key not in admin_status.text
        # the decrypted key is the one the upstream call receives (the fake
        # provider has no env key of its own: only the Vault secret enables it)
        fake = _FakeProvider(NVIDIA, configured=False)
        _use_nvidia_fake(monkeypatch, fake)
        created = _create_project(client)
        bearer = _bearer(created["credential"])
        response = client.post(
            "/api/v1/token-vault/execute",
            json={"project_id": "aigameria-ai-core", "task": "chat", "input": "hi"},
            headers=bearer,
        )
        assert response.status_code == 200, response.text
        assert fake.calls and fake.calls[0]["key"] == second_key
        assert second_key not in response.text
        deleted = client.delete(
            "/api/v1/token-vault/admin/providers/nvidia/key", headers=ADMIN
        )
        assert deleted.status_code == 200
        assert deleted.json()["stored"] is False
        assert "gAAAA" not in _store_json()
    with _client(monkeypatch, AIGAMERIA_VAULT_MASTER_KEY="") as client:
        put = client.put(
            "/api/v1/token-vault/admin/providers/nvidia/key",
            json={"api_key": first_key},
            headers=ADMIN,
        )
        assert put.status_code == 503
        assert put.json()["error"] == "master_key_required"
        assert first_key not in put.text


def test_provider_check_is_independent_and_keyless_without_keys(
    monkeypatch: Any,
) -> None:
    with _client(monkeypatch) as client:
        deepseek = client.post(
            "/api/v1/token-vault/admin/providers/deepseek/check", headers=ADMIN
        )
        nvidia = client.post(
            "/api/v1/token-vault/admin/providers/nvidia/check", headers=ADMIN
        )
        assert deepseek.status_code == 200, deepseek.text
        assert nvidia.status_code == 200, nvidia.text
        deepseek_body = deepseek.json()
        nvidia_body = nvidia.json()
        assert deepseek_body["provider"] == "deepseek"
        assert nvidia_body["provider"] == "nvidia"
        assert deepseek_body["ok"] is False
        assert nvidia_body["ok"] is False
        assert deepseek_body["configured"] is False
        assert nvidia_body["configured"] is False
        assert deepseek_body["key_source"] == "none"
        assert nvidia_body["key_source"] == "none"
        assert deepseek_body["error_class"] == "not_configured"
        assert nvidia_body["error_class"] == "not_configured"
        unknown = client.post(
            "/api/v1/token-vault/admin/providers/other/check", headers=ADMIN
        )
        assert unknown.status_code == 404


def test_status_never_claims_availability_without_evidence(monkeypatch: Any) -> None:
    with _client(monkeypatch) as client:
        created = _create_project(client)
        bearer = _bearer(created["credential"])
        models = client.get("/api/v1/token-vault/models", headers=bearer)
        assert models.status_code == 200
        models_body = models.json()
        assert models_body["ok"] is True
        assert models_body["tasks"] == ["chat", "reasoning", "visible"]
        assert models_body["preferences"] == ["visible", "reasoning", "fast", "balanced"]
        assert "nvidia" not in models.text.lower()
        assert "deepseek" not in models.text.lower()
        status = client.get("/api/v1/token-vault/status", headers=bearer)
        assert status.status_code == 200
        body = status.json()
        assert body["status"] == "not_configured"
        assert body["states"]["provider_api"] == "not_configured"
        assert body["states"]["provider_health"] == "not_configured"
        assert body["states"]["capabilities"] == {
            "chat": "not_configured",
            "reasoning": "not_configured",
            "visible": "not_configured",
        }
        assert body["states"]["model_availability"]["available"] == 0
        assert "nvidia" not in status.text.lower()
    with _client(
        monkeypatch, AIGAMERIA_NVIDIA_API_KEY="nvapi-not-called-in-this-test"
    ) as client:
        created = _create_project(client)
        bearer = _bearer(created["credential"])
        status = client.get("/api/v1/token-vault/status", headers=bearer)
        assert status.status_code == 200
        body = status.json()
        assert body["status"] == "unverified"
        assert body["states"]["provider_api"] == "configured"
        assert body["states"]["provider_health"] == "degraded"
        assert body["states"]["capabilities"]["chat"] == "unverified"
        assert body["states"]["model_availability"]["available"] == 0
        assert "nvidia" not in status.text.lower()


def test_execute_validates_its_input_contract(monkeypatch: Any) -> None:
    with _client(monkeypatch, AIGAMERIA_VAULT_MAX_INPUT_CHARS="100") as client:
        created = _create_project(client)
        bearer = _bearer(created["credential"])
        base = {"project_id": "aigameria-ai-core", "task": "chat", "input": "hello"}
        cases = [
            ({**base, "task": "vision"}, 400, "invalid_request"),
            ({**base, "model_preferences": ["gpt-4"]}, 400, "invalid_request"),
            ({**base, "input": "   "}, 400, "invalid_request"),
            ({**base, "generation_parameters": {"max_tokens": 4}}, 400, "invalid_request"),
            ({**base, "generation_parameters": {"timeout": 9999}}, 400, "invalid_request"),
            ({**base, "input": "x" * 101}, 413, "request_too_large"),
        ]
        for payload, status_code, error_code in cases:
            response = client.post(
                "/api/v1/token-vault/execute", json=payload, headers=bearer
            )
            assert response.status_code == status_code, (payload, response.text)
            assert response.json()["error_code"] == error_code, payload
            assert response.json()["status"] == "error"
        malformed = client.post(
            "/api/v1/token-vault/execute",
            content=b"{not json",
            headers={**bearer, "Content-Type": "application/json"},
        )
        assert malformed.status_code == 400
        assert malformed.json()["error_code"] == "invalid_request"


def test_cross_project_isolation(monkeypatch: Any) -> None:
    with _client(monkeypatch) as client:
        first = _create_project(client, "aigameria-ai-core")
        second = _create_project(client, "petros")
        fake = _FakeProvider(NVIDIA, configured=True)
        _use_nvidia_fake(monkeypatch, fake)
        bearer_first = _bearer(first["credential"])
        bearer_second = _bearer(second["credential"])
        response = client.post(
            "/api/v1/token-vault/execute",
            json={
                "project_id": "aigameria-ai-core",
                "task": "chat",
                "input": "only for the first project",
            },
            headers=bearer_first,
        )
        assert response.status_code == 200, response.text
        usage_first = client.get(
            "/api/v1/token-vault/usage", headers=bearer_first
        ).json()
        usage_second = client.get(
            "/api/v1/token-vault/usage", headers=bearer_second
        ).json()
        assert usage_first["project_id"] == "aigameria-ai-core"
        assert usage_first["usage"]["requests"] == 1
        assert len(usage_first["usage"]["history"]) == 1
        assert usage_second["project_id"] == "petros"
        assert usage_second["usage"]["requests"] == 0
        assert usage_second["usage"]["history"] == []
        assert usage_second["usage"]["tokens"]["total_tokens"] == 0
        assert (
            client.get(
                "/api/v1/token-vault/usage?project_id=aigameria-ai-core",
                headers=bearer_second,
            ).status_code
            == 403
        )
        wrong = client.post(
            "/api/v1/token-vault/execute",
            json={"project_id": "petros", "task": "chat", "input": "x"},
            headers=bearer_first,
        )
        assert wrong.status_code == 403
        listed = client.get("/api/v1/token-vault/admin/projects", headers=ADMIN)
        ids = [item["project_id"] for item in listed.json()["projects"]]
        assert ids == ["aigameria-ai-core", "petros"]
        assert first["credential"] not in listed.text
        assert second["credential"] not in listed.text
        audit = client.get("/api/v1/token-vault/admin/status", headers=ADMIN).json()["audit"]
        actions = [item["action"] for item in audit]
        assert actions.count("project_created") == 2


def test_no_secret_reaches_the_logs_audit_or_public_responses(
    monkeypatch: Any, caplog: Any
) -> None:
    caplog.set_level(logging.DEBUG)
    provider_key = "nvapi-audit-secret-value-7777"
    with _client(monkeypatch) as client:
        created = _create_project(client, limits={"requests_per_minute": 50})
        credential = created["credential"]
        bearer = _bearer(credential)
        put = client.put(
            "/api/v1/token-vault/admin/providers/nvidia/key",
            json={"api_key": provider_key},
            headers=ADMIN,
        )
        assert put.status_code == 200
        fake = _FakeProvider(NVIDIA, configured=False)
        _use_nvidia_fake(monkeypatch, fake)
        response = client.post(
            "/api/v1/token-vault/execute",
            json={"project_id": "aigameria-ai-core", "task": "chat", "input": "hello"},
            headers=bearer,
        )
        assert response.status_code == 200, response.text
        assert fake.calls[0]["key"] == provider_key
        admin_status = client.get("/api/v1/token-vault/admin/status", headers=ADMIN)
        projects = client.get("/api/v1/token-vault/admin/projects", headers=ADMIN)
        usage = client.get("/api/v1/token-vault/usage", headers=bearer)
        for text in (
            response.text,
            admin_status.text,
            projects.text,
            usage.text,
        ):
            assert credential not in text
            assert provider_key not in text
            assert ADMIN_TOKEN not in text
            assert MASTER_KEY not in text
        store = _store_json()
        for secret in (credential, provider_key, ADMIN_TOKEN, MASTER_KEY):
            assert secret not in store
    app_log = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("app.")
    )
    for secret in (credential, provider_key, ADMIN_TOKEN, MASTER_KEY):
        assert secret not in app_log
