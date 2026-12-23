"""Lightweight HTTP client for the AIGAMERIA Universal Free Token Vault.

A consuming project needs only two things: the Vault base URL
(``TOKEN_VAULT_BASE_URL``) and its own project credential
(``TOKEN_VAULT_PROJECT_KEY``). No provider name, provider key, model id or
routing rule is known to the consumer; the Vault returns only its sanitized
public envelope.

    from sdk.token_vault_client import TokenVaultClient

    vault = TokenVaultClient.from_env()
    answer = vault.execute(task="chat", input="Write a haiku about memory.")
    if answer["status"] == "ok":
        print(answer["result"]["text"])
    else:
        print(answer["error_code"])

Standard library only (``urllib``): the SDK adds no dependency to a project.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional

DEFAULT_TIMEOUT_S = 90.0


class TokenVaultError(Exception):
    """A Vault call that failed without an execute envelope (auth, quota, ...)."""

    def __init__(
        self, status: int, code: str, body: Optional[Dict[str, Any]] = None
    ) -> None:
        super().__init__(f"{code} (HTTP {status})")
        self.status = int(status)
        self.code = str(code)
        self.body = body or {}


class TokenVaultClient:
    """Calls the Vault public API with one project's own credential."""

    def __init__(
        self,
        base_url: str,
        project_key: str,
        *,
        project_id: str = "",
        timeout: float = DEFAULT_TIMEOUT_S,
    ) -> None:
        self.base_url = str(base_url or "").strip().rstrip("/")
        self.project_key = str(project_key or "").strip()
        self.project_id = str(project_id or "").strip().lower()
        self.timeout = float(timeout)
        if not self.base_url:
            raise ValueError("TOKEN_VAULT_BASE_URL is required")
        if not self.project_key:
            raise ValueError("the project credential (TOKEN_VAULT_PROJECT_KEY) is required")

    @classmethod
    def from_env(cls, env: Optional[Dict[str, str]] = None) -> "TokenVaultClient":
        source = os.environ if env is None else env
        return cls(
            source.get("TOKEN_VAULT_BASE_URL", ""),
            source.get("TOKEN_VAULT_PROJECT_KEY", ""),
            project_id=source.get("TOKEN_VAULT_PROJECT_ID", ""),
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        timeout: Optional[float] = None,
        envelope_on_error: bool = False,
    ) -> Dict[str, Any]:
        url = self.base_url + path
        data: Optional[bytes] = None
        request_headers = {
            "Authorization": f"Bearer {self.project_key}",
            "Accept": "application/json",
        }
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        if headers:
            for name, value in headers.items():
                if value:
                    request_headers[name] = value
        request = urllib.request.Request(
            url, data=data, headers=request_headers, method=method
        )
        try:
            with urllib.request.urlopen(
                request, timeout=float(timeout or self.timeout)
            ) as response:
                raw = response.read().decode("utf-8") or "{}"
                body = json.loads(raw) if raw else {}
                return body if isinstance(body, dict) else {"result": body}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace") if exc.fp else ""
            try:
                body = json.loads(raw) if raw else {}
            except Exception:  # noqa: BLE001 - a non-JSON error body
                body = {}
            if not isinstance(body, dict):
                body = {}
            if (
                envelope_on_error
                and body.get("status") == "error"
                and "request_id" in body
            ):
                return body
            code = str(
                body.get("error_code") or body.get("error") or f"http_{exc.code}"
            )
            raise TokenVaultError(exc.code, code, body) from None

    def execute(
        self,
        *,
        input: str,
        project_id: str = "",
        task: str = "chat",
        model_preferences: Optional[list] = None,
        generation_parameters: Optional[Dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Run one request; returns the public envelope (status ok or error)."""
        pid = (project_id or self.project_id).strip().lower()
        payload: Dict[str, Any] = {"project_id": pid, "task": task, "input": input}
        if model_preferences:
            payload["model_preferences"] = list(model_preferences)
        if generation_parameters:
            payload["generation_parameters"] = dict(generation_parameters)
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
        return self._request(
            "POST",
            "/api/v1/token-vault/execute",
            payload=payload,
            headers=headers,
            envelope_on_error=True,
        )

    def _query(self) -> str:
        if not self.project_id:
            return ""
        return "?project_id=" + urllib.parse.quote(self.project_id, safe="")

    def models(self) -> Dict[str, Any]:
        return self._request("GET", "/api/v1/token-vault/models")

    def status(self) -> Dict[str, Any]:
        return self._request("GET", "/api/v1/token-vault/status" + self._query())

    def usage(self) -> Dict[str, Any]:
        return self._request("GET", "/api/v1/token-vault/usage" + self._query())
