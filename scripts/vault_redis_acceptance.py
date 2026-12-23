#!/usr/bin/env python3
"""Real Redis + real HTTP acceptance harness for the Universal Free Token Vault.

Runs in CI with the redis:7-alpine service (AIGAMERIA_TEST_REDIS_URL). It
starts the real FastAPI app with uvicorn on a loopback port, drives it over
real HTTP sockets, stops the process and starts it again to prove the Vault
store, provider secret ciphertext, usage counters and daily quota live in
Redis and are not reset by a service restart.

It never calls a provider (both provider keys are empty): the execute path
returns the honest `vault_not_configured` envelope while still counting the
request quota, rate limit, usage and audit. The live NVIDIA provider gate is
tests/test_nvidia_live.py and the preview, not this harness.

Every value printed here is a fake test fixture except the facts asserted; no
secret is printed.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import redis

ADMIN_TOKEN = "vault-ci-admin-token-1"
MASTER_KEY = "vault-ci-master-key-1"
PROVIDER_KEY = "nvapi-ci-fixture-key-0001"
REDIS_URL = (
    os.environ.get("AIGAMERIA_TEST_REDIS_URL") or "redis://127.0.0.1:6379/4"
).strip()
PREFIX = "vault_ci:"
REPO_DIR = Path(__file__).resolve().parent.parent
PRINTED: List[str] = []


def say(message: str) -> None:
    PRINTED.append(message)
    print(message, flush=True)


def check(condition: bool, message: str, detail: Any = None) -> None:
    if not condition:
        say(f"[FAIL] {message}" + (f" :: {detail}" if detail is not None else ""))
        raise SystemExit(1)
    say(f"[PASS] {message}")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def app_env(port: int) -> Dict[str, str]:
    env = dict(os.environ)
    for name in ("NVIDIA_API_KEY", "DEEPSEEK_API_KEY"):
        env.pop(name, None)
    env.update(
        {
            "PYTHONPATH": str(REPO_DIR),
            "AIGAMERIA_ENVIRONMENT": "production",
            "AIGAMERIA_ADMIN_TOKEN": ADMIN_TOKEN,
            "AIGAMERIA_ADMIN_ALLOW_OPEN": "false",
            "AIGAMERIA_VAULT_MASTER_KEY": MASTER_KEY,
            "AIGAMERIA_VAULT_REQUIRE_TLS": "true",
            "AIGAMERIA_REDIS_URL": REDIS_URL,
            "AIGAMERIA_REDIS_PREFIX": PREFIX,
            "AIGAMERIA_DEEPSEEK_API_KEY": "",
            "AIGAMERIA_NVIDIA_API_KEY": "",
            "AIGAMERIA_NVIDIA_REVALIDATION_ENABLED": "false",
            "AIGAMERIA_CORS_ORIGINS": "*",
        }
    )
    return env


class Server:
    def __init__(self) -> None:
        self.port = free_port()
        self.log_path = Path(
            os.environ.get("TMPDIR", "/tmp")
        ) / f"vault-acceptance-{self.port}.log"
        self.process: Optional[subprocess.Popen[bytes]] = None

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        log = open(self.log_path, "ab")
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--log-level",
                "warning",
            ],
            cwd=str(REPO_DIR),
            env=app_env(self.port),
            stdout=log,
            stderr=log,
        )
        log.close()

    def stop(self) -> None:
        if self.process is None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=15)
        self.process = None

    def logs_tail(self, limit: int = 2500) -> str:
        try:
            return self.log_path.read_text(errors="replace")[-limit:]
        except OSError:
            return ""

    def wait_healthy(self, timeout: float = 40.0) -> Dict[str, Any]:
        deadline = time.time() + timeout
        last: Any = None
        while time.time() < deadline:
            try:
                status, body, _ = http("GET", self.base + "/health", timeout=3.0)
                last = (status, body)
                if status == 200 and isinstance(body, dict) and body.get("redis") == "ok":
                    return body
            except Exception as exc:  # noqa: BLE001 - the app is still starting
                last = str(exc)
            time.sleep(0.3)
        raise SystemExit(
            f"[FAIL] server did not become healthy with redis ok: {last}\n"
            f"{self.logs_tail()}"
        )


def http(
    method: str,
    url: str,
    *,
    payload: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 20.0,
) -> Tuple[int, Any, str]:
    data = None
    request_headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(url, data=data, headers=request_headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", "replace")
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace") if exc.fp else ""
        status = exc.code
    try:
        body = json.loads(raw) if raw else {}
    except Exception:  # noqa: BLE001
        body = raw
    return status, body, raw


def call(
    server: Server,
    method: str,
    path: str,
    *,
    payload: Optional[Dict[str, Any]] = None,
    admin: bool = False,
    bearer: Optional[str] = None,
    idempotency: Optional[str] = None,
    tls_header: bool = True,
    extra: Optional[Dict[str, str]] = None,
) -> Tuple[int, Any, str]:
    headers: Dict[str, str] = {}
    if tls_header:
        headers["X-Forwarded-Proto"] = "https"
    if admin:
        headers["X-Admin-Token"] = ADMIN_TOKEN
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    if idempotency:
        headers["Idempotency-Key"] = idempotency
    if extra:
        headers.update(extra)
    return http(method, server.base + path, payload=payload, headers=headers, timeout=30.0)


def admin_call(server: Server, method: str, path: str, payload: Optional[Dict[str, Any]] = None) -> Tuple[int, Any, str]:
    return call(server, method, path, payload=payload, admin=True)


def create_project(server: Server, body: Dict[str, Any]) -> Dict[str, Any]:
    status, parsed, raw = admin_call(server, "POST", "/api/v1/token-vault/admin/projects", body)
    check(status == 201, f"admin issues credential for {body['project_id']}", (status, raw[:200]))
    return parsed


def execute(server: Server, credential: str, project_id: str, prompt: str = "hello") -> Tuple[int, Any, str]:
    return call(
        server,
        "POST",
        "/api/v1/token-vault/execute",
        payload={"project_id": project_id, "task": "chat", "input": prompt},
        bearer=credential,
    )


def redis_keys_and_ttl() -> Dict[str, int]:
    client = redis.Redis.from_url(REDIS_URL, decode_responses=True, socket_timeout=5)
    store_key = PREFIX + "token_vault:store"
    ttl = int(client.ttl(store_key))
    keys = sorted(client.scan_iter(match=PREFIX + "*"))
    return {"store_ttl": ttl, "key_count": len(keys), "rate_keys": sum(1 for k in keys if ":token_vault:rate:" in k), "keys": keys}  # type: ignore[dict-item]


def flush_prefix() -> None:
    client = redis.Redis.from_url(REDIS_URL, decode_responses=True, socket_timeout=5)
    for key in client.scan_iter(match=PREFIX + "*"):
        client.delete(key)


def main() -> int:
    client = redis.Redis.from_url(REDIS_URL, decode_responses=True, socket_timeout=5)
    try:
        client.ping()
    except Exception as exc:  # noqa: BLE001
        say(f"[FAIL] Redis is not reachable at the test URL: {exc}")
        return 1
    flush_prefix()
    check(True, "real Redis answers PING at the test URL")

    server = Server()
    created_at: Dict[str, float] = {}
    credentials: Dict[str, str] = {}
    try:
        server.start()
        health = server.wait_healthy()
        check(
            health.get("redis") == "ok" and health.get("status") == "ok",
            "real uvicorn process is healthy over HTTP with redis ok",
            health.get("redis"),
        )

        # TLS gate and admin gate over real HTTP.
        status, body, _ = call(server, "GET", "/api/v1/token-vault/models", tls_header=False)
        check(
            status == 403 and body.get("error_code") == "tls_required",
            "https is required on the Vault public API (plain http -> 403 tls_required)",
            (status, body),
        )
        status, body, _ = http("GET", server.base + "/api/v1/token-vault/admin/status")
        check(
            status == 401 and body.get("detail") == "admin token required",
            "admin API refuses a request without X-Admin-Token (401)",
            (status, body),
        )
        status, body, _ = call(
            server,
            "GET",
            "/api/v1/token-vault/admin/status",
            extra={"X-Admin-Token": "wrong-admin-value"},
        )
        check(status == 403, "admin API refuses a wrong X-Admin-Token (403)", (status, body))

        # Projects: quota, code-studio and expiry.
        quota = create_project(
            server,
            {
                "project_id": "quota-ci",
                "name": "Quota CI",
                "limits": {"requests_per_day": 2, "requests_per_minute": 10},
            },
        )
        code_studio = create_project(
            server,
            {
                "project_id": "code-studio-ci",
                "name": "Code Studio CI",
                "scopes": ["execute", "models", "status", "usage"],
                "limits": {"requests_per_minute": 3, "requests_per_day": 50},
            },
        )
        expiry = create_project(
            server, {"project_id": "expiry-ci", "name": "Expiry CI", "ttl_s": 60}
        )
        credentials = {
            "quota-ci": quota["credential"],
            "code-studio-ci": code_studio["credential"],
            "expiry-ci": expiry["credential"],
        }
        created_at["expiry-ci"] = time.time()
        store_text = client.get(PREFIX + "token_vault:store") or ""
        check(
            all(value not in store_text for value in credentials.values()),
            "issued credentials are not stored raw in Redis (hashed at rest)",
        )

        # Daily quota: two requests are counted, the third is quota_exceeded.
        first = execute(server, credentials["quota-ci"], "quota-ci")
        second = execute(server, credentials["quota-ci"], "quota-ci")
        third = execute(server, credentials["quota-ci"], "quota-ci")
        check(
            first[0] == 503
            and first[1].get("error_code") == "vault_not_configured"
            and first[1].get("status") == "error",
            "execute with no provider key answers the sanitized 503 vault_not_configured",
            first[1],
        )
        check(second[0] == 503, "second request is counted inside the daily quota", second[0])
        check(
            third[0] == 429 and third[1].get("error_code") == "quota_exceeded",
            "third request hits the daily quota (429 quota_exceeded)",
            (third[0], third[1]),
        )

        # Rate limit: three in the minute pass, the fourth is rate_limited.
        for index in range(3):
            status, body, _ = execute(
                server, credentials["code-studio-ci"], "code-studio-ci", f"call {index}"
            )
            check(status == 503, f"rate-limit request {index + 1}/3 is admitted and counted", status)
        limited = execute(server, credentials["code-studio-ci"], "code-studio-ci", "call 4")
        check(
            limited[0] == 429 and limited[1].get("error_code") == "rate_limited",
            "fourth request in the same minute is rate-limited (429 rate_limited)",
            (limited[0], limited[1]),
        )

        status, usage, _ = call(
            server, "GET", "/api/v1/token-vault/usage", bearer=credentials["code-studio-ci"]
        )
        check(
            status == 200
            and usage["usage"]["requests"] == 3
            and usage["usage"]["today"]["requests"] == 3
            and usage["usage"]["errors"] == 3
            and len(usage["usage"]["history"]) == 3,
            "usage endpoint reports exactly the three counted requests",
            usage.get("usage", {}),
        )

        # Encrypted provider secret stored in Redis.
        status, body, raw = admin_call(
            server,
            "PUT",
            "/api/v1/token-vault/admin/providers/nvidia/key",
            {"api_key": PROVIDER_KEY},
        )
        check(
            status == 200 and body.get("stored") is True and PROVIDER_KEY not in raw,
            "provider key is stored through the admin API without echoing it",
            (status, raw[:200]),
        )
        store_text = client.get(PREFIX + "token_vault:store") or ""
        check(
            PROVIDER_KEY not in store_text and "gAAAA" in store_text,
            "provider key is Fernet ciphertext in Redis, never plaintext",
        )

        keys_before = redis_keys_and_ttl()
        check(
            keys_before["store_ttl"] == -1 and keys_before["rate_keys"] >= 1,
            "Vault store has no expiry (ttl -1) and the rate-limit keys are in Redis",
            {k: v for k, v in keys_before.items() if k != "keys"},
        )

        # Restart the real service process.
        server.stop()
        server.start()
        health = server.wait_healthy()
        check(
            health.get("redis") == "ok",
            "service restarted and reconnected to the same real Redis",
        )

        # Persistence after the restart.
        status, body, _ = call(
            server, "GET", "/api/v1/token-vault/status", bearer=credentials["code-studio-ci"]
        )
        check(
            status == 200 and body.get("project", {}).get("project_id") == "code-studio-ci",
            "credential issued before the restart still authenticates after it",
            (status, body),
        )
        status, usage, _ = call(
            server, "GET", "/api/v1/token-vault/usage", bearer=credentials["code-studio-ci"]
        )
        check(
            status == 200
            and usage["usage"]["requests"] == 3
            and usage["usage"]["today"]["requests"] == 3,
            "usage counters survive the restart (3 requests, not reset)",
            usage.get("usage", {}),
        )
        after_restart = execute(server, credentials["quota-ci"], "quota-ci")
        check(
            after_restart[0] == 429 and after_restart[1].get("error_code") == "quota_exceeded",
            "daily quota is still exhausted after the restart (not reset)",
            (after_restart[0], after_restart[1]),
        )
        status, admin_status, admin_raw = admin_call(
            server, "GET", "/api/v1/token-vault/admin/status"
        )
        providers = {item["provider"]: item for item in admin_status.get("providers", [])}
        check(
            status == 200
            and admin_status.get("store_persistence") == "redis"
            and providers.get("nvidia", {}).get("stored_secret") is True
            and providers.get("nvidia", {}).get("key_source") == "vault"
            and PROVIDER_KEY not in admin_raw,
            "encrypted provider secret, store persistence and audit survive the restart",
            providers.get("nvidia"),
        )
        actions = [item.get("action") for item in admin_status.get("audit", [])]
        check(
            actions.count("project_created") == 3 and "provider_key_set" in actions,
            "Admin audit trail persisted across the restart",
            actions,
        )

        # Rotation: the old credential dies at once, the new one inherits usage.
        status, rotated, raw = admin_call(
            server, "POST", "/api/v1/token-vault/admin/projects/code-studio-ci/rotate"
        )
        check(
            status == 200 and rotated.get("credential") and rotated["credential"] != credentials["code-studio-ci"],
            "project credential rotation issues a new credential once",
            status,
        )
        new_credential = rotated["credential"]
        old_status = call(server, "GET", "/api/v1/token-vault/status", bearer=credentials["code-studio-ci"])
        check(
            old_status[0] == 401 and old_status[1].get("error_code") == "credential_invalid",
            "the rotated-away credential is rejected at once (401 credential_invalid)",
            old_status[1],
        )
        new_status = call(server, "GET", "/api/v1/token-vault/usage", bearer=new_credential)
        check(
            new_status[0] == 200 and new_status[1]["usage"]["requests"] == 3,
            "the rotated credential keeps the same project usage (3 requests)",
            new_status[1].get("usage", {}).get("requests"),
        )

        # Revocation.
        status, revoked, _ = admin_call(
            server, "POST", "/api/v1/token-vault/admin/projects/quota-ci/revoke"
        )
        check(status == 200 and revoked.get("status") == "revoked", "project quota-ci is revoked")
        revoked_call = call(server, "GET", "/api/v1/token-vault/status", bearer=credentials["quota-ci"])
        check(
            revoked_call[0] == 401 and revoked_call[1].get("error_code") == "credential_revoked",
            "a revoked credential answers 401 credential_revoked",
            revoked_call[1],
        )

        # Expiry: the project was created with ttl_s=60.
        remaining = 63.0 - (time.time() - created_at["expiry-ci"])
        if remaining > 0:
            say(f"[INFO] waiting {remaining:.0f}s for the 60s credential to expire")
            time.sleep(remaining)
        expired = call(server, "GET", "/api/v1/token-vault/status", bearer=credentials["expiry-ci"])
        check(
            expired[0] == 401 and expired[1].get("error_code") == "credential_expired",
            "a credential past its expires_at answers 401 credential_expired",
            expired[1],
        )

        keys_after = redis_keys_and_ttl()
        check(
            keys_after["store_ttl"] == -1 and keys_after["key_count"] >= keys_before["key_count"],
            "the Vault store stayed in Redis without expiry through the whole run",
            {k: v for k, v in keys_after.items() if k != "keys"},
        )

        printed = "\n".join(PRINTED)
        for secret in list(credentials.values()) + [new_credential, PROVIDER_KEY, ADMIN_TOKEN, MASTER_KEY]:
            check(secret not in printed, "no secret value appears in the harness output")
        say("[PASS] real Redis + real HTTP acceptance finished cleanly")
        return 0
    finally:
        server.stop()
        for key in client.scan_iter(match=PREFIX + "*"):
            client.delete(key)


if __name__ == "__main__":
    raise SystemExit(main())
