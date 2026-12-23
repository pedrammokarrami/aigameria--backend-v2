"""AIGAMERIA Universal Free Token Vault: the server-side capability through
which consuming AIGAMERIA projects reach the free AI providers.

A consuming project knows only ``TOKEN_VAULT_BASE_URL`` and its own project
credential. It never sees a provider name, a provider key, a model id, a
routing decision or an upstream response header: every public answer goes
through ``public_envelope`` and every failure through the fixed sanitized
error-code vocabulary below.

Internal pieces (all server-side, ``app/token_vault_api.py`` exposes them):

* Provider registry — the providers of ``app/token_providers.py`` and how they
  map onto the routed reservoir (``app/free_tokens.py``).
* Encrypted secret manager — provider keys encrypted at rest with Fernet, the
  encryption key derived from ``AIGAMERIA_VAULT_MASTER_KEY`` (never stored).
* Project store — per-project credentials (only a salted SHA-256 hash is
  stored; the raw credential is shown once at issue and at rotation), expiry,
  revocation, scopes, limits, per-project usage and the audit log. Persisted
  in Redis under this service's prefix with no expiry, with an in-process
  fallback while Redis is unavailable.
* Rate limit and quota manager — per-project per-minute/day request limits and
  a daily token quota, counted per project.
* Private router — maps the public task + capability preferences onto the
  reservoir's routed request and strips every internal detail from the answer.
* Idempotent replay — an optional ``Idempotency-Key`` header stores the first
  public answer for that key and replays it; the same key with a different
  request is a conflict.

Nothing here relies on obscurity: the public routes authenticate on every
request, authorize per project and per scope, rate-limit per project and
return sanitized errors; the admin routes are separate and sit behind the
existing admin gate.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as _datetime
import hashlib
import hmac
import json
import re
import secrets
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from cryptography.fernet import Fernet, InvalidToken

from .cache import ResponseCache
from .config import Settings
from .token_providers import (
    PROVIDER_ORDER,
    USAGE_FIELDS,
    _int,
    _now,
    redact_secrets,
)

VAULT_STORE_KEY = "token_vault:store"
VAULT_RATE_PREFIX = "token_vault:rate:"
VAULT_STORE_VERSION = 1
VAULT_HISTORY_KEPT = 20
VAULT_AUDIT_KEPT = 100
VAULT_IDEMPOTENCY_KEPT = 400
CREDENTIAL_PREFIX = "tva_"

# The approved public vocabulary: capability names, never provider or model
# names. Anything else in a request is an invalid_request.
PUBLIC_TASKS: Tuple[str, ...] = ("chat", "reasoning", "visible")
PUBLIC_PREFERENCES: Tuple[str, ...] = ("visible", "reasoning", "fast", "balanced")
DEFAULT_SCOPES: Tuple[str, ...] = ("execute", "models", "status", "usage")
LIMIT_FIELDS: Tuple[str, ...] = (
    "requests_per_minute",
    "requests_per_day",
    "tokens_per_day",
)

_PROJECT_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9._-]{8,96}$")

PUBLIC_MESSAGES: Dict[str, str] = {
    "credential_required": "A project credential is required (Authorization: Bearer).",
    "credential_invalid": "The project credential is not valid.",
    "credential_revoked": "The project credential has been revoked.",
    "credential_expired": "The project credential has expired.",
    "credential_scope": "The credential's scope does not allow this operation.",
    "tls_required": "The Token Vault API is served over https only.",
    "project_mismatch": "The requested project_id does not match the credential.",
    "invalid_request": "The request is not valid for the Token Vault API.",
    "request_too_large": "The request is larger than the Token Vault API accepts.",
    "rate_limited": "Too many requests for this project; retry shortly.",
    "quota_exceeded": "This project's quota for today is exhausted.",
    "idempotency_conflict": "This Idempotency-Key was already used with a different request.",
    "vault_not_configured": "The Token Vault has no provider configured yet.",
    "unavailable": "No model is currently available with evidence.",
    "timeout": "The model took too long to answer.",
    "upstream_error": "The model request failed.",
    "content_blocked": "The request was blocked by the model's content filter.",
    "master_key_required": "The Token Vault master key is not configured on the server.",
    "unknown_provider": "No such provider.",
    "unknown_project": "No such project.",
    "project_exists": "A project with that id already exists.",
    "project_limit": "The project store is full.",
}

# The HTTP status a completed-but-failed execute answers with, per public code.
ERROR_HTTP_STATUS: Dict[str, int] = {
    "vault_not_configured": 503,
    "unavailable": 503,
    "timeout": 504,
    "rate_limited": 429,
    "invalid_request": 400,
    "content_blocked": 422,
    "upstream_error": 502,
}

# Only these reservoir error names may ever surface, and only as these codes.
_RESERVOIR_ERROR_CODES: Dict[str, str] = {
    "not_configured": "vault_not_configured",
    "no_healthy_model": "unavailable",
    "timeout": "timeout",
    "rate_limited": "rate_limited",
    "invalid_request": "invalid_request",
    "content_blocked": "content_blocked",
}


def _utc_day(ts: Optional[float] = None) -> str:
    moment = time.time() if ts is None else float(ts)
    return _datetime.datetime.utcfromtimestamp(moment).strftime("%Y-%m-%d")


def _iso(ts: float) -> str:
    if not ts:
        return ""
    return _datetime.datetime.utcfromtimestamp(float(ts)).isoformat(timespec="seconds") + "Z"


def _hash_token(salt: str, token: str) -> str:
    return hashlib.sha256((salt + ":" + token).encode("utf-8")).hexdigest()


def _empty_usage() -> Dict[str, int]:
    return {name: 0 for name in USAGE_FIELDS}


def _clean_usage(raw: Any) -> Dict[str, int]:
    data = raw if isinstance(raw, dict) else {}
    return {name: _int(data.get(name)) for name in USAGE_FIELDS}


def public_envelope(
    request_id: str,
    status: str,
    result: Any = None,
    usage_metadata: Optional[Dict[str, Any]] = None,
    error_code: Optional[str] = None,
) -> Dict[str, Any]:
    """The one public response shape of the Vault (never holds internals)."""
    body: Dict[str, Any] = {
        "request_id": str(request_id),
        "status": str(status),
        "result": result,
        "usage_metadata": _clean_usage(usage_metadata),
    }
    if error_code:
        body["error_code"] = str(error_code)
    return body


class VaultError(Exception):
    """A public, sanitized Vault failure: HTTP status plus a fixed code."""

    def __init__(self, status: int, code: str, message: str = "") -> None:
        super().__init__(code)
        self.status = int(status)
        self.code = str(code)
        self.message = message or PUBLIC_MESSAGES.get(self.code, "The request failed.")


class SecretManager:
    """Provider keys encrypted at rest with Fernet, keyed from the master key."""

    def __init__(self, master_key: str) -> None:
        self.master_key = (master_key or "").strip()

    @property
    def configured(self) -> bool:
        return bool(self.master_key)

    def _fernet(self) -> Fernet:
        digest = hashlib.sha256(
            ("aigameria-token-vault-v1:" + self.master_key).encode("utf-8")
        ).digest()
        return Fernet(base64.urlsafe_b64encode(digest))

    def encrypt(self, plaintext: str) -> str:
        if not self.configured:
            raise VaultError(503, "master_key_required")
        token = self._fernet().encrypt((plaintext or "").encode("utf-8"))
        return token.decode("ascii")

    def decrypt(self, token: str) -> Optional[str]:
        if not self.configured or not token:
            return None
        try:
            return self._fernet().decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError, TypeError):
            return None


class TokenVault:
    """Project credentials, quotas, encrypted provider secrets and sanitizing."""

    def __init__(self, settings: Settings, cache: ResponseCache, reservoir: Any) -> None:
        self.settings = settings
        self.cache = cache
        self.reservoir = reservoir
        self.secrets = SecretManager(settings.vault_master_key)
        self._memory: Dict[str, Any] = self._fresh()
        self._lock = asyncio.Lock()

    # -- store -----------------------------------------------------------
    def _default_provider(self, name: str) -> Dict[str, Any]:
        info = getattr(self.reservoir, "providers", {}).get(name)
        return {
            "name": name,
            "title": str(getattr(info, "title", name) or name),
            "source_id": _int(getattr(info, "source_id", 0)),
            "secret": "",
            "secret_updated_at": "",
            "secret_error": "",
        }

    def _fresh(self) -> Dict[str, Any]:
        state: Dict[str, Any] = {
            "version": VAULT_STORE_VERSION,
            "providers": {},
            "projects": {},
            "idempotency": [],
            "audit": [],
            "updated_at": "",
        }
        for name in PROVIDER_ORDER:
            state["providers"][name] = self._default_provider(name)
        return state

    def _normalize_project(self, pid: str, raw: Dict[str, Any]) -> Dict[str, Any]:
        usage = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
        today = usage.get("today") if isinstance(usage.get("today"), dict) else {}
        tasks_raw = usage.get("tasks") if isinstance(usage.get("tasks"), dict) else {}
        tasks: Dict[str, Any] = {}
        for name, item in tasks_raw.items():
            if isinstance(item, dict):
                tasks[str(name)] = {
                    "requests": _int(item.get("requests")),
                    "total_tokens": _int(item.get("total_tokens")),
                }
        history = usage.get("history")
        limits_raw = raw.get("limits") if isinstance(raw.get("limits"), dict) else {}
        limits: Dict[str, int] = {}
        for field in LIMIT_FIELDS:
            value = _int(limits_raw.get(field))
            if value > 0:
                limits[field] = value
        scopes_raw = raw.get("scopes")
        scopes = (
            [str(s) for s in scopes_raw if str(s) in DEFAULT_SCOPES]
            if isinstance(scopes_raw, list)
            else list(DEFAULT_SCOPES)
        )
        if not scopes:
            scopes = list(DEFAULT_SCOPES)
        return {
            "project_id": pid,
            "name": str(raw.get("name") or ""),
            "status": "revoked" if str(raw.get("status") or "") == "revoked" else "active",
            "token_prefix": str(raw.get("token_prefix") or ""),
            "token_salt": str(raw.get("token_salt") or ""),
            "token_hash": str(raw.get("token_hash") or ""),
            "scopes": scopes,
            "limits": limits,
            "created_at": str(raw.get("created_at") or ""),
            "expires_at": float(raw.get("expires_at") or 0.0),
            "rotated_at": str(raw.get("rotated_at") or ""),
            "revoked_at": str(raw.get("revoked_at") or ""),
            "updated_at": str(raw.get("updated_at") or ""),
            "usage": {
                "requests": _int(usage.get("requests")),
                "errors": _int(usage.get("errors")),
                "tokens": _clean_usage(usage.get("tokens")),
                "today": {
                    "day": str(today.get("day") or ""),
                    "requests": _int(today.get("requests")),
                    "tokens": _int(today.get("tokens")),
                },
                "tasks": tasks,
                "history": (
                    [
                        item for item in history if isinstance(item, dict)
                    ][-VAULT_HISTORY_KEPT:]
                    if isinstance(history, list)
                    else []
                ),
                "last_request_at": str(usage.get("last_request_at") or ""),
            },
        }

    def _normalize(self, stored: Any) -> Dict[str, Any]:
        state = self._fresh()
        if not isinstance(stored, dict):
            return state
        providers = stored.get("providers")
        if isinstance(providers, dict):
            for name in PROVIDER_ORDER:
                raw = providers.get(name)
                if isinstance(raw, dict):
                    target = state["providers"][name]
                    target["secret"] = str(raw.get("secret") or "")
                    target["secret_updated_at"] = str(raw.get("secret_updated_at") or "")
                    target["secret_error"] = str(raw.get("secret_error") or "")
        projects = stored.get("projects")
        if isinstance(projects, dict):
            for pid, raw in projects.items():
                if isinstance(raw, dict):
                    state["projects"][str(pid)] = self._normalize_project(str(pid), raw)
        idem = stored.get("idempotency")
        if isinstance(idem, list):
            state["idempotency"] = [
                item for item in idem if isinstance(item, dict)
            ][-VAULT_IDEMPOTENCY_KEPT:]
        audit = stored.get("audit")
        if isinstance(audit, list):
            state["audit"] = [
                item for item in audit if isinstance(item, dict)
            ][-VAULT_AUDIT_KEPT:]
        state["updated_at"] = str(stored.get("updated_at") or "")
        return state

    async def _load(self) -> Dict[str, Any]:
        stored = await self.cache.get_json(self.settings.redis_prefix + VAULT_STORE_KEY)
        if isinstance(stored, dict):
            state = self._normalize(stored)
            self._memory = state
            return state
        if isinstance(self._memory.get("projects"), dict):
            return self._memory
        return self._fresh()

    async def _save(self, state: Dict[str, Any]) -> None:
        state["updated_at"] = _now()
        self._memory = state
        await self.cache.set_json(
            self.settings.redis_prefix + VAULT_STORE_KEY, state, ttl=0
        )

    def _audit(self, state: Dict[str, Any], actor: str, action: str, detail: str = "") -> None:
        audit = state.get("audit")
        if not isinstance(audit, list):
            audit = []
            state["audit"] = audit
        audit.append(
            {
                "at": _now(),
                "actor": str(actor)[:80],
                "action": str(action)[:60],
                "detail": redact_secrets(detail)[:200],
            }
        )
        del audit[:-VAULT_AUDIT_KEPT]

    def _empty_usage_block(self) -> Dict[str, Any]:
        return {
            "requests": 0,
            "errors": 0,
            "tokens": _empty_usage(),
            "today": {"day": "", "requests": 0, "tokens": 0},
            "tasks": {},
            "history": [],
            "last_request_at": "",
        }

    # -- provider registry and encrypted secret manager -------------------
    def _ensure_provider(self, state: Dict[str, Any], name: str) -> Dict[str, Any]:
        providers = state.get("providers")
        if not isinstance(providers, dict):
            providers = {}
            state["providers"] = providers
        record = providers.get(name)
        if not isinstance(record, dict):
            record = self._default_provider(name)
            providers[name] = record
        for key, value in self._default_provider(name).items():
            record.setdefault(key, value)
        return record

    def _stored_provider_keys(self, state: Dict[str, Any]) -> Dict[str, str]:
        """Decrypt every stored provider key (never raises, never logs a value)."""
        keys: Dict[str, str] = {}
        providers = state.get("providers")
        if not isinstance(providers, dict):
            return keys
        for name in PROVIDER_ORDER:
            record = providers.get(name)
            if not isinstance(record, dict):
                continue
            encrypted = str(record.get("secret") or "")
            if not encrypted:
                continue
            plain = self.secrets.decrypt(encrypted)
            if plain:
                record["secret_error"] = ""
                keys[name] = plain
            else:
                record["secret_error"] = (
                    "master_key_missing"
                    if not self.secrets.configured
                    else "decrypt_failed"
                )
        return keys

    async def provider_keys(self) -> Dict[str, str]:
        async with self._lock:
            state = await self._load()
            return self._stored_provider_keys(state)

    async def set_provider_key(self, provider: str, api_key: str) -> Dict[str, Any]:
        name = (provider or "").strip().lower()
        if name not in PROVIDER_ORDER:
            raise VaultError(404, "unknown_provider")
        value = (api_key or "").strip()
        if len(value) < 8 or len(value) > 400 or any(ch.isspace() for ch in value):
            raise VaultError(400, "invalid_request")
        if not self.secrets.configured:
            raise VaultError(503, "master_key_required")
        encrypted = self.secrets.encrypt(value)
        async with self._lock:
            state = await self._load()
            record = self._ensure_provider(state, name)
            record["secret"] = encrypted
            record["secret_error"] = ""
            record["secret_updated_at"] = _now()
            self._audit(state, "admin", "provider_key_set", name)
            await self._save(state)
        return {
            "ok": True,
            "provider": name,
            "stored": True,
            "encrypted": True,
            "rotated_at": record["secret_updated_at"],
        }

    async def clear_provider_key(self, provider: str) -> Dict[str, Any]:
        name = (provider or "").strip().lower()
        if name not in PROVIDER_ORDER:
            raise VaultError(404, "unknown_provider")
        async with self._lock:
            state = await self._load()
            record = self._ensure_provider(state, name)
            had = bool(str(record.get("secret") or ""))
            record["secret"] = ""
            record["secret_error"] = ""
            record["secret_updated_at"] = _now()
            self._audit(state, "admin", "provider_key_cleared", name)
            await self._save(state)
        return {"ok": True, "provider": name, "stored": False, "had_secret": had}

    async def check_provider(self, provider: str) -> Dict[str, Any]:
        """Verify one provider independently (auth + GET /models + balance)."""
        name = (provider or "").strip().lower()
        if name not in PROVIDER_ORDER:
            raise VaultError(404, "unknown_provider")
        provider_obj = getattr(self.reservoir, "providers", {}).get(name)
        if provider_obj is None:
            raise VaultError(404, "unknown_provider")
        keys = await self.provider_keys()
        secret = str(keys.get(name) or "").strip()
        env_configured = bool(getattr(provider_obj, "configured", False))
        source = "vault" if secret else ("environment" if env_configured else "none")
        discovery = await provider_obj.discover(key=secret or None)
        if name == "nvidia":
            balance, note = await provider_obj.balance()
        else:
            balance, note = await provider_obj.balance(key=secret or None)
        return {
            "ok": bool(discovery.get("ok")),
            "provider": name,
            "configured": source != "none",
            "key_source": source,
            "status": _int(discovery.get("status")),
            "listed": _int(discovery.get("count")),
            "error_class": str(discovery.get("error_class") or ""),
            "error": redact_secrets(str(discovery.get("error") or ""))[:200],
            "balance": balance,
            "balance_note": str(note or ""),
            "checked_at": _now(),
        }

    # -- projects and credentials ----------------------------------------
    def _clean_scopes(self, scopes: Optional[List[str]]) -> List[str]:
        if scopes is None:
            return list(DEFAULT_SCOPES)
        cleaned: List[str] = []
        for scope in scopes:
            name = str(scope or "").strip().lower()
            if name not in DEFAULT_SCOPES:
                raise VaultError(400, "invalid_request")
            if name not in cleaned:
                cleaned.append(name)
        if not cleaned:
            raise VaultError(400, "invalid_request")
        return cleaned

    def _clean_limits(self, limits: Optional[Dict[str, Any]]) -> Dict[str, int]:
        if limits is None:
            return {}
        if not isinstance(limits, dict):
            raise VaultError(400, "invalid_request")
        cleaned: Dict[str, int] = {}
        for field, raw in limits.items():
            if field not in LIMIT_FIELDS:
                raise VaultError(400, "invalid_request")
            value = _int(raw)
            if value < 1:
                raise VaultError(400, "invalid_request")
            cleaned[field] = value
        return cleaned

    def _ensure_project(self, state: Dict[str, Any], project_id: str) -> Dict[str, Any]:
        projects = state.get("projects")
        project = projects.get(project_id) if isinstance(projects, dict) else None
        if not isinstance(project, dict):
            raise VaultError(404, "unknown_project")
        return project

    def _project_view(self, project: Dict[str, Any]) -> Dict[str, Any]:
        usage = project.get("usage") if isinstance(project.get("usage"), dict) else {}
        tokens = usage.get("tokens") if isinstance(usage.get("tokens"), dict) else {}
        return {
            "project_id": str(project.get("project_id") or ""),
            "name": str(project.get("name") or ""),
            "status": str(project.get("status") or ""),
            "token_prefix": str(project.get("token_prefix") or ""),
            "scopes": list(project.get("scopes") or []),
            "limits": dict(project.get("limits") or {}),
            "created_at": str(project.get("created_at") or ""),
            "expires_at": _iso(float(project.get("expires_at") or 0.0)),
            "rotated_at": str(project.get("rotated_at") or ""),
            "revoked_at": str(project.get("revoked_at") or ""),
            "requests": _int(usage.get("requests")),
            "errors": _int(usage.get("errors")),
            "total_tokens": _int(tokens.get("total_tokens")),
            "last_request_at": str(usage.get("last_request_at") or ""),
        }

    async def create_project(
        self,
        project_id: str,
        name: str = "",
        scopes: Optional[List[str]] = None,
        limits: Optional[Dict[str, Any]] = None,
        ttl_s: Optional[int] = None,
    ) -> Dict[str, Any]:
        pid = (project_id or "").strip().lower()
        if not _PROJECT_RE.match(pid):
            raise VaultError(400, "invalid_request")
        chosen_scopes = self._clean_scopes(scopes)
        clean_limits = self._clean_limits(limits)
        ttl = (
            int(ttl_s)
            if ttl_s is not None
            else int(self.settings.vault_default_credential_ttl_s)
        )
        if ttl < 60 or ttl > 10 * 365 * 24 * 3600:
            raise VaultError(400, "invalid_request")
        now = time.time()
        credential = CREDENTIAL_PREFIX + secrets.token_urlsafe(32)
        salt = secrets.token_hex(16)
        async with self._lock:
            state = await self._load()
            projects = state.get("projects")
            if not isinstance(projects, dict):
                projects = {}
                state["projects"] = projects
            if pid in projects:
                raise VaultError(409, "project_exists")
            if len(projects) >= max(1, int(self.settings.vault_store_max_projects)):
                raise VaultError(409, "project_limit")
            projects[pid] = {
                "project_id": pid,
                "name": (name or "").strip()[:120],
                "status": "active",
                "token_prefix": credential[:12],
                "token_salt": salt,
                "token_hash": _hash_token(salt, credential),
                "scopes": chosen_scopes,
                "limits": clean_limits,
                "created_at": _now(),
                "expires_at": now + ttl,
                "rotated_at": "",
                "revoked_at": "",
                "updated_at": _now(),
                "usage": self._empty_usage_block(),
            }
            self._audit(state, "admin", "project_created", pid)
            await self._save(state)
        return {
            "ok": True,
            "project_id": pid,
            "credential": credential,
            "token_prefix": credential[:12],
            "scopes": chosen_scopes,
            "limits": clean_limits,
            "expires_at": _iso(now + ttl),
            "note": "The credential is shown once; store it as the project's own secret.",
        }

    async def list_projects(self) -> List[Dict[str, Any]]:
        async with self._lock:
            state = await self._load()
            projects = state.get("projects")
            if not isinstance(projects, dict):
                return []
            return [
                self._project_view(item)
                for item in projects.values()
                if isinstance(item, dict)
            ]

    async def rotate_project(self, project_id: str) -> Dict[str, Any]:
        pid = (project_id or "").strip().lower()
        credential = CREDENTIAL_PREFIX + secrets.token_urlsafe(32)
        salt = secrets.token_hex(16)
        async with self._lock:
            state = await self._load()
            project = self._ensure_project(state, pid)
            project["token_prefix"] = credential[:12]
            project["token_salt"] = salt
            project["token_hash"] = _hash_token(salt, credential)
            project["rotated_at"] = _now()
            project["updated_at"] = _now()
            self._audit(state, "admin", "project_rotated", pid)
            await self._save(state)
            rotated_at = project["rotated_at"]
        return {
            "ok": True,
            "project_id": pid,
            "credential": credential,
            "token_prefix": credential[:12],
            "rotated_at": rotated_at,
            "note": "The previous credential stops working now; the new one is shown once.",
        }

    async def revoke_project(self, project_id: str) -> Dict[str, Any]:
        pid = (project_id or "").strip().lower()
        async with self._lock:
            state = await self._load()
            project = self._ensure_project(state, pid)
            project["status"] = "revoked"
            project["revoked_at"] = _now()
            project["updated_at"] = _now()
            self._audit(state, "admin", "project_revoked", pid)
            await self._save(state)
            revoked_at = project["revoked_at"]
        return {"ok": True, "project_id": pid, "status": "revoked", "revoked_at": revoked_at}

    def _redis_scope(self) -> str:
        """Whether the configured Redis URL points at this container or outside it."""
        try:
            host = (urlparse(str(self.settings.redis_url or "")).hostname or "").lower()
        except Exception:  # noqa: BLE001 - a malformed URL is treated as loopback
            host = ""
        return "loopback" if host in ("", "127.0.0.1", "localhost", "::1") else "external"

    async def admin_status(self) -> Dict[str, Any]:
        async with self._lock:
            state = await self._load()
            keys = self._stored_provider_keys(state)
            providers: List[Dict[str, Any]] = []
            for name in PROVIDER_ORDER:
                record = self._ensure_provider(state, name)
                provider_obj = getattr(self.reservoir, "providers", {}).get(name)
                env_configured = bool(getattr(provider_obj, "configured", False))
                stored = bool(str(record.get("secret") or ""))
                providers.append(
                    {
                        "provider": name,
                        "title": str(record.get("title") or name),
                        "source_id": _int(record.get("source_id")),
                        "configured": env_configured or bool(keys.get(name)),
                        "key_source": (
                            "vault"
                            if keys.get(name)
                            else ("environment" if env_configured else "none")
                        ),
                        "stored_secret": stored,
                        "secret_error": str(record.get("secret_error") or ""),
                        "secret_updated_at": str(record.get("secret_updated_at") or ""),
                    }
                )
            projects = [
                self._project_view(item)
                for item in (state.get("projects") or {}).values()
                if isinstance(item, dict)
            ]
            audit = list(state.get("audit") or [])
            idem = len(state.get("idempotency") or [])
        health = await self.reservoir.health_summary()
        return {
            "ok": True,
            "secret_storage": (
                "encrypted-at-rest" if self.secrets.configured else "environment-only"
            ),
            "master_key_configured": self.secrets.configured,
            "store_persistence": (
                "redis" if getattr(self.cache, "redis_ok", False) else "memory-fallback"
            ),
            "store_redis_scope": self._redis_scope(),
            "providers": providers,
            "projects": projects,
            "idempotency_entries": idem,
            "audit": audit[-20:],
            "health": health,
            "checked_at": _now(),
        }

    # -- authentication and authorization --------------------------------
    async def authenticate(self, authorization: Optional[str]) -> Dict[str, Any]:
        header = (authorization or "").strip()
        if not header:
            raise VaultError(401, "credential_required")
        scheme, _, rest = header.partition(" ")
        if scheme.lower() != "bearer" or not rest.strip():
            raise VaultError(401, "credential_required")
        token = rest.strip()
        if not token.startswith(CREDENTIAL_PREFIX) or len(token) > 200:
            raise VaultError(401, "credential_invalid")
        async with self._lock:
            state = await self._load()
            projects = state.get("projects")
            matched: Optional[Dict[str, Any]] = None
            if isinstance(projects, dict):
                for item in projects.values():
                    if not isinstance(item, dict):
                        continue
                    prefix = str(item.get("token_prefix") or "")
                    stored = str(item.get("token_hash") or "")
                    salt = str(item.get("token_salt") or "")
                    if not prefix or not stored or not token.startswith(prefix):
                        continue
                    candidate = _hash_token(salt, token)
                    if hmac.compare_digest(candidate, stored):
                        matched = dict(item)
                        break
            if matched is None:
                raise VaultError(401, "credential_invalid")
            if str(matched.get("status") or "") != "active":
                raise VaultError(401, "credential_revoked")
            expires = float(matched.get("expires_at") or 0.0)
            if expires and expires <= time.time():
                raise VaultError(401, "credential_expired")
            return matched

    def require_scope(self, project: Dict[str, Any], scope: str) -> None:
        scopes = project.get("scopes") if isinstance(project.get("scopes"), list) else []
        if scope not in scopes:
            raise VaultError(403, "credential_scope")

    def require_project(self, project: Dict[str, Any], project_id: Optional[str]) -> str:
        own = str(project.get("project_id") or "")
        if project_id is not None:
            wanted = str(project_id).strip().lower()
            if wanted != own:
                raise VaultError(403, "project_mismatch")
        return own

    def require_tls(self, request: Any) -> None:
        if not bool(self.settings.vault_require_tls):
            return
        headers = getattr(request, "headers", None) or {}
        proto = str(headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        url = getattr(request, "url", None)
        scheme = str(getattr(url, "scheme", "") or "").lower()
        if scheme == "https" or proto == "https":
            return
        raise VaultError(403, "tls_required")

    # -- limits, quotas and usage ----------------------------------------
    def _limits_for(self, project: Dict[str, Any]) -> Dict[str, int]:
        raw = project.get("limits") if isinstance(project.get("limits"), dict) else {}

        def pick(field: str, default: Any) -> int:
            value = _int(raw.get(field))
            return value if value > 0 else max(1, int(default))

        return {
            "requests_per_minute": pick(
                "requests_per_minute", self.settings.vault_requests_per_minute
            ),
            "requests_per_day": pick(
                "requests_per_day", self.settings.vault_requests_per_day
            ),
            "tokens_per_day": pick(
                "tokens_per_day", self.settings.vault_tokens_per_day
            ),
        }

    def _roll_day(self, usage: Dict[str, Any], day: str) -> None:
        today = usage.get("today")
        if not isinstance(today, dict):
            today = {}
            usage["today"] = today
        if str(today.get("day") or "") != day:
            today["day"] = day
            today["requests"] = 0
            today["tokens"] = 0

    async def admit(self, project_id: str) -> Dict[str, int]:
        """Enforce rate limit and daily quotas, then count the request."""
        async with self._lock:
            state = await self._load()
            project = self._ensure_project(state, project_id)
            limits = self._limits_for(project)
            now = time.time()
            usage = project.get("usage")
            if not isinstance(usage, dict):
                usage = self._empty_usage_block()
                project["usage"] = usage
            self._roll_day(usage, _utc_day(now))
            today = usage["today"]
            if _int(today.get("requests")) >= limits["requests_per_day"]:
                raise VaultError(429, "quota_exceeded")
            if _int(today.get("tokens")) >= limits["tokens_per_day"]:
                raise VaultError(429, "quota_exceeded")
            minute_key = (
                f"{self.settings.redis_prefix}{VAULT_RATE_PREFIX}{project_id}"
                f":{int(now // 60)}"
            )
            count = await self.cache.incr(minute_key, 120)
            if count > limits["requests_per_minute"]:
                raise VaultError(429, "rate_limited")
            today["requests"] = _int(today.get("requests")) + 1
            usage["requests"] = _int(usage.get("requests")) + 1
            usage["last_request_at"] = _now()
            project["updated_at"] = _now()
            await self._save(state)
            return limits

    async def record_outcome(
        self,
        project_id: str,
        *,
        request_id: str,
        task: str,
        status: str,
        error_code: str,
        usage: Dict[str, Any],
        elapsed_ms: int,
    ) -> None:
        async with self._lock:
            state = await self._load()
            projects = state.get("projects")
            project = projects.get(project_id) if isinstance(projects, dict) else None
            if not isinstance(project, dict):
                return
            record = project.get("usage")
            if not isinstance(record, dict):
                record = self._empty_usage_block()
                project["usage"] = record
            self._roll_day(record, _utc_day())
            exact = _clean_usage(usage)
            totals = record.get("tokens")
            if not isinstance(totals, dict):
                totals = _empty_usage()
            for name in USAGE_FIELDS:
                totals[name] = _int(totals.get(name)) + _int(exact.get(name))
            record["tokens"] = totals
            total_tokens = _int(exact.get("total_tokens"))
            record["today"]["tokens"] = _int(record["today"].get("tokens")) + total_tokens
            if status != "ok":
                record["errors"] = _int(record.get("errors")) + 1
            tasks = record.get("tasks")
            if not isinstance(tasks, dict):
                tasks = {}
                record["tasks"] = tasks
            task_rec = tasks.get(task)
            if not isinstance(task_rec, dict):
                task_rec = {"requests": 0, "total_tokens": 0}
                tasks[task] = task_rec
            task_rec["requests"] = _int(task_rec.get("requests")) + 1
            task_rec["total_tokens"] = _int(task_rec.get("total_tokens")) + total_tokens
            history = record.get("history")
            if not isinstance(history, list):
                history = []
                record["history"] = history
            history.append(
                {
                    "request_id": request_id,
                    "at": _now(),
                    "task": task,
                    "status": status,
                    "elapsed_ms": max(0, int(elapsed_ms)),
                    "total_tokens": total_tokens,
                    "error_code": str(error_code or ""),
                }
            )
            del history[:-VAULT_HISTORY_KEPT]
            project["updated_at"] = _now()
            await self._save(state)

    # -- request validation, idempotency and private routing --------------
    def parse_execute(self, payload: Any) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            raise VaultError(400, "invalid_request")
        raw_pid = payload.get("project_id")
        if not isinstance(raw_pid, str) or not _PROJECT_RE.match(raw_pid.strip().lower()):
            raise VaultError(400, "invalid_request")
        project_id = raw_pid.strip().lower()
        raw_task = payload.get("task", "chat")
        if not isinstance(raw_task, str) or raw_task.strip().lower() not in PUBLIC_TASKS:
            raise VaultError(400, "invalid_request")
        task = raw_task.strip().lower()
        preferences: List[str] = []
        raw_prefs = payload.get("model_preferences")
        if raw_prefs is not None:
            if not isinstance(raw_prefs, list) or len(raw_prefs) > 8:
                raise VaultError(400, "invalid_request")
            for item in raw_prefs:
                if not isinstance(item, str):
                    raise VaultError(400, "invalid_request")
                name = item.strip().lower()
                if name not in PUBLIC_PREFERENCES:
                    raise VaultError(400, "invalid_request")
                if name not in preferences:
                    preferences.append(name)
        raw_input = payload.get("input")
        if isinstance(raw_input, str):
            text = raw_input
        elif isinstance(raw_input, dict):
            candidate = raw_input.get("text", raw_input.get("prompt"))
            if not isinstance(candidate, str):
                raise VaultError(400, "invalid_request")
            text = candidate
        else:
            raise VaultError(400, "invalid_request")
        if not text.strip():
            raise VaultError(400, "invalid_request")
        max_input = max(1, int(self.settings.vault_max_input_chars))
        if len(text) > max_input:
            raise VaultError(413, "request_too_large")
        params_raw = payload.get("generation_parameters")
        if params_raw is None:
            params_raw = {}
        if not isinstance(params_raw, dict):
            raise VaultError(400, "invalid_request")
        max_tokens: Optional[int] = None
        if params_raw.get("max_tokens") is not None:
            value = params_raw.get("max_tokens")
            cap = max(16, int(self.settings.vault_max_output_tokens))
            if isinstance(value, bool) or not isinstance(value, int) or value < 16 or value > cap:
                raise VaultError(400, "invalid_request")
            max_tokens = int(value)
        language: Optional[str] = None
        if params_raw.get("language") is not None:
            value = params_raw.get("language")
            if not isinstance(value, str) or len(value) > 12:
                raise VaultError(400, "invalid_request")
            language = value.strip() or None
        timeout: Optional[float] = None
        if params_raw.get("timeout") is not None:
            value = params_raw.get("timeout")
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or value < 0.5
                or value > 120
            ):
                raise VaultError(400, "invalid_request")
            timeout = float(value)
        return {
            "project_id": project_id,
            "task": task,
            "preferences": preferences,
            "input": text,
            "max_tokens": max_tokens,
            "language": language,
            "timeout": timeout,
        }

    def fingerprint(self, parsed: Dict[str, Any]) -> str:
        canonical = json.dumps(
            {
                "project_id": parsed["project_id"],
                "task": parsed["task"],
                "preferences": parsed["preferences"],
                "input": parsed["input"],
                "max_tokens": parsed["max_tokens"],
                "language": parsed["language"],
                "timeout": parsed["timeout"],
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def check_idempotency_key(self, raw: Optional[str]) -> Optional[str]:
        if raw is None:
            return None
        key = str(raw).strip()
        if not key:
            return None
        if not _IDEMPOTENCY_RE.match(key):
            raise VaultError(400, "invalid_request")
        return key

    async def idempotency_lookup(
        self, project_id: str, key: str, fingerprint: str
    ) -> Optional[Dict[str, Any]]:
        cutoff = time.time() - max(1, int(self.settings.vault_idempotency_ttl_s))
        async with self._lock:
            state = await self._load()
            entries = state.get("idempotency")
            if not isinstance(entries, list):
                entries = []
            kept = [
                item
                for item in entries
                if isinstance(item, dict) and float(item.get("at") or 0.0) >= cutoff
            ]
            if len(kept) != len(entries):
                state["idempotency"] = kept
                await self._save(state)
            for item in kept:
                if item.get("project_id") == project_id and item.get("key") == key:
                    if str(item.get("fingerprint") or "") != fingerprint:
                        raise VaultError(409, "idempotency_conflict")
                    return item
            return None

    async def store_idempotency(
        self,
        project_id: str,
        key: str,
        fingerprint: str,
        http_status: int,
        body: Dict[str, Any],
    ) -> None:
        async with self._lock:
            state = await self._load()
            entries = state.get("idempotency")
            if not isinstance(entries, list):
                entries = []
                state["idempotency"] = entries
            entries.append(
                {
                    "project_id": project_id,
                    "key": key,
                    "fingerprint": fingerprint,
                    "at": time.time(),
                    "http_status": int(http_status),
                    "body": body,
                }
            )
            del entries[:-VAULT_IDEMPOTENCY_KEPT]
            await self._save(state)

    def _internal_task(self, task: str, preferences: List[str]) -> str:
        wanted = (task or "chat").strip().lower()
        if wanted in ("reasoning", "visible"):
            return wanted
        if "visible" in preferences:
            return "visible"
        if "reasoning" in preferences:
            return "reasoning"
        return "chat"

    def public_error_code(self, error: str) -> str:
        key = (error or "").strip().lower()
        return _RESERVOIR_ERROR_CODES.get(key, "upstream_error")

    async def run_private(self, parsed: Dict[str, Any], request_id: str) -> Dict[str, Any]:
        """Run one request through the private routing engine and sanitize it."""
        task = self._internal_task(parsed["task"], parsed["preferences"])
        keys = await self.provider_keys()
        result = await self.reservoir.run(
            prompt=parsed["input"],
            language=parsed["language"] or "en",
            provider="auto",
            model=None,
            task=task,
            max_tokens=parsed["max_tokens"],
            failover=True,
            timeout=parsed["timeout"],
            key=None,
            provider_keys=keys,
        )
        usage = _clean_usage(result.get("usage"))
        if result.get("ok"):
            text = str(result.get("text") or "")
            result_obj = {
                "text": text,
                "visible_chars": _int(result.get("visible_chars")) or len(text),
                "reasoning_only": bool(result.get("reasoning_only")),
                "finish_reason": str(result.get("finish_reason") or ""),
            }
            return {
                "status": "ok",
                "result": result_obj,
                "usage_metadata": usage,
                "error_code": "",
            }
        code = self.public_error_code(str(result.get("error") or ""))
        return {
            "status": "error",
            "result": None,
            "usage_metadata": usage,
            "error_code": code,
        }

    # -- public views (no provider, model, key or routing decision) ------
    def public_models(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "tasks": list(PUBLIC_TASKS),
            "preferences": list(PUBLIC_PREFERENCES),
            "limits": {
                "max_input_chars": int(self.settings.vault_max_input_chars),
                "max_output_tokens": int(self.settings.vault_max_output_tokens),
            },
            "note": (
                "Tasks and preferences are capability names, not model or provider "
                "names. The status endpoint reports which tasks have a model with "
                "live evidence; nothing is reported available without it."
            ),
        }

    async def _capability_states(self) -> Dict[str, Any]:
        state = await self.reservoir.health.load()
        keys = await self.provider_keys()
        now = time.time()
        providers = getattr(self.reservoir, "providers", {})
        states: Dict[str, str] = {}
        any_configured = False
        for task in PUBLIC_TASKS:
            has_key_any = False
            available = False
            unverified = False
            for pname in PROVIDER_ORDER:
                provider_obj = providers.get(pname)
                if provider_obj is None:
                    continue
                has_key = bool(getattr(provider_obj, "configured", False)) or bool(
                    str(keys.get(pname) or "").strip()
                )
                if not has_key:
                    continue
                has_key_any = True
                try:
                    models = provider_obj.routes(task)
                except Exception:  # noqa: BLE001 - a provider never breaks status
                    models = []
                for model in models or []:
                    entry = self.reservoir.health.peek(state, pname, model)
                    status = str(entry.get("status") or "unverified")
                    if status == "healthy" and self.reservoir.health.eligible(
                        state, pname, model, now
                    ):
                        available = True
                    elif status == "unverified":
                        unverified = True
            if not has_key_any:
                states[task] = "not_configured"
            elif available:
                any_configured = True
                states[task] = "available"
            elif unverified:
                any_configured = True
                states[task] = "unverified"
            else:
                any_configured = True
                states[task] = "unavailable"
        if not any_configured:
            for task in PUBLIC_TASKS:
                states[task] = "not_configured"
        return {"configured": any_configured, "tasks": states}

    async def public_status(self, project: Dict[str, Any]) -> Dict[str, Any]:
        capabilities = await self._capability_states()
        state = await self.reservoir.health.load()
        keys = await self.provider_keys()
        now = time.time()
        counts = {"available": 0, "unverified": 0, "degraded": 0, "unavailable": 0}
        providers = getattr(self.reservoir, "providers", {})
        for pname in PROVIDER_ORDER:
            provider_obj = providers.get(pname)
            if provider_obj is None:
                continue
            has_key = bool(getattr(provider_obj, "configured", False)) or bool(
                str(keys.get(pname) or "").strip()
            )
            if not has_key:
                continue
            models: List[str] = []
            for task in PUBLIC_TASKS:
                try:
                    for model in provider_obj.routes(task) or []:
                        if model not in models:
                            models.append(model)
                except Exception:  # noqa: BLE001
                    continue
            for model in models:
                entry = self.reservoir.health.peek(state, pname, model)
                status = str(entry.get("status") or "unverified")
                if status == "healthy" and self.reservoir.health.eligible(
                    state, pname, model, now
                ):
                    counts["available"] += 1
                elif status in ("degraded", "unavailable"):
                    counts[status] += 1
                else:
                    counts["unverified"] += 1
        tasks = capabilities["tasks"]
        values = list(tasks.values())
        if not capabilities["configured"]:
            overall = "not_configured"
            provider_health = "not_configured"
        elif any(value == "available" for value in values):
            overall = "available"
            provider_health = (
                "ok" if counts["degraded"] == 0 and counts["unavailable"] == 0 else "degraded"
            )
        elif any(value == "unverified" for value in values):
            overall = "unverified"
            provider_health = "degraded"
        else:
            overall = "unavailable"
            provider_health = "unavailable"
        limits = self._limits_for(project)
        usage = project.get("usage") if isinstance(project.get("usage"), dict) else {}
        today = usage.get("today") if isinstance(usage.get("today"), dict) else {}
        day = _utc_day()
        today_requests = (
            _int(today.get("requests")) if str(today.get("day") or "") == day else 0
        )
        today_tokens = (
            _int(today.get("tokens")) if str(today.get("day") or "") == day else 0
        )
        return {
            "ok": True,
            "status": overall,
            "states": {
                "provider_api": "configured" if capabilities["configured"] else "not_configured",
                "provider_health": provider_health,
                "model_availability": counts,
                "capabilities": tasks,
            },
            "project": {
                "project_id": str(project.get("project_id") or ""),
                "expires_at": _iso(float(project.get("expires_at") or 0.0)),
                "scopes": list(project.get("scopes") or []),
            },
            "limits": limits,
            "usage_today": {
                "day": day,
                "requests": today_requests,
                "tokens": today_tokens,
                "requests_remaining": max(0, limits["requests_per_day"] - today_requests),
                "tokens_remaining": max(0, limits["tokens_per_day"] - today_tokens),
            },
            "checked_at": _now(),
        }

    def public_usage(self, project: Dict[str, Any]) -> Dict[str, Any]:
        project_id = str(project.get("project_id") or "")
        limits = self._limits_for(project)
        usage = project.get("usage") if isinstance(project.get("usage"), dict) else {}
        totals = _clean_usage(usage.get("tokens"))
        day = _utc_day()
        today = usage.get("today") if isinstance(usage.get("today"), dict) else {}
        today_requests = (
            _int(today.get("requests")) if str(today.get("day") or "") == day else 0
        )
        today_tokens = (
            _int(today.get("tokens")) if str(today.get("day") or "") == day else 0
        )
        history = usage.get("history") if isinstance(usage.get("history"), list) else []
        tasks = usage.get("tasks") if isinstance(usage.get("tasks"), dict) else {}
        return {
            "ok": True,
            "project_id": project_id,
            "usage": {
                "requests": _int(usage.get("requests")),
                "errors": _int(usage.get("errors")),
                "tokens": totals,
                "today": {"day": day, "requests": today_requests, "tokens": today_tokens},
                "tasks": tasks,
                "history": [
                    {
                        "request_id": str(item.get("request_id") or ""),
                        "at": str(item.get("at") or ""),
                        "task": str(item.get("task") or ""),
                        "status": str(item.get("status") or ""),
                        "elapsed_ms": _int(item.get("elapsed_ms")),
                        "total_tokens": _int(item.get("total_tokens")),
                        "error_code": str(item.get("error_code") or ""),
                    }
                    for item in history[-VAULT_HISTORY_KEPT:]
                    if isinstance(item, dict)
                ],
                "last_request_at": str(usage.get("last_request_at") or ""),
            },
            "limits": limits,
            "period": "all-time counters and today (UTC) window",
        }


def new_request_id() -> str:
    return "req_" + uuid.uuid4().hex
