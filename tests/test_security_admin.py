"""Admin gate security regression tests: real HTTP through the FastAPI app.

Every Free Tokens admin endpoint must fail closed in production when
AIGAMERIA_ADMIN_TOKEN is not configured, accept only the matching
X-Admin-Token header, and never echo the token in logs or responses.
No network is called (both provider keys are empty, Redis points at a closed
port and falls back to memory).
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Any, Iterator

from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app

ADMIN_TOKEN = "admin-secret-test-value-9f2c"

ADMIN_GET = (
    "/api/v1/free-tokens",
    "/api/v1/free-tokens/models",
    "/api/v1/free-tokens/email",
    "/health/nvidia",
)
ADMIN_POST = (
    "/api/v1/free-tokens/run",
    "/api/v1/free-tokens/check",
    "/api/v1/free-tokens/revalidate",
    "/api/v1/free-tokens/verify",
)


@contextmanager
def _client(monkeypatch: Any, **env: str) -> Iterator[TestClient]:
    values = {
        "AIGAMERIA_ENVIRONMENT": "production",
        "AIGAMERIA_ADMIN_TOKEN": ADMIN_TOKEN,
        "AIGAMERIA_ADMIN_ALLOW_OPEN": "false",
        "AIGAMERIA_DEEPSEEK_API_KEY": "",
        "AIGAMERIA_NVIDIA_API_KEY": "",
        "AIGAMERIA_REDIS_URL": "redis://127.0.0.1:1/3",
        "AIGAMERIA_CORS_ORIGINS": "*",
    }
    values.update(env)
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    get_settings.cache_clear()
    try:
        with TestClient(app) as client:
            yield client
    finally:
        get_settings.cache_clear()


def _request(client: TestClient, path: str, headers: dict[str, str] | None = None) -> Any:
    if path.endswith("/run"):
        return client.post(path, json={"prompt": "hi"}, headers=headers)
    return client.post(path, headers=headers)


def test_every_admin_endpoint_requires_the_matching_token(monkeypatch: Any, caplog: Any) -> None:
    caplog.set_level(logging.DEBUG)
    seen_texts: list[str] = []
    with _client(monkeypatch) as client:
        for path in ADMIN_GET:
            missing = client.get(path)
            wrong = client.get(path, headers={"X-Admin-Token": "wrong-value"})
            allowed = client.get(path, headers={"X-Admin-Token": ADMIN_TOKEN})
            assert missing.status_code == 401, path
            assert wrong.status_code == 403, path
            assert allowed.status_code == 200, (path, allowed.text)
            seen_texts.extend([missing.text, wrong.text, allowed.text])
        for path in ADMIN_POST:
            missing = _request(client, path, None)
            wrong = _request(client, path, {"X-Admin-Token": "wrong-value"})
            allowed = _request(client, path, {"X-Admin-Token": ADMIN_TOKEN})
            assert missing.status_code == 401, path
            assert wrong.status_code == 403, path
            assert allowed.status_code == 200, (path, allowed.text)
            seen_texts.extend([missing.text, wrong.text, allowed.text])
        # the public endpoints stay open without any admin token
        assert client.get("/health").status_code == 200
        assert client.get("/free-tokens").status_code == 200
        assert client.get("/").status_code == 200
    # the admin token value never appears in a response or in the log
    joined = "\n".join(seen_texts)
    assert ADMIN_TOKEN not in joined
    assert ADMIN_TOKEN not in caplog.text
    assert "X-Admin-Token" not in joined


def test_production_without_an_admin_token_fails_closed(monkeypatch: Any) -> None:
    with _client(monkeypatch, AIGAMERIA_ADMIN_TOKEN="") as client:
        for path in ADMIN_GET:
            response = client.get(path)
            assert response.status_code == 401, path
            assert response.json()["detail"] == "admin token is not configured"
            # a header value cannot unlock an unconfigured production gate
            assert client.get(path, headers={"X-Admin-Token": ADMIN_TOKEN}).status_code == 401
        for path in ADMIN_POST:
            assert _request(client, path, None).status_code == 401, path
            assert (
                _request(client, path, {"X-Admin-Token": ADMIN_TOKEN}).status_code == 401
            ), path
        assert client.get("/health").status_code == 200


def test_production_opt_in_flag_alone_does_not_open_the_admin_api(monkeypatch: Any) -> None:
    with _client(
        monkeypatch,
        AIGAMERIA_ADMIN_TOKEN="",
        AIGAMERIA_ADMIN_ALLOW_OPEN="true",
    ) as client:
        assert client.get("/api/v1/free-tokens").status_code == 401
        assert client.post("/api/v1/free-tokens/check").status_code == 401


def test_development_opt_in_opens_the_admin_api(monkeypatch: Any) -> None:
    with _client(
        monkeypatch,
        AIGAMERIA_ENVIRONMENT="development",
        AIGAMERIA_ADMIN_TOKEN="",
        AIGAMERIA_ADMIN_ALLOW_OPEN="true",
    ) as client:
        snapshot = client.get("/api/v1/free-tokens")
        assert snapshot.status_code == 200
        assert snapshot.json()["ok"] is True
        assert client.get("/api/v1/free-tokens/models").status_code == 200
        assert client.get("/api/v1/free-tokens/email").status_code == 200
        assert client.get("/health/nvidia").status_code == 200
        assert client.post("/api/v1/free-tokens/check").status_code == 200
        assert client.post("/api/v1/free-tokens/revalidate").status_code == 200
        assert client.post("/api/v1/free-tokens/verify").status_code == 200
        run = client.post("/api/v1/free-tokens/run", json={"prompt": "hi"})
        assert run.status_code == 200
        assert run.json()["ok"] is False  # no provider key: not_configured, no network


def test_development_without_the_opt_in_still_fails_closed(monkeypatch: Any) -> None:
    with _client(
        monkeypatch,
        AIGAMERIA_ENVIRONMENT="development",
        AIGAMERIA_ADMIN_TOKEN="",
        AIGAMERIA_ADMIN_ALLOW_OPEN="false",
    ) as client:
        assert client.get("/api/v1/free-tokens").status_code == 401
        assert client.post("/api/v1/free-tokens/check").status_code == 401


def test_no_alternative_path_bypasses_the_admin_gate(monkeypatch: Any, caplog: Any) -> None:
    caplog.set_level(logging.DEBUG)
    with _client(monkeypatch) as client:
        # a trailing slash redirect lands on the guarded route
        slashed = client.post("/api/v1/free-tokens/check/", follow_redirects=True)
        assert slashed.status_code == 401
        # query params, other headers and the provider key header are not auth
        assert client.get(
            f"/api/v1/free-tokens?admin_token={ADMIN_TOKEN}"
        ).status_code == 401
        assert client.get(
            "/api/v1/free-tokens",
            headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
        ).status_code == 401
        assert client.get(
            "/api/v1/free-tokens",
            headers={"X-Provider-Key": ADMIN_TOKEN},
        ).status_code == 401
        assert client.post(
            "/api/v1/free-tokens/check",
            headers={"X-Provider-Key": ADMIN_TOKEN},
        ).status_code == 401
        # the wrong method cannot run the admin operation
        assert client.get("/api/v1/free-tokens/run").status_code == 405
        # the exact header still works
        assert client.get(
            "/api/v1/free-tokens",
            headers={"X-Admin-Token": ADMIN_TOKEN},
        ).status_code == 200
    # the application itself never logs the token (the test client logs its own
    # request URL, which is the query in the line above, not the app log)
    app_log = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("app.")
    )
    assert ADMIN_TOKEN not in app_log


def test_health_reports_fail_closed_free_tokens_without_a_token(monkeypatch: Any) -> None:
    with _client(monkeypatch, AIGAMERIA_ADMIN_TOKEN="") as client:
        response = client.get("/health")
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "ok"
        assert body["redis"] == "unavailable"  # memory fallback, no real Redis
        sources = body["free_tokens"]["sources"]
        assert [source["provider"] for source in sources] == ["deepseek", "nvidia"]
        assert all(source["configured"] is False for source in sources)
        assert "api_key" not in response.text.lower()
