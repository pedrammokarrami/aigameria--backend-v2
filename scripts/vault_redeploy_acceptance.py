#!/usr/bin/env python3
"""Container recreation / redeploy persistence acceptance with a real external Redis.

Builds the production Docker image from this repository, starts a separate
redis:7-alpine container on a Docker network, runs the app container against
that external Redis, drives the Vault over real HTTP, then destroys the app
container and starts a brand-new one from the same image (a redeploy) and
proves the Vault store, encrypted provider ciphertext, usage counters, daily
quota and audit all survive in the external Redis.

No provider is called: both provider keys are empty, so execute returns the
honest `vault_not_configured` envelope while still consuming quota and rate
limits. The provider key stored through the admin API is an explicit test
fixture value, not a provider credential and never used for a call. Must run
where the docker CLI is available (GitHub Actions ubuntu-latest).
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_DIR = Path(__file__).resolve().parent.parent
IMAGE = "aigameria-vault-redeploy:local"
NETWORK = "vault-redeploy-net"
REDIS_CONTAINER = "vault-redeploy-redis"
REDIS_DB = 3
PREFIX = "vault_redeploy:"
FIXTURE_PROVIDER_KEY = "fixture-not-a-provider-key-0001"
PRINTED: List[str] = []
SECRET_VALUES: List[str] = []
REPORT: Dict[str, Any] = {
    "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    "gates": {},
}


class GateFailure(Exception):
    pass


def say(message: str) -> None:
    PRINTED.append(message)
    print(message, flush=True)


def trim(value: Any, limit: int = 200) -> str:
    return str(value or "")[:limit]


def require(condition: bool, message: str, detail: Any = None) -> None:
    if not condition:
        say(f"[FAIL] {message}" + (f" :: {detail}" if detail is not None else ""))
        raise GateFailure(message)
    say(f"[PASS] {message}")


def record_gate(name: str, status: str, data: Dict[str, Any]) -> None:
    REPORT["gates"][name] = {"status": status, **data}
    say(f"[GATE] {name}: {status}")


def run(command: List[str], *, check: bool = True, timeout: float = 900.0) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        command, cwd=str(REPO_DIR), capture_output=True, text=True, timeout=timeout
    )
    if check and completed.returncode != 0:
        raise RuntimeError(
            f"command failed ({completed.returncode}): {' '.join(command[:3])} :: "
            f"{trim(completed.stderr or completed.stdout, 400)}"
        )
    return completed


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def http(
    method: str,
    url: str,
    *,
    payload: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 30.0,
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
    base: str,
    method: str,
    path: str,
    *,
    payload: Optional[Dict[str, Any]] = None,
    admin: Optional[str] = None,
    bearer: Optional[str] = None,
) -> Tuple[int, Any, str]:
    headers: Dict[str, str] = {"X-Forwarded-Proto": "https"}
    if admin:
        headers["X-Admin-Token"] = admin
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    return http(method, base + path, payload=payload, headers=headers, timeout=40.0)


class AppContainer:
    def __init__(self, name: str, port: int, env: Dict[str, str]) -> None:
        self.name = name
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self.env = env

    def start(self) -> str:
        command = [
            "docker",
            "run",
            "-d",
            "--name",
            self.name,
            "--network",
            NETWORK,
            "-p",
            f"127.0.0.1:{self.port}:8080",
            "-e",
            "PORT=8080",
        ]
        for key, value in self.env.items():
            command.extend(["-e", f"{key}={value}"])
        command.append(IMAGE)
        container_id = run(command).stdout.strip()
        deadline = time.time() + 90
        last: Any = None
        while time.time() < deadline:
            try:
                status, body, _ = http("GET", self.base + "/health", timeout=4.0)
                last = (status, body)
                if status == 200 and isinstance(body, dict) and body.get("redis") == "ok":
                    return container_id
            except Exception as exc:  # noqa: BLE001 - the container is still starting
                last = str(exc)
            time.sleep(0.5)
        raise RuntimeError(f"app container {self.name} did not become healthy: {last}\n{self.logs()}")

    def logs(self) -> str:
        completed = run(["docker", "logs", self.name], check=False)
        return (completed.stdout or "") + (completed.stderr or "")

    def remove(self) -> None:
        run(["docker", "rm", "-f", self.name], check=False)


def redis_cli(*args: str) -> str:
    return run(
        ["docker", "exec", REDIS_CONTAINER, "redis-cli", "-n", str(REDIS_DB), *args]
    ).stdout.strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", default="")
    args = parser.parse_args()
    admin_token = "redeploy-admin-" + secrets.token_urlsafe(18)
    master_key = "redeploy-master-" + secrets.token_urlsafe(18)
    SECRET_VALUES.extend([admin_token, master_key, FIXTURE_PROVIDER_KEY])
    app1: Optional[AppContainer] = None
    app2: Optional[AppContainer] = None
    started = time.time()
    try:
        say("[INFO] building the production Docker image")
        run(["docker", "build", "-t", IMAGE, "."], timeout=1800)
        say("[PASS] production image built from Dockerfile")
        run(["docker", "network", "create", NETWORK], check=False)
        run(["docker", "rm", "-f", REDIS_CONTAINER], check=False)
        run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                REDIS_CONTAINER,
                "--network",
                NETWORK,
                "--network-alias",
                "redis",
                "redis:7-alpine",
                "redis-server",
                "--appendonly",
                "yes",
            ]
        )
        for _ in range(30):
            if redis_cli("PING") == "PONG":
                break
            time.sleep(0.3)
        require(redis_cli("PING") == "PONG", "external redis:7-alpine container answers PING")

        base_env = {
            "AIGAMERIA_ENVIRONMENT": "production",
            "AIGAMERIA_ADMIN_TOKEN": admin_token,
            "AIGAMERIA_ADMIN_ALLOW_OPEN": "false",
            "AIGAMERIA_VAULT_MASTER_KEY": master_key,
            "AIGAMERIA_VAULT_REQUIRE_TLS": "true",
            "AIGAMERIA_REDIS_URL": "redis://redis:6379/3",
            "AIGAMERIA_REDIS_PREFIX": PREFIX,
            "AIGAMERIA_DEEPSEEK_API_KEY": "",
            "AIGAMERIA_NVIDIA_API_KEY": "",
            "AIGAMERIA_NVIDIA_REVALIDATION_ENABLED": "false",
            "AIGAMERIA_CORS_ORIGINS": "*",
        }
        port1 = free_port()
        app1 = AppContainer("vault-redeploy-app-1", port1, base_env)
        container1 = app1.start()
        say(f"[PASS] app container #1 started and healthy against the external Redis (id {container1[:12]})")

        status, admin_status, _ = call(app1.base, "GET", "/api/v1/token-vault/admin/status", admin=admin_token)
        require(
            status == 200
            and admin_status.get("store_persistence") == "redis"
            and admin_status.get("store_redis_scope") == "external",
            "the app container uses the external Redis as its Vault store",
            {
                "store_persistence": admin_status.get("store_persistence"),
                "store_redis_scope": admin_status.get("store_redis_scope"),
            },
        )
        bundled = run(
            [
                "docker",
                "exec",
                app1.name,
                "sh",
                "-c",
                "test -f /app/redis-data/redis.pid && echo yes || echo no",
            ]
        ).stdout.strip()
        require(
            bundled == "no",
            "the app container did not start its bundled loopback Redis (external Redis is in use)",
            bundled,
        )

        stamp = time.strftime("%H%M%S", time.gmtime()) + "-" + secrets.token_hex(2)
        quota_pid = f"redeploy-{stamp}-quota"
        ops_pid = f"redeploy-{stamp}-ops"
        credentials: Dict[str, str] = {}
        for pid, extra in (
            (quota_pid, {"limits": {"requests_per_day": 2, "requests_per_minute": 10}, "ttl_s": 1800}),
            (ops_pid, {"limits": {"requests_per_minute": 3, "requests_per_day": 50}, "ttl_s": 1800}),
        ):
            payload = {
                "project_id": pid,
                "name": "redeploy acceptance",
                "scopes": ["execute", "status", "usage"],
            }
            payload.update(extra)
            st, body, _ = call(app1.base, "POST", "/api/v1/token-vault/admin/projects", payload=payload, admin=admin_token)
            require(st == 201 and body.get("credential"), f"container #1 issues a credential for {pid}", st)
            credentials[pid] = body["credential"]
            SECRET_VALUES.append(body["credential"])

        def execute(base: str, cred: str, pid: str, prompt: str = "redeploy probe") -> Tuple[int, Any, str]:
            return call(
                base,
                "POST",
                "/api/v1/token-vault/execute",
                payload={"project_id": pid, "task": "chat", "input": prompt},
                bearer=cred,
            )

        first = execute(app1.base, credentials[quota_pid], quota_pid)
        second = execute(app1.base, credentials[quota_pid], quota_pid)
        third = execute(app1.base, credentials[quota_pid], quota_pid)
        require(
            first[0] == 503
            and isinstance(first[1], dict)
            and first[1].get("error_code") == "vault_not_configured"
            and second[0] == 503
            and third[0] == 429
            and isinstance(third[1], dict)
            and third[1].get("error_code") == "quota_exceeded",
            "container #1: daily quota counts two requests and refuses the third (429 quota_exceeded)",
            (first[0], second[0], third[0]),
        )
        for index in range(3):
            admitted = execute(app1.base, credentials[ops_pid], ops_pid, f"rate probe {index}")
            require(admitted[0] == 503, f"container #1: rate-limit request {index + 1}/3 counted", admitted[0])
        limited = execute(app1.base, credentials[ops_pid], ops_pid, "rate probe 4")
        require(
            limited[0] == 429
            and isinstance(limited[1], dict)
            and limited[1].get("error_code") == "rate_limited",
            "container #1: fourth request in the minute is 429 rate_limited",
            limited[0],
        )
        st_put, put_body, _ = call(
            app1.base,
            "PUT",
            "/api/v1/token-vault/admin/providers/nvidia/key",
            payload={"api_key": FIXTURE_PROVIDER_KEY},
            admin=admin_token,
        )
        require(
            st_put == 200 and put_body.get("stored") is True,
            "container #1 stores the fixture provider secret through the admin API",
            st_put,
        )

        store_key = PREFIX + "token_vault:store"
        raw_store = redis_cli("--raw", "GET", store_key)
        require(
            raw_store
            and FIXTURE_PROVIDER_KEY not in raw_store
            and "gAAAA" in raw_store
            and all(cred not in raw_store for cred in credentials.values()),
            "external Redis holds the provider key as Fernet ciphertext and no raw project credential",
        )
        require(
            redis_cli("TTL", store_key) == "-1",
            "the Vault store in the external Redis has no expiry (TTL -1)",
            redis_cli("TTL", store_key),
        )
        logs1 = app1.logs()
        require(
            all(secret not in logs1 for secret in SECRET_VALUES),
            "container #1 logs hold no admin token, master key, credential or fixture key",
        )

        # Redeploy: destroy the container and start a brand-new one from the image.
        app1.remove()
        say("[INFO] container #1 removed; starting a brand-new container from the same image")
        port2 = free_port()
        app2 = AppContainer("vault-redeploy-app-2", port2, base_env)
        container2 = app2.start()
        require(
            container2 != container1,
            "a new app container was created from the same image (redeploy)",
            {"first": container1[:12], "second": container2[:12]},
        )

        st, status_body, _ = call(app2.base, "GET", "/api/v1/token-vault/status", bearer=credentials[ops_pid])
        require(
            st == 200
            and isinstance(status_body, dict)
            and status_body.get("project", {}).get("project_id") == ops_pid,
            "the credential issued by the replaced container still authenticates in the new container",
            st,
        )
        st, usage_body, _ = call(app2.base, "GET", "/api/v1/token-vault/usage", bearer=credentials[ops_pid])
        require(
            st == 200
            and isinstance(usage_body, dict)
            and usage_body.get("usage", {}).get("requests") == 3,
            "usage counters survive the container recreation (3 requests, not reset)",
            usage_body.get("usage", {}).get("requests") if isinstance(usage_body, dict) else None,
        )
        after = execute(app2.base, credentials[quota_pid], quota_pid)
        require(
            after[0] == 429
            and isinstance(after[1], dict)
            and after[1].get("error_code") == "quota_exceeded",
            "the daily quota is still exhausted in the new container (not reset)",
            after[0],
        )
        st, admin_status2, admin_raw2 = call(
            app2.base, "GET", "/api/v1/token-vault/admin/status", admin=admin_token
        )
        providers = {
            item.get("provider"): item
            for item in admin_status2.get("providers", [])
            if isinstance(item, dict)
        }
        require(
            st == 200
            and admin_status2.get("store_persistence") == "redis"
            and admin_status2.get("store_redis_scope") == "external"
            and providers.get("nvidia", {}).get("stored_secret") is True
            and providers.get("nvidia", {}).get("key_source") == "vault"
            and FIXTURE_PROVIDER_KEY not in admin_raw2,
            "the encrypted provider secret survives the redeploy and stays vault-sourced",
            providers.get("nvidia"),
        )
        actions = [item.get("action") for item in admin_status2.get("audit", [])]
        require(
            actions.count("project_created") == 2 and "provider_key_set" in actions,
            "the admin audit trail survives the redeploy",
            actions,
        )
        raw_store2 = redis_cli("--raw", "GET", store_key)
        require(
            FIXTURE_PROVIDER_KEY not in raw_store2
            and all(cred not in raw_store2 for cred in credentials.values())
            and redis_cli("TTL", store_key) == "-1",
            "after the redeploy the external Redis still holds no raw secret and the store has TTL -1",
        )
        logs2 = app2.logs()
        require(
            all(secret not in logs2 for secret in SECRET_VALUES),
            "the redeployed container's logs hold no secret",
        )
        record_gate(
            "container_recreation_redeploy_external_redis",
            "PASS",
            {
                "image": IMAGE,
                "redis": "redis:7-alpine (external container)",
                "first_container": container1[:12],
                "second_container": container2[:12],
                "store_ttl": -1,
                "store_redis_scope": "external",
                "elapsed_s": int(time.time() - started),
            },
        )
    except Exception as exc:  # noqa: BLE001 - report the failure as the gate result
        say(f"[FAIL] {trim(str(exc), 400)}")
        record_gate(
            "container_recreation_redeploy_external_redis",
            "FAIL",
            {"failure": trim(str(exc), 300), "elapsed_s": int(time.time() - started)},
        )
    finally:
        for container in (app1, app2):
            if container is not None:
                container.remove()
        run(["docker", "rm", "-f", REDIS_CONTAINER], check=False)
        run(["docker", "network", "rm", NETWORK], check=False)
        run(["docker", "rmi", "-f", IMAGE], check=False)

    values = [value for value in SECRET_VALUES if value]
    blob = json.dumps(REPORT) + "\n" + "\n".join(PRINTED)
    leaked = [value for value in values if value in blob]
    REPORT["secrets"] = {"checked": len(values), "leaked": len(leaked)}
    if leaked:
        say(f"[FAIL] {len(leaked)} secret value(s) appeared in the report or printed output")
        REPORT["gates"]["no_secret_leak"] = {"status": "FAIL"}
    else:
        say(f"[PASS] none of the {len(values)} secret values appears in the report or printed output")
        REPORT["gates"]["no_secret_leak"] = {"status": "PASS"}
    if args.report:
        path = Path(args.report)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(REPORT, indent=2) + "\n", encoding="utf-8")
        say(f"[REPORT] written to {args.report}")
    statuses = [gate.get("status") for gate in REPORT["gates"].values()]
    say(f"[SUMMARY] gates: {json.dumps({name: gate.get('status') for name, gate in REPORT['gates'].items()})}")
    return 1 if "FAIL" in statuses else 0


if __name__ == "__main__":
    raise SystemExit(main())
