#!/usr/bin/env python3
"""Live acceptance for the AIGAMERIA Universal Free Token Vault.

Two repeatable modes, both over real HTTP with real provider credentials and
no mocked provider:

* ``--mode local`` (CI, ephemeral): starts the real FastAPI app with uvicorn
  against the real Redis service and the provider keys present in the
  environment, then runs:
    - NVIDIA independent admin check (real GET /v1/models)
    - NVIDIA live discovery + one real call per one of the 7 registered
      models (POST /api/v1/free-tokens/verify): each model's status, latency,
      exact usage, finish reason, error class and error text is recorded;
    - DeepSeek independent admin check (models + balance) and one real
      DeepSeek completion through POST /api/v1/free-tokens/run, independent of
      NVIDIA;
    - the real Code Studio consumer code (server/agents/llm.js) -> the live
      Vault -> the real provider, with NO provider key in the consumer process.
  Without a provider key the matching gate is SKIPPED, never PASS.

* ``--mode preview`` (deployed preview): requires the admin token in the env
  var named by ``--admin-token-env``; refuses to issue a real credential until
  the preview reports a persisted Redis store with an external scope; then
  exercises issuance, quota, rate limit, rotation, revocation, expiry and the
  real Code Studio E2E on the preview, and revokes every credential it made.

Every value printed or written to the JSON report is sanitized; the run fails
its secret check if any API key or credential value appears in the output.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_DIR = Path(__file__).resolve().parent.parent
PRINTED: List[str] = []
REPORT: Dict[str, Any] = {
    "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    "gates": {},
}
SECRET_VALUES: List[str] = []


class GateFailure(Exception):
    def __init__(self, message: str, detail: Any = None) -> None:
        super().__init__(message)
        self.detail = detail


def say(message: str) -> None:
    PRINTED.append(message)
    print(message, flush=True)


def trim(value: Any, limit: int = 200) -> str:
    text = str(value or "")
    return text[:limit]


def require(condition: bool, message: str, detail: Any = None) -> None:
    if not condition:
        say(f"[FAIL] {message}" + (f" :: {detail}" if detail is not None else ""))
        raise GateFailure(message, detail)
    say(f"[PASS] {message}")


def record_gate(name: str, status: str, data: Dict[str, Any]) -> None:
    REPORT["gates"][name] = {"status": status, **data}
    say(f"[GATE] {name}: {status}")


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
    except Exception:  # noqa: BLE001 - a non-JSON body stays a string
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
    timeout: float = 60.0,
    tls_header: bool = True,
) -> Tuple[int, Any, str]:
    headers: Dict[str, str] = {}
    if tls_header:
        headers["X-Forwarded-Proto"] = "https"
    if admin:
        headers["X-Admin-Token"] = admin
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    return http(method, base + path, payload=payload, headers=headers, timeout=timeout)


def wait_healthy(base: str, timeout: float = 40.0) -> Dict[str, Any]:
    deadline = time.time() + timeout
    last: Any = None
    while time.time() < deadline:
        try:
            status, body, _ = http("GET", base + "/health", timeout=4.0)
            last = (status, body)
            if status == 200 and isinstance(body, dict) and body.get("redis") == "ok":
                return body
        except Exception as exc:  # noqa: BLE001 - the server is still starting
            last = str(exc)
        time.sleep(0.4)
    raise RuntimeError(f"server did not become healthy with redis ok: {last}")


def run_code_studio_e2e(
    code_studio_dir: str,
    base_url: str,
    credential: str,
    project_id: str,
    *,
    prompt: str = "Reply with the single word: ok",
    max_tokens: int = 128,
) -> Dict[str, Any]:
    """Run the real Code Studio code in a process that holds NO provider key."""
    script = REPO_DIR / "scripts" / "live_code_studio_consumer.mjs"
    clean: Dict[str, str] = {}
    for name in ("PATH", "HOME", "TMPDIR", "TMP", "TEMP", "LANG", "LC_ALL", "NODE_OPTIONS"):
        if os.environ.get(name):
            clean[name] = os.environ[name]
    clean.update(
        {
            "CODE_STUDIO_DIR": str(Path(code_studio_dir).resolve()),
            "TOKEN_VAULT_BASE_URL": base_url,
            "TOKEN_VAULT_PROJECT_KEY": credential,
            "TOKEN_VAULT_PROJECT_ID": project_id,
            "VAULT_PROMPT": prompt,
            "VAULT_MAX_TOKENS": str(max_tokens),
        }
    )
    try:
        completed = subprocess.run(
            ["node", str(script)],
            cwd=str(REPO_DIR),
            env=clean,
            capture_output=True,
            text=True,
            timeout=260,
        )
    except FileNotFoundError:
        return {"ok": False, "error": "node is not installed in this environment"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "the Code Studio consumer call timed out after 260s"}
    payload: Optional[Dict[str, Any]] = None
    for line in reversed((completed.stdout or "").strip().splitlines()):
        try:
            parsed = json.loads(line)
            if isinstance(parsed, dict):
                payload = parsed
                break
        except Exception:  # noqa: BLE001
            continue
    if payload is None:
        payload = {
            "ok": False,
            "error": "the consumer produced no JSON result: "
            + trim((completed.stderr or completed.stdout or ""), 200),
        }
    payload["exit_code"] = completed.returncode
    return payload


class LocalServer:
    def __init__(self, port: int, env: Dict[str, str]) -> None:
        self.port = port
        self.env = env
        self.base = f"http://127.0.0.1:{port}"
        self.log_path = Path(os.environ.get("TMPDIR", "/tmp")) / f"live-acceptance-{port}.log"
        self.process: Optional[subprocess.Popen[bytes]] = None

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
            env=self.env,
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

    def logs_tail(self, limit: int = 2000) -> str:
        try:
            return self.log_path.read_text(errors="replace")[-limit:]
        except OSError:
            return ""


def local_server_env(port: int, admin_token: str, master_key: str, redis_url: str, nvidia_key: str, deepseek_key: str) -> Dict[str, str]:
    env = dict(os.environ)
    env.pop("NVIDIA_API_KEY", None)
    env.pop("DEEPSEEK_API_KEY", None)
    env.update(
        {
            "PYTHONPATH": str(REPO_DIR),
            "AIGAMERIA_ENVIRONMENT": "production",
            "AIGAMERIA_ADMIN_TOKEN": admin_token,
            "AIGAMERIA_ADMIN_ALLOW_OPEN": "false",
            "AIGAMERIA_VAULT_MASTER_KEY": master_key,
            # Loopback plain HTTP happens only inside this CI harness; the real
            # TLS gate is exercised by the preview and vault-redis jobs.
            "AIGAMERIA_VAULT_REQUIRE_TLS": "false",
            "AIGAMERIA_REDIS_URL": redis_url,
            "AIGAMERIA_REDIS_PREFIX": "live_acceptance:",
            "AIGAMERIA_NVIDIA_API_KEY": nvidia_key,
            "AIGAMERIA_DEEPSEEK_API_KEY": deepseek_key,
            "AIGAMERIA_NVIDIA_REVALIDATION_ENABLED": "false",
            "AIGAMERIA_CORS_ORIGINS": "*",
        }
    )
    return env


def run_local(args: argparse.Namespace) -> None:
    nvidia_key = (
        os.environ.get("NVIDIA_API_KEY") or os.environ.get("AIGAMERIA_NVIDIA_API_KEY") or ""
    ).strip()
    deepseek_key = (
        os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("AIGAMERIA_DEEPSEEK_API_KEY") or ""
    ).strip()
    SECRET_VALUES.extend([nvidia_key, deepseek_key])
    if not nvidia_key and not deepseek_key:
        say("[SKIPPED] no NVIDIA_API_KEY / DEEPSEEK_API_KEY in the environment; nothing faked.")
        REPORT["gates"]["environment"] = {"status": "SKIPPED", "reason": "no provider key in the environment"}
        return
    redis_url = (os.environ.get("AIGAMERIA_TEST_REDIS_URL") or "redis://127.0.0.1:6379/4").strip()
    admin_token = "local-admin-" + secrets.token_urlsafe(18)
    master_key = "local-master-" + secrets.token_urlsafe(18)
    SECRET_VALUES.extend([admin_token, master_key])
    port = free_port()
    server = LocalServer(
        port,
        local_server_env(port, admin_token, master_key, redis_url, nvidia_key, deepseek_key),
    )
    server.start()
    try:
        health = wait_healthy(server.base)
        require(
            health.get("status") == "ok" and health.get("redis") == "ok",
            "real uvicorn process + Redis are healthy before any credential is issued",
            health.get("redis"),
        )

        # ---- NVIDIA live gate (independent check + 7 models individually) ----
        nvidia_gate: Dict[str, Any] = {"configured": bool(nvidia_key)}
        try:
            if not nvidia_key:
                raise GateFailure("NVIDIA_API_KEY is not set")
            status, body, _ = call(
                server.base,
                "POST",
                "/api/v1/token-vault/admin/providers/nvidia/check",
                admin=admin_token,
            )
            check_record = {
                key: body.get(key)
                for key in (
                    "ok",
                    "provider",
                    "configured",
                    "key_source",
                    "status",
                    "listed",
                    "error_class",
                    "error",
                    "balance_note",
                    "checked_at",
                )
            }
            nvidia_gate["provider_check"] = check_record
            require(
                status == 200
                and check_record.get("ok") is True
                and check_record.get("status") == 200
                and int(check_record.get("listed") or 0) >= 7,
                "NVIDIA API authenticates and lists at least the 7 registered models (real GET /v1/models)",
                {
                    "status": status,
                    "listed": check_record.get("listed"),
                    "error_class": check_record.get("error_class"),
                },
            )
            verify_status, verify_body, _ = call(
                server.base,
                "POST",
                "/api/v1/free-tokens/verify",
                admin=admin_token,
                timeout=230,
            )
            models: List[Dict[str, Any]] = []
            for item in verify_body.get("models", []) or []:
                if not isinstance(item, dict):
                    continue
                models.append(
                    {
                        "model": item.get("model"),
                        "ok": bool(item.get("ok")),
                        "access": "available" if item.get("ok") else "unavailable",
                        "http_status": item.get("status"),
                        "error_class": item.get("error_class") or "",
                        "error": trim(item.get("error"), 200),
                        "latency_ms": item.get("elapsed_ms"),
                        "usage": item.get("usage"),
                        "reasoning_only": bool(item.get("reasoning_only")),
                        "finish_reason": item.get("finish_reason") or "",
                        "recorded": bool(item.get("recorded")),
                        "invariants": item.get("invariants") or {},
                    }
                )
            nvidia_gate["verify"] = {
                "ok": bool(verify_body.get("ok")),
                "http_status": verify_status,
                "elapsed_ms": verify_body.get("elapsed_ms"),
                "finished_at": verify_body.get("finished_at"),
                "checks": verify_body.get("checks"),
                "models": models,
                "totals": verify_body.get("totals"),
                "nvidia_usage": verify_body.get("nvidia_usage"),
            }
            require(verify_status == 200, "the NVIDIA verify endpoint answered HTTP 200", verify_status)
            require(
                len(models) == 7,
                "the verify recorded all 7 registered NVIDIA models individually",
                len(models),
            )
            for item in models:
                tokens = (item.get("usage") or {}).get("total_tokens", 0)
                say(
                    f"[MODEL] {item['model']}: ok={item['ok']} access={item['access']} "
                    f"http={item['http_status']} latency_ms={item['latency_ms']} "
                    f"error_class={item['error_class'] or '-'} total_tokens={tokens} "
                    f"reasoning_only={item['reasoning_only']}"
                )
            record_gate(
                "nvidia_live",
                "PASS" if verify_body.get("ok") else "FAIL",
                nvidia_gate,
            )
        except GateFailure as exc:
            nvidia_gate["failure"] = str(exc)
            record_gate("nvidia_live", "SKIPPED" if not nvidia_key else "FAIL", nvidia_gate)

        # ---- DeepSeek live gate (independent of NVIDIA) ----
        deepseek_gate: Dict[str, Any] = {"configured": bool(deepseek_key)}
        try:
            if not deepseek_key:
                raise GateFailure("DEEPSEEK_API_KEY is not set")
            status, body, _ = call(
                server.base,
                "POST",
                "/api/v1/token-vault/admin/providers/deepseek/check",
                admin=admin_token,
            )
            check_record = {
                key: body.get(key)
                for key in (
                    "ok",
                    "provider",
                    "configured",
                    "key_source",
                    "status",
                    "listed",
                    "error_class",
                    "error",
                    "balance_note",
                    "checked_at",
                )
            }
            deepseek_gate["provider_check"] = check_record
            require(
                status == 200
                and check_record.get("ok") is True
                and check_record.get("status") == 200,
                "DeepSeek API authenticates and lists its models (real GET /models), independent of NVIDIA",
                {
                    "status": status,
                    "listed": check_record.get("listed"),
                    "error_class": check_record.get("error_class"),
                },
            )
            run_status, run_body, _ = call(
                server.base,
                "POST",
                "/api/v1/free-tokens/run",
                payload={
                    "provider": "deepseek",
                    "task": "chat",
                    "prompt": "Reply with the single word: ok",
                    "max_tokens": 64,
                    "timeout": 90,
                    "failover": False,
                },
                admin=admin_token,
                timeout=150,
            )
            run_usage = run_body.get("usage") if isinstance(run_body.get("usage"), dict) else {}
            deepseek_gate["completion"] = {
                "http_status": run_status,
                "ok": bool(run_body.get("ok")),
                "provider": run_body.get("provider"),
                "model": run_body.get("model"),
                "elapsed_ms": run_body.get("elapsed_ms"),
                "usage": run_usage,
                "finish_reason": run_body.get("finish_reason") or "",
                "visible_chars": run_body.get("visible_chars"),
                "reasoning_only": bool(run_body.get("reasoning_only")),
                "error_class": run_body.get("error") or "",
                "error": trim(run_body.get("message"), 200),
            }
            require(
                run_status == 200
                and bool(run_body.get("ok"))
                and int(run_usage.get("total_tokens") or 0) > 0,
                "one real DeepSeek completion answered with exact usage, independent of NVIDIA",
                {
                    "ok": run_body.get("ok"),
                    "error": trim(run_body.get("message"), 140),
                },
            )
            record_gate("deepseek_live", "PASS", deepseek_gate)
        except GateFailure as exc:
            deepseek_gate["failure"] = str(exc)
            record_gate("deepseek_live", "SKIPPED" if not deepseek_key else "FAIL", deepseek_gate)

        # ---- Real Code Studio -> Vault -> Provider end to end (no stub) ----
        e2e_gate: Dict[str, Any] = {}
        project_id = "code-studio-live-" + secrets.token_hex(3)
        credential = ""
        try:
            if not args.code_studio_dir:
                raise GateFailure("--code-studio-dir is required for the Code Studio E2E gate")
            status, created, raw = call(
                server.base,
                "POST",
                "/api/v1/token-vault/admin/projects",
                payload={
                    "project_id": project_id,
                    "name": "Code Studio live acceptance",
                    "scopes": ["execute", "status", "usage"],
                    "limits": {"requests_per_minute": 10, "requests_per_day": 20},
                    "ttl_s": 1800,
                },
                admin=admin_token,
            )
            require(status == 201 and created.get("credential"), "the Vault issues a scoped project credential for Code Studio", status)
            credential = created["credential"]
            SECRET_VALUES.append(credential)
            e2e_gate["project_id"] = project_id
            node_result = run_code_studio_e2e(args.code_studio_dir, server.base, credential, project_id)
            e2e_gate["consumer_call"] = node_result
            require(
                bool(node_result.get("ok")),
                "the real Code Studio code (server/agents/llm.js) received an answer through the Vault with no provider key in its environment",
                trim(node_result.get("error"), 200),
            )
            usage_obj = node_result.get("usage") if isinstance(node_result.get("usage"), dict) else {}
            require(
                int(usage_obj.get("total_tokens") or 0) > 0,
                "the consumer answer carries exact provider usage metadata through the Vault",
                usage_obj,
            )
            status_u, usage_body, _ = call(
                server.base, "GET", "/api/v1/token-vault/usage", bearer=credential
            )
            usage_block = usage_body.get("usage", {}) if isinstance(usage_body, dict) else {}
            require(
                status_u == 200
                and usage_block.get("requests") == 1
                and int((usage_block.get("tokens") or {}).get("total_tokens") or 0) > 0,
                "the Vault recorded the consumer's request and exact tokens for the project",
                usage_block,
            )
            e2e_gate["recorded_usage"] = {
                "requests": usage_block.get("requests"),
                "total_tokens": (usage_block.get("tokens") or {}).get("total_tokens"),
                "history": usage_block.get("history"),
            }
            blob = json.dumps(node_result).lower()
            require(
                "nvidia/" not in blob and "deepseek" not in blob and "nvapi-" not in blob,
                "the consumer-visible summary names no provider, model or key",
            )
            record_gate("vault_e2e_code_studio", "PASS", e2e_gate)
        except GateFailure as exc:
            e2e_gate["failure"] = str(exc)
            record_gate("vault_e2e_code_studio", "FAIL", e2e_gate)
        finally:
            if credential:
                try:
                    call(
                        server.base,
                        "POST",
                        f"/api/v1/token-vault/admin/projects/{project_id}/revoke",
                        admin=admin_token,
                    )
                except Exception:  # noqa: BLE001 - best-effort cleanup
                    pass
    except Exception as exc:  # noqa: BLE001 - harness failure before the gates
        say(f"[FAIL] live acceptance harness error: {trim(str(exc), 200)}")
        say(server.logs_tail(1200))
        REPORT["harness_error"] = trim(str(exc), 300)
    finally:
        server.stop()


def run_preview(args: argparse.Namespace) -> None:
    admin_token = (os.environ.get(args.admin_token_env) or "").strip()
    if not admin_token:
        say(
            f"[SKIPPED] {args.admin_token_env} is empty; preview live acceptance was skipped (nothing faked)."
        )
        REPORT["gates"]["preview_live_operations"] = {
            "status": "SKIPPED",
            "reason": f"{args.admin_token_env} is not set",
        }
        return
    SECRET_VALUES.append(admin_token)
    base = args.base_url.rstrip("/")
    ops_gate: Dict[str, Any] = {"base_url": base}
    created_projects: List[str] = []
    try:
        status, health, _ = http("GET", base + "/health", timeout=15)
        require(
            status == 200
            and isinstance(health, dict)
            and health.get("status") == "ok"
            and health.get("redis") == "ok",
            "preview health is ok and a Redis is connected",
            {"status": status, "redis": (health or {}).get("redis") if isinstance(health, dict) else None},
        )
        status, admin_status, _ = call(
            base, "GET", "/api/v1/token-vault/admin/status", admin=admin_token
        )
        require(status == 200, "preview admin API accepts the admin token (X-Admin-Token)", status)
        require(
            admin_status.get("store_persistence") == "redis",
            "the preview's Vault store is persisted in Redis",
            admin_status.get("store_persistence"),
        )
        scope = admin_status.get("store_redis_scope")
        require(
            scope == "external",
            "the preview Redis is an external, durable Redis (AIGAMERIA_REDIS_URL), not the container's loopback instance",
            {"store_redis_scope": scope},
        )
        providers = [
            {
                "provider": item.get("provider"),
                "configured": bool(item.get("configured")),
                "key_source": item.get("key_source"),
                "stored_secret": bool(item.get("stored_secret")),
            }
            for item in admin_status.get("providers", [])
            if isinstance(item, dict)
        ]
        ops_gate["environment"] = {
            "store_persistence": admin_status.get("store_persistence"),
            "store_redis_scope": scope,
            "secret_storage": admin_status.get("secret_storage"),
            "providers": providers,
        }
        configured = {item["provider"]: item["configured"] for item in providers}
        require(
            any(configured.values()),
            "at least one provider key is configured on the preview",
            configured,
        )

        stamp = time.strftime("%H%M%S", time.gmtime()) + "-" + secrets.token_hex(2)
        quota_pid = f"ppv-{stamp}-quota"
        ops_pid = f"ppv-{stamp}-ops"
        expiry_pid = f"ppv-{stamp}-expiry"
        e2e_pid = f"ppv-{stamp}-e2e"

        def create_project(project_id: str, **extra: Any) -> str:
            payload = {
                "project_id": project_id,
                "name": "preview live acceptance",
                "scopes": ["execute", "models", "status", "usage"],
                "limits": {"requests_per_minute": 20, "requests_per_day": 50, "tokens_per_day": 200000},
                "ttl_s": 1800,
            }
            payload.update(extra)
            st, body, raw = call(
                base,
                "POST",
                "/api/v1/token-vault/admin/projects",
                payload=payload,
                admin=admin_token,
            )
            require(st == 201 and body.get("credential"), f"admin issues credential for {project_id}", st)
            value = body["credential"]
            created_projects.append(project_id)
            SECRET_VALUES.append(value)
            return value

        quota_cred = create_project(
            quota_pid, limits={"requests_per_day": 2, "requests_per_minute": 10}
        )
        ops_cred = create_project(
            ops_pid, limits={"requests_per_minute": 3, "requests_per_day": 50}
        )
        expiry_cred = create_project(expiry_pid, ttl_s=60)
        expiry_created_at = time.time()
        e2e_cred = create_project(
            e2e_pid, limits={"requests_per_minute": 10, "requests_per_day": 20}
        )

        def execute(cred: str, project_id: str, prompt: str = "preview acceptance probe") -> Tuple[int, Any, str]:
            return call(
                base,
                "POST",
                "/api/v1/token-vault/execute",
                payload={
                    "project_id": project_id,
                    "task": "chat",
                    "input": prompt,
                    "generation_parameters": {"max_tokens": 64, "timeout": 45},
                },
                bearer=cred,
                timeout=90,
            )

        first = execute(quota_cred, quota_pid)
        second = execute(quota_cred, quota_pid)
        third = execute(quota_cred, quota_pid)
        ops_gate["quota"] = {
            "first": [first[0], (first[1] or {}).get("error_code") if isinstance(first[1], dict) else None],
            "second": [second[0], (second[1] or {}).get("error_code") if isinstance(second[1], dict) else None],
            "third": [third[0], (third[1] or {}).get("error_code") if isinstance(third[1], dict) else None],
        }
        require(
            first[0] in (200, 503)
            and second[0] in (200, 503)
            and third[0] == 429
            and isinstance(third[1], dict)
            and third[1].get("error_code") == "quota_exceeded",
            "preview daily quota: two requests counted and the third is 429 quota_exceeded",
            ops_gate["quota"],
        )
        for index in range(3):
            admitted = execute(ops_cred, ops_pid, f"rate probe {index}")
            require(
                admitted[0] in (200, 503),
                f"preview rate-limit request {index + 1}/3 admitted and counted",
                admitted[0],
            )
        limited = execute(ops_cred, ops_pid, "rate probe 4")
        require(
            limited[0] == 429
            and isinstance(limited[1], dict)
            and limited[1].get("error_code") == "rate_limited",
            "preview fourth request in the same minute is 429 rate_limited",
            (limited[0], limited[1].get("error_code") if isinstance(limited[1], dict) else None),
        )
        status_u, usage_body, _ = call(
            base, "GET", "/api/v1/token-vault/usage", bearer=ops_cred
        )
        require(
            status_u == 200
            and isinstance(usage_body, dict)
            and usage_body.get("usage", {}).get("requests") == 3,
            "preview usage reports exactly the three counted requests",
            usage_body.get("usage", {}).get("requests") if isinstance(usage_body, dict) else None,
        )

        status_r, rotated, _ = call(
            base, "POST", f"/api/v1/token-vault/admin/projects/{ops_pid}/rotate", admin=admin_token
        )
        require(
            status_r == 200 and rotated.get("credential") and rotated["credential"] != ops_cred,
            "preview credential rotation issues a new credential once",
            status_r,
        )
        new_ops = rotated["credential"]
        SECRET_VALUES.append(new_ops)
        old_status = call(base, "GET", "/api/v1/token-vault/status", bearer=ops_cred)
        require(
            old_status[0] == 401
            and isinstance(old_status[1], dict)
            and old_status[1].get("error_code") == "credential_invalid",
            "preview rotated-away credential is rejected at once",
            old_status[1] if isinstance(old_status[1], dict) else None,
        )
        new_usage = call(base, "GET", "/api/v1/token-vault/usage", bearer=new_ops)
        require(
            new_usage[0] == 200
            and isinstance(new_usage[1], dict)
            and new_usage[1].get("usage", {}).get("requests") == 3,
            "preview rotated credential keeps the same project usage",
            new_usage[1].get("usage", {}).get("requests") if isinstance(new_usage[1], dict) else None,
        )

        status_v, revoked, _ = call(
            base, "POST", f"/api/v1/token-vault/admin/projects/{quota_pid}/revoke", admin=admin_token
        )
        require(status_v == 200, "preview project quota credential is revoked", status_v)
        revoked_call = call(base, "GET", "/api/v1/token-vault/status", bearer=quota_cred)
        require(
            revoked_call[0] == 401
            and isinstance(revoked_call[1], dict)
            and revoked_call[1].get("error_code") == "credential_revoked",
            "preview revoked credential answers 401 credential_revoked",
            revoked_call[1] if isinstance(revoked_call[1], dict) else None,
        )

        remaining = 63.0 - (time.time() - expiry_created_at)
        if remaining > 0:
            say(f"[INFO] waiting {remaining:.0f}s for the 60s preview credential to expire")
            time.sleep(remaining)
        expired = call(base, "GET", "/api/v1/token-vault/status", bearer=expiry_cred)
        require(
            expired[0] == 401
            and isinstance(expired[1], dict)
            and expired[1].get("error_code") == "credential_expired",
            "preview expired credential answers 401 credential_expired",
            expired[1] if isinstance(expired[1], dict) else None,
        )

        if not args.code_studio_dir:
            raise GateFailure("--code-studio-dir is required for the preview Code Studio E2E gate")
        node_result = run_code_studio_e2e(args.code_studio_dir, base, e2e_cred, e2e_pid)
        ops_gate["e2e_code_studio"] = node_result
        require(
            bool(node_result.get("ok")),
            "the real Code Studio code received a real provider answer through the deployed preview Vault",
            trim(node_result.get("error"), 200),
        )
        usage_tokens = int((node_result.get("usage") or {}).get("total_tokens") or 0)
        require(
            usage_tokens > 0,
            "the preview E2E answer carries exact provider usage metadata",
            node_result.get("usage"),
        )
        e2e_usage = call(base, "GET", "/api/v1/token-vault/usage", bearer=e2e_cred)
        e2e_block = e2e_usage[1].get("usage", {}) if isinstance(e2e_usage[1], dict) else {}
        require(
            e2e_usage[0] == 200
            and e2e_block.get("requests") == 1
            and int((e2e_block.get("tokens") or {}).get("total_tokens") or 0) > 0,
            "the preview Vault recorded the E2E project's request and exact tokens",
            e2e_block,
        )
        record_gate("preview_live_operations", "PASS", ops_gate)
    except GateFailure as exc:
        ops_gate["failure"] = str(exc)
        record_gate("preview_live_operations", "FAIL", ops_gate)
    except Exception as exc:  # noqa: BLE001 - harness error
        ops_gate["failure"] = trim(str(exc), 200)
        record_gate("preview_live_operations", "FAIL", ops_gate)
    finally:
        cleanup: List[Dict[str, Any]] = []
        for project_id in created_projects:
            try:
                st, _, _ = call(
                    base,
                    "POST",
                    f"/api/v1/token-vault/admin/projects/{project_id}/revoke",
                    admin=admin_token,
                )
                cleanup.append({"project_id": project_id, "revoked": st == 200})
            except Exception as exc:  # noqa: BLE001
                cleanup.append({"project_id": project_id, "revoked": False, "error": trim(str(exc), 100)})
        if cleanup and "preview_live_operations" in REPORT["gates"]:
            REPORT["gates"]["preview_live_operations"]["cleanup"] = cleanup
            say(f"[PASS] every preview acceptance credential was revoked ({len(cleanup)} projects)" if all(i.get("revoked") for i in cleanup) else "[FAIL] a preview acceptance credential could not be revoked")


def finalize(report_path: Optional[str]) -> int:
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
    if report_path:
        path = Path(report_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(REPORT, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        say(f"[REPORT] written to {report_path}")
    statuses = [gate.get("status") for gate in REPORT["gates"].values()]
    say(f"[SUMMARY] gates: {json.dumps({name: gate.get('status') for name, gate in REPORT['gates'].items()})}")
    return 1 if "FAIL" in statuses or REPORT.get("harness_error") else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("local", "preview"), required=True)
    parser.add_argument("--code-studio-dir", default="")
    parser.add_argument("--base-url", default="")
    parser.add_argument("--admin-token-env", default="PREVIEW_ADMIN_TOKEN")
    parser.add_argument("--report", default="")
    args = parser.parse_args()
    if args.mode == "local":
        run_local(args)
    else:
        if not args.base_url:
            say("[FAIL] --base-url is required in preview mode")
            return 1
        run_preview(args)
    return finalize(args.report or None)


if __name__ == "__main__":
    raise SystemExit(main())
