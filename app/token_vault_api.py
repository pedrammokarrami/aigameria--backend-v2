"""HTTP routes of the AIGAMERIA Universal Free Token Vault.

Public routes — a consuming project authenticates with its own credential in
``Authorization: Bearer <credential>`` and nothing else:

* ``POST /api/v1/token-vault/execute``
* ``GET  /api/v1/token-vault/models``
* ``GET  /api/v1/token-vault/status``
* ``GET  /api/v1/token-vault/usage``

Administrative routes — completely separate, guarded by the existing admin
gate (``X-Admin-Token``) and never by a project credential:

* ``GET    /api/v1/token-vault/admin/status``
* ``GET    /api/v1/token-vault/admin/projects``
* ``POST   /api/v1/token-vault/admin/projects``
* ``POST   /api/v1/token-vault/admin/projects/{project_id}/rotate``
* ``POST   /api/v1/token-vault/admin/projects/{project_id}/revoke``
* ``PUT    /api/v1/token-vault/admin/providers/{provider}/key``
* ``DELETE /api/v1/token-vault/admin/providers/{provider}/key``
* ``POST   /api/v1/token-vault/admin/providers/{provider}/check``

The public responses carry only the approved envelope (request_id, status,
result, usage_metadata and error_code when applicable) and sanitized metadata:
no provider name, no model id, no key and no routing decision ever leaves the
server through them.
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .token_vault import (
    ERROR_HTTP_STATUS,
    TokenVault,
    VaultError,
    new_request_id,
    public_envelope,
)


class CreateProjectBody(BaseModel):
    """Admin: one new project credential (returned once, never stored raw)."""

    project_id: str = Field(..., min_length=2, max_length=64)
    name: str = Field(default="", max_length=120)
    scopes: Optional[List[str]] = None
    limits: Optional[Dict[str, int]] = None
    ttl_s: Optional[int] = Field(default=None, ge=60, le=315360000)


class ProviderKeyBody(BaseModel):
    """Admin: a provider key to encrypt and store (never logged or echoed)."""

    api_key: str = Field(..., min_length=8, max_length=400)


def build_token_vault_router(
    vault_getter: Callable[[], TokenVault],
    admin_dependency: Callable[..., Any],
) -> APIRouter:
    """Build the Vault router, wiring the admin gate in from app.main."""
    router = APIRouter(prefix="/api/v1/token-vault", tags=["token-vault"])
    admin = [Depends(admin_dependency)]

    def _fail(exc: VaultError) -> JSONResponse:
        headers: Dict[str, str] = {}
        if exc.code in ("rate_limited", "quota_exceeded"):
            headers["Retry-After"] = "60"
        body = public_envelope(new_request_id(), "error", None, None, exc.code)
        return JSONResponse(status_code=exc.status, content=body, headers=headers)

    def _admin_fail(exc: VaultError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status,
            content={"ok": False, "error": exc.code, "message": exc.message},
        )

    def _vault() -> TokenVault:
        return vault_getter()

    # -- public API ------------------------------------------------------
    @router.post("/execute")
    async def vault_execute(
        request: Request,
        authorization: Optional[str] = Header(default=None, alias="Authorization"),
        idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    ) -> JSONResponse:
        vault = _vault()
        try:
            vault.require_tls(request)
            project = await vault.authenticate(authorization)
            vault.require_scope(project, "execute")
            raw = await request.body()
            if len(raw) > max(1, int(vault.settings.vault_max_request_bytes)):
                raise VaultError(413, "request_too_large")
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except Exception:  # noqa: BLE001 - any malformed body is a 400
                raise VaultError(400, "invalid_request") from None
            parsed = vault.parse_execute(payload)
            project_id = vault.require_project(project, parsed["project_id"])
            key = vault.check_idempotency_key(idempotency_key)
            fingerprint = vault.fingerprint(parsed)
            if key:
                replay = await vault.idempotency_lookup(project_id, key, fingerprint)
                if replay is not None:
                    return JSONResponse(
                        status_code=int(replay.get("http_status") or 200),
                        content=replay.get("body") or {},
                        headers={"Idempotency-Replayed": "true"},
                    )
            await vault.admit(project_id)
            request_id = new_request_id()
            started = time.perf_counter()
            outcome = await vault.run_private(parsed, request_id)
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            status = str(outcome.get("status") or "error")
            error_code = str(outcome.get("error_code") or "")
            usage = outcome.get("usage_metadata") if isinstance(outcome.get("usage_metadata"), dict) else {}
            await vault.record_outcome(
                project_id,
                request_id=request_id,
                task=parsed["task"],
                status=status,
                error_code=error_code,
                usage=usage,
                elapsed_ms=elapsed_ms,
            )
            body = public_envelope(
                request_id,
                status,
                outcome.get("result"),
                usage,
                error_code or None,
            )
            http_status = 200 if status == "ok" else ERROR_HTTP_STATUS.get(error_code, 502)
            if key:
                await vault.store_idempotency(
                    project_id, key, fingerprint, http_status, body
                )
            return JSONResponse(status_code=http_status, content=body)
        except VaultError as exc:
            return _fail(exc)

    @router.get("/models")
    async def vault_models(
        request: Request,
        authorization: Optional[str] = Header(default=None, alias="Authorization"),
    ) -> JSONResponse:
        vault = _vault()
        try:
            vault.require_tls(request)
            project = await vault.authenticate(authorization)
            vault.require_scope(project, "models")
            body = vault.public_models()
            body["request_id"] = new_request_id()
            return JSONResponse(status_code=200, content=body)
        except VaultError as exc:
            return _fail(exc)

    @router.get("/status")
    async def vault_status(
        request: Request,
        project_id: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None, alias="Authorization"),
    ) -> JSONResponse:
        vault = _vault()
        try:
            vault.require_tls(request)
            project = await vault.authenticate(authorization)
            vault.require_scope(project, "status")
            vault.require_project(project, project_id)
            body = await vault.public_status(project)
            body["request_id"] = new_request_id()
            return JSONResponse(status_code=200, content=body)
        except VaultError as exc:
            return _fail(exc)

    @router.get("/usage")
    async def vault_usage(
        request: Request,
        project_id: Optional[str] = Query(default=None),
        authorization: Optional[str] = Header(default=None, alias="Authorization"),
    ) -> JSONResponse:
        vault = _vault()
        try:
            vault.require_tls(request)
            project = await vault.authenticate(authorization)
            vault.require_scope(project, "usage")
            vault.require_project(project, project_id)
            body = vault.public_usage(project)
            body["request_id"] = new_request_id()
            return JSONResponse(status_code=200, content=body)
        except VaultError as exc:
            return _fail(exc)

    # -- admin API (admin gate only; separate from the public API) -------
    @router.get("/admin/status", dependencies=admin)
    async def vault_admin_status(request: Request) -> JSONResponse:
        vault = _vault()
        try:
            vault.require_tls(request)
            return JSONResponse(status_code=200, content=await vault.admin_status())
        except VaultError as exc:
            return _admin_fail(exc)

    @router.get("/admin/projects", dependencies=admin)
    async def vault_admin_projects(request: Request) -> JSONResponse:
        vault = _vault()
        try:
            vault.require_tls(request)
            return JSONResponse(
                status_code=200,
                content={"ok": True, "projects": await vault.list_projects()},
            )
        except VaultError as exc:
            return _admin_fail(exc)

    @router.post("/admin/projects", dependencies=admin)
    async def vault_admin_create_project(
        request: Request, body: CreateProjectBody
    ) -> JSONResponse:
        vault = _vault()
        try:
            vault.require_tls(request)
            result = await vault.create_project(
                body.project_id,
                name=body.name,
                scopes=body.scopes,
                limits=body.limits,
                ttl_s=body.ttl_s,
            )
            return JSONResponse(status_code=201, content=result)
        except VaultError as exc:
            return _admin_fail(exc)

    @router.post("/admin/projects/{project_id}/rotate", dependencies=admin)
    async def vault_admin_rotate_project(
        project_id: str, request: Request
    ) -> JSONResponse:
        vault = _vault()
        try:
            vault.require_tls(request)
            return JSONResponse(
                status_code=200, content=await vault.rotate_project(project_id)
            )
        except VaultError as exc:
            return _admin_fail(exc)

    @router.post("/admin/projects/{project_id}/revoke", dependencies=admin)
    async def vault_admin_revoke_project(
        project_id: str, request: Request
    ) -> JSONResponse:
        vault = _vault()
        try:
            vault.require_tls(request)
            return JSONResponse(
                status_code=200, content=await vault.revoke_project(project_id)
            )
        except VaultError as exc:
            return _admin_fail(exc)

    @router.put("/admin/providers/{provider}/key", dependencies=admin)
    async def vault_admin_set_provider_key(
        provider: str, request: Request, body: ProviderKeyBody
    ) -> JSONResponse:
        vault = _vault()
        try:
            vault.require_tls(request)
            return JSONResponse(
                status_code=200,
                content=await vault.set_provider_key(provider, body.api_key),
            )
        except VaultError as exc:
            return _admin_fail(exc)

    @router.delete("/admin/providers/{provider}/key", dependencies=admin)
    async def vault_admin_clear_provider_key(
        provider: str, request: Request
    ) -> JSONResponse:
        vault = _vault()
        try:
            vault.require_tls(request)
            return JSONResponse(
                status_code=200, content=await vault.clear_provider_key(provider)
            )
        except VaultError as exc:
            return _admin_fail(exc)

    @router.post("/admin/providers/{provider}/check", dependencies=admin)
    async def vault_admin_check_provider(
        provider: str, request: Request
    ) -> JSONResponse:
        vault = _vault()
        try:
            vault.require_tls(request)
            return JSONResponse(
                status_code=200, content=await vault.check_provider(provider)
            )
        except VaultError as exc:
            return _admin_fail(exc)

    return router
