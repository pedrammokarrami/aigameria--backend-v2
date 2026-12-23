"""Token providers behind the Free Tokens Repository («مخزن توکن‌های رایگان»).

Source #1 is DeepSeek: the newest DeepSeek model (``deepseek-flash``) with
thinking enabled and DeepSeek's own server-side web tools
(``deepseek_web_search`` + ``deepseek_read_url``).

Source #2 is NVIDIA (``https://integrate.api.nvidia.com``, the
build.nvidia.com OpenAI-compatible API). Only the 7 models that passed the
2026-12-22 verification test are active; the other 26 models the account
listed stay in a separate diagnostic registry and are never auto-routed.

Both providers report exact counters parsed from the provider's own ``usage``
object: ``prompt_tokens``, ``completion_tokens``, ``reasoning_tokens``,
``cached_tokens`` and ``total_tokens``. ``cached_tokens`` is a subset of
``prompt_tokens`` and ``reasoning_tokens`` is a subset of
``completion_tokens``: they are reported next to them, never added on top, so
the reported total is never prompt + completion + cached + reasoning.
"""

from __future__ import annotations

import asyncio
import datetime as _datetime
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import httpx

from .cache import ResponseCache
from .config import Settings
from .utils import collapse, extract_json

log = logging.getLogger(__name__)

DEEPSEEK = "deepseek"
NVIDIA = "nvidia"
PROVIDER_ORDER: Tuple[str, str] = (DEEPSEEK, NVIDIA)

# Canonical usage fields, in the order the snapshot, ledger and page read them.
USAGE_FIELDS: Tuple[str, ...] = (
    "prompt_tokens",
    "completion_tokens",
    "reasoning_tokens",
    "cached_tokens",
    "total_tokens",
)
# Provider-specific counters, kept beside the usage fields (all exact ints).
EXTRA_FIELDS: Tuple[str, ...] = (
    "cache_miss_tokens",
    "searches",
    "fetches",
    "image_searches",
)
COUNTER_FIELDS: Tuple[str, ...] = USAGE_FIELDS + EXTRA_FIELDS

# ---------------------------------------------------------------------------
# Failure classification
# ---------------------------------------------------------------------------
# Persistent: the model/account state will not change by retrying soon.
PERSISTENT_CLASSES = {
    "account_404",
    "model_404",
    "endpoint_404",
    "degraded_400",
    "safety_503",
    "not_listed",
}
# Provider-level: the key/account itself is the problem (stop hammering it).
PROVIDER_LEVEL_CLASSES = {"auth", "balance", "forbidden"}
# Transient: worth failing over, retried later with an opening circuit.
TRANSIENT_CLASSES = {
    "timeout",
    "network",
    "rate_limited",
    "server_error",
    "generation_failed",
    "empty_response",
}
# A request-side error: the request itself is wrong, not the model's health.
REQUEST_CLASSES = {"invalid_request", "content_blocked"}
FAILOVER_CLASSES = PERSISTENT_CLASSES | PROVIDER_LEVEL_CLASSES | TRANSIENT_CLASSES
ALL_CLASSES = FAILOVER_CLASSES | REQUEST_CLASSES | {"not_configured"}


def _now() -> str:
    return _datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z"


def _int(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


_SECRET_KEY_RE = re.compile(r"(?i)\b(?:nvapi|sk)-[A-Za-z0-9_\-]{6,}")
_SECRET_MASK_RE = re.compile(r"(?i)(api key:\s*)\*+[A-Za-z0-9]+")


def redact_secrets(text: Any) -> str:
    """Strip provider key material from any error text before it is kept.

    Removes full key shapes (nvapi-..., sk-...) and masked echoes such as
    "Your api key: ****26ee is invalid", so logs, ledgers, health entries and
    API responses never carry a key or a key fragment.
    """
    out = str(text or "")
    out = _SECRET_KEY_RE.sub("[redacted-key]", out)
    out = _SECRET_MASK_RE.sub(r"\1[redacted]", out)
    return out


def _float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def classify_failure(status: int, error_text: str, timed_out: bool = False) -> str:
    """Which failure class a provider error belongs to (never invents one)."""
    text = (error_text or "").lower()
    status = int(status or 0)
    if timed_out:
        return "timeout"
    if status == 200:
        if "failed" in text or "error" in text:
            return "generation_failed"
        return ""
    if status == 0:
        return "network"
    if status == 401:
        return "auth"
    if status == 402:
        return "balance"
    if status == 403:
        return "forbidden"
    if status == 408:
        return "timeout"
    if status == 429:
        return "rate_limited"
    if status == 404:
        if "not found for account" in text or "not found in account" in text:
            return "account_404"
        if "page not found" in text or "404 page" in text:
            return "endpoint_404"
        return "model_404"
    if status == 400:
        if "degraded" in text:
            return "degraded_400"
        if "content" in text and "risk" in text:
            return "content_blocked"
        return "invalid_request"
    if status == 503 and "safety" in text:
        return "safety_503"
    if status >= 500:
        return "server_error"
    if 200 <= status < 300:
        return ""
    return f"http_{status}"


# ---------------------------------------------------------------------------
# Exact usage parsing
# ---------------------------------------------------------------------------
def parse_usage(provider: str, raw: Any) -> Dict[str, int]:
    """The exact counters a provider response reported, as integers.

    Reads both the OpenAI-style names (prompt_tokens / completion_tokens) and
    the Messages-style ones (input_tokens / output_tokens) and both cache
    layouts (prompt_cache_hit_tokens for DeepSeek, prompt_tokens_details.
    cached_tokens for NVIDIA). cached_tokens and reasoning_tokens are subsets:
    they never change total_tokens.
    """
    usage = {name: 0 for name in COUNTER_FIELDS}
    if not isinstance(raw, dict):
        return usage
    prompt = _int(raw.get("prompt_tokens", raw.get("input_tokens")))
    completion = _int(raw.get("completion_tokens", raw.get("output_tokens")))
    total = _int(raw.get("total_tokens"))
    if not total:
        total = prompt + completion
    completion_details = raw.get("completion_tokens_details") or raw.get(
        "output_tokens_details"
    ) or {}
    if not isinstance(completion_details, dict):
        completion_details = {}
    prompt_details = raw.get("prompt_tokens_details") or {}
    if not isinstance(prompt_details, dict):
        prompt_details = {}
    tools = raw.get("server_tool_use") or {}
    if not isinstance(tools, dict):
        tools = {}
    cached = _int(
        raw.get(
            "prompt_cache_hit_tokens",
            raw.get("cache_read_input_tokens", prompt_details.get("cached_tokens")),
        )
    )
    usage.update(
        {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": total,
            "reasoning_tokens": _int(
                completion_details.get(
                    "reasoning_tokens", completion_details.get("thinking_tokens")
                )
            ),
            "cached_tokens": cached,
            "cache_miss_tokens": _int(raw.get("prompt_cache_miss_tokens")),
            "searches": _int(
                tools.get("web_search_requests", tools.get("tool_search"))
            ),
            "fetches": _int(tools.get("web_fetch_requests", tools.get("tool_fetch"))),
            "image_searches": _int(tools.get("tool_image_search")),
        }
    )
    return usage


def add_counters(first: Dict[str, int], second: Dict[str, int]) -> Dict[str, int]:
    """Add two exact counter dicts field by field (no field is counted twice)."""
    out = {name: 0 for name in COUNTER_FIELDS}
    for name in COUNTER_FIELDS:
        out[name] = _int(first.get(name)) + _int(second.get(name))
    return out


# ---------------------------------------------------------------------------
# NVIDIA model registry
#
# Verified on 2026-12-22 with one non-streaming chat completion per model:
# max_tokens=16, temperature=0, prompt «Reply with the single word: ok».
# The baseline numbers are historical test measurements — NOT remaining quota
# and NOT available free credits.
# ---------------------------------------------------------------------------
NVIDIA_VERIFIED_AT = "2026-12-22"
NVIDIA_VERIFY_PROMPT = "Reply with the single word: ok"
NVIDIA_VERIFIED_TEST = (
    "one non-streaming chat completion, max_tokens=16, temperature=0, "
    "prompt 'Reply with the single word: ok'"
)
NVIDIA_BASELINE_NOTE = (
    "Historical test measurements from the 2026-12-22 verification run; they "
    "are NOT remaining quota and NOT available free credits."
)


def _baseline(
    prompt: int,
    completion: int,
    reasoning: int,
    cached: int,
    total: int,
    elapsed_ms: int,
    visible_reply: str,
) -> Dict[str, Any]:
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "reasoning_tokens": reasoning,
        "cached_tokens": cached,
        "total_tokens": total,
        "elapsed_ms": elapsed_ms,
        "visible_reply": visible_reply,
    }


NVIDIA_ACTIVE_MODELS: Tuple[Dict[str, Any], ...] = (
    {
        "kind": "active",
        "model": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
        "capabilities": {
            "chat": True,
            "reasoning": True,
            "visible_text": "empty_at_16_tokens",
            "streaming": "unverified",
            "vision": "unverified",
            "embeddings": False,
        },
        "baseline": _baseline(23, 16, 16, 0, 39, 415, ""),
    },
    {
        "kind": "active",
        "model": "nvidia/nemotron-3-ultra-550b-a55b",
        "capabilities": {
            "chat": True,
            "reasoning": True,
            "visible_text": "verified",
            "streaming": "unverified",
            "vision": "unverified",
            "embeddings": False,
        },
        "baseline": _baseline(23, 16, 14, 0, 39, 902, "ok"),
    },
    {
        "kind": "active",
        "model": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "capabilities": {
            "chat": True,
            "reasoning": True,
            "visible_text": "empty_at_16_tokens",
            "streaming": "unverified",
            "vision": "unverified",
            "embeddings": False,
        },
        "baseline": _baseline(23, 16, 16, 0, 39, 556, ""),
    },
    {
        "kind": "active",
        "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "capabilities": {
            "chat": True,
            "reasoning": True,
            "visible_text": "empty_at_16_tokens",
            "streaming": "unverified",
            "vision": "unverified",
            "embeddings": False,
        },
        "baseline": _baseline(23, 16, 16, 0, 39, 721, ""),
    },
    {
        "kind": "active",
        "model": "qwen/qwen4-35b-a3b",
        "capabilities": {
            "chat": True,
            "reasoning": True,
            "visible_text": "empty_at_16_tokens",
            "streaming": "unverified",
            "vision": "unverified",
            "embeddings": False,
        },
        "baseline": _baseline(29, 16, 16, 0, 45, 961, ""),
    },
    {
        "kind": "active",
        "model": "poolside/laguna-xs-2.1",
        "capabilities": {
            "chat": True,
            "reasoning": False,
            "visible_text": "verified",
            "streaming": "unverified",
            "vision": "unverified",
            "embeddings": False,
        },
        "baseline": _baseline(50, 2, 0, 48, 52, 1005, "ok"),
    },
    {
        "kind": "active",
        "model": "thinkingmachines/inkling-2-small",
        "capabilities": {
            "chat": True,
            "reasoning": True,
            "visible_text": "empty_at_16_tokens",
            "streaming": "unverified",
            "vision": "unverified",
            "embeddings": False,
        },
        "baseline": _baseline(22, 16, 14, 0, 38, 16422, ""),
    },
)

# Diagnostic registry: the other 26 models the account listed but which did not
# pass the verification. They are never auto-routed; revalidation re-checks them
# only when their cooldown is over.
NVIDIA_DIAGNOSTIC_MODELS: Tuple[Dict[str, Any], ...] = (
    # 11 account-level 404 (listed, not enabled for this account)
    {"kind": "diagnostic", "model": "google/gemma-3-12b-it", "failure_class": "account_404", "failure_status": 404, "failure_note": "Function not found for account (2026-12-22)"},
    {"kind": "diagnostic", "model": "google/gemma-3-4b-it", "failure_class": "account_404", "failure_status": 404, "failure_note": "Function not found for account (2026-12-22)"},
    {"kind": "diagnostic", "model": "nvidia/ai-synthetic-video-detector", "failure_class": "account_404", "failure_status": 404, "failure_note": "Function not found in account (2026-12-22)"},
    {"kind": "diagnostic", "model": "nvidia/cosmos-reason2-8b", "failure_class": "account_404", "failure_status": 404, "failure_note": "Function not found for account (2026-12-22)"},
    {"kind": "diagnostic", "model": "nvidia/llama-3.1-nemoguard-8b-topic-control", "failure_class": "account_404", "failure_status": 404, "failure_note": "Function not found in account (2026-12-22)"},
    {"kind": "diagnostic", "model": "nvidia/llama-3.1-nemotron-safety-guard-8b-v3", "failure_class": "account_404", "failure_status": 404, "failure_note": "Function not found in account (2026-12-22)"},
    {"kind": "diagnostic", "model": "nvidia/embed-qa-4", "failure_class": "account_404", "failure_status": 404, "failure_note": "Not found for account on /v1/embeddings too (2026-12-22)"},
    {"kind": "diagnostic", "model": "nvidia/llama-3.2-nemoretriever-1b-vlm-embed-v1", "failure_class": "account_404", "failure_status": 404, "failure_note": "Not found for account on /v1/embeddings (2026-12-22)"},
    {"kind": "diagnostic", "model": "nvidia/llama-3.2-nv-embedqa-1b-v1", "failure_class": "account_404", "failure_status": 404, "failure_note": "Not found for account on /v1/embeddings (2026-12-22)"},
    {"kind": "diagnostic", "model": "nvidia/nv-embedqa-mistral-7b-v2", "failure_class": "account_404", "failure_status": 404, "failure_note": "Not found for account on /v1/embeddings (2026-12-22)"},
    {"kind": "diagnostic", "model": "snowflake/arctic-embed-l", "failure_class": "account_404", "failure_status": 404, "failure_note": "Not found for account on /v1/embeddings (2026-12-22)"},
    # 4 endpoint/path 404 on chat/completions
    {"kind": "diagnostic", "model": "bigcode/starcoder2-15b", "failure_class": "endpoint_404", "failure_status": 404, "failure_note": "404 page not found on /v1/chat/completions (2026-12-22)"},
    {"kind": "diagnostic", "model": "nvidia/nemotron-3.5-decision-8b", "failure_class": "endpoint_404", "failure_status": 404, "failure_note": "404 page not found on /v1/chat/completions (2026-12-22)"},
    {"kind": "diagnostic", "model": "nvidia/nvclip", "failure_class": "endpoint_404", "failure_status": 404, "failure_note": "404 page not found on /v1/chat/completions (2026-12-22)"},
    {"kind": "diagnostic", "model": "perplexity-ai/pplx-decider-v1.3", "failure_class": "endpoint_404", "failure_status": 404, "failure_note": "404 page not found on /v1/chat/completions (2026-12-22)"},
    # 3 degraded 400
    {"kind": "diagnostic", "model": "nvidia/ising-calibration-1.5-31b", "failure_class": "degraded_400", "failure_status": 400, "failure_note": "DEGRADED function cannot be invoked (2026-12-22)"},
    {"kind": "diagnostic", "model": "nvidia/nemotron-3.5-embed-1b", "failure_class": "degraded_400", "failure_status": 400, "failure_note": "DEGRADED function cannot be invoked on /v1/embeddings (2026-12-22)"},
    {"kind": "diagnostic", "model": "nvidia/nemotron-3.5-embed-8b", "failure_class": "degraded_400", "failure_status": 400, "failure_note": "DEGRADED function cannot be invoked on /v1/embeddings (2026-12-22)"},
    # 1 safety screening 503
    {"kind": "diagnostic", "model": "thinkingmachines/inkling-2-mini", "failure_class": "safety_503", "failure_status": 503, "failure_note": "content safety screening is temporarily unavailable (2026-12-22)"},
    # 7 timeout (no response, not even headers)
    {"kind": "diagnostic", "model": "fastino/gliner2-pii", "failure_class": "timeout", "failure_status": 0, "failure_note": "no response in 12/60/30s, one connection drop (2026-12-22)"},
    {"kind": "diagnostic", "model": "minimaxai/minimax-m3.1-flash", "failure_class": "timeout", "failure_status": 0, "failure_note": "no response in 12/60/45/30s (2026-12-22)"},
    {"kind": "diagnostic", "model": "moonshotai/kimi-k3.1-pro", "failure_class": "timeout", "failure_status": 0, "failure_note": "no response in 12/60/45/30s (2026-12-22)"},
    {"kind": "diagnostic", "model": "nvidia/nemotron-3.5-bolt-e4b", "failure_class": "timeout", "failure_status": 0, "failure_note": "no response in 12/60/45/30s (2026-12-22)"},
    {"kind": "diagnostic", "model": "nvidia/riva-translate-4b-instruct-v2", "failure_class": "timeout", "failure_status": 0, "failure_note": "no response in 12/60/45/30s (2026-12-22)"},
    {"kind": "diagnostic", "model": "stepfun-ai/step-5-preview", "failure_class": "timeout", "failure_status": 0, "failure_note": "no response in 12/60/45/30s (2026-12-22)"},
    {"kind": "diagnostic", "model": "z-ai/glm-5.3-flash", "failure_class": "timeout", "failure_status": 0, "failure_note": "no response in 12/60/45/30s (2026-12-22)"},
)

NVIDIA_TASKS: Tuple[str, ...] = ("chat", "reasoning", "visible")


def nvidia_active_ids() -> List[str]:
    return [spec["model"] for spec in NVIDIA_ACTIVE_MODELS]


def nvidia_diagnostic_ids() -> List[str]:
    return [spec["model"] for spec in NVIDIA_DIAGNOSTIC_MODELS]


def nvidia_all_ids() -> List[str]:
    return nvidia_active_ids() + nvidia_diagnostic_ids()


def nvidia_model_spec(model: str) -> Optional[Dict[str, Any]]:
    """The registry entry of an NVIDIA model (active or diagnostic), or None."""
    name = (model or "").strip()
    if not name:
        return None
    for spec in NVIDIA_ACTIVE_MODELS:
        if spec["model"] == name:
            return spec
    for spec in NVIDIA_DIAGNOSTIC_MODELS:
        if spec["model"] == name:
            return spec
    return None


def nvidia_baseline() -> Dict[str, int]:
    """The imported verified baseline (historical measurements, not quota)."""
    totals = {name: 0 for name in USAGE_FIELDS}
    for spec in NVIDIA_ACTIVE_MODELS:
        base = spec.get("baseline") or {}
        for name in USAGE_FIELDS:
            totals[name] += _int(base.get(name))
    return totals


def _supports_task(spec: Dict[str, Any], task: str) -> bool:
    caps = spec.get("capabilities") or {}
    if task == "reasoning":
        return bool(caps.get("reasoning"))
    if task == "visible":
        return caps.get("visible_text") == "verified"
    return bool(caps.get("chat"))


def _rank(spec: Dict[str, Any]) -> Tuple[int, int, str]:
    caps = spec.get("capabilities") or {}
    visible_first = 0 if caps.get("visible_text") == "verified" else 1
    baseline = spec.get("baseline") or {}
    return (visible_first, _int(baseline.get("elapsed_ms")), str(spec["model"]))


def nvidia_routes(task: str = "chat", preferred: Optional[str] = None) -> List[str]:
    """The NVIDIA models a task may go to, in preference order.

    Only the active (verified) models are routed. A model named in
    ``preferred`` (diagnostic or active) is tried first; the rest of the active
    models follow as the failover chain.
    """
    wanted = (task or "chat").strip().lower()
    if wanted not in NVIDIA_TASKS:
        wanted = "chat"
    active = [spec for spec in NVIDIA_ACTIVE_MODELS if _supports_task(spec, wanted)]
    ordered = [spec["model"] for spec in sorted(active, key=_rank)]
    name = collapse(preferred or "") if preferred else ""
    if name and nvidia_model_spec(name) is not None:
        ordered = [name] + [model for model in ordered if model != name]
    return ordered


# ---------------------------------------------------------------------------
# Health tracker: per-model health, circuit breaker and revalidation schedule
# ---------------------------------------------------------------------------
HEALTH_KEY = "free_tokens:health"


class HealthTracker:
    """Per-model health and circuit state, persisted under this service's prefix.

    A model whose circuit is open is skipped by routing until
    ``circuit_open_until`` passes, so a model known to be unavailable is not
    retried on every request. Revalidation only probes models whose
    ``next_revalidation_at`` has come.
    """

    def __init__(self, settings: Settings, cache: ResponseCache) -> None:
        self.settings = settings
        self.cache = cache
        self._memory: Dict[str, Any] = {"providers": {}, "updated_at": ""}
        self._lock = asyncio.Lock()

    # -- structure -------------------------------------------------------
    def default_entry(self, provider: str, model: str) -> Dict[str, Any]:
        entry: Dict[str, Any] = {
            "group": "active",
            "status": "unverified",
            "failures": 0,
            "error_class": "",
            "last_error": "",
            "status_code": 0,
            "last_attempt_at": "",
            "last_success_at": "",
            "latency_ms": 0,
            "circuit_open_until": 0.0,
            "next_revalidation_at": 0.0,
            "source": "baseline",
        }
        if provider == NVIDIA:
            spec = nvidia_model_spec(model)
            if spec is not None and spec.get("kind") == "diagnostic":
                entry.update(
                    {
                        "group": "diagnostic",
                        "status": "unavailable",
                        "error_class": str(spec.get("failure_class") or ""),
                        "status_code": _int(spec.get("failure_status")),
                        "last_error": str(spec.get("failure_note") or ""),
                        "source": "diagnostic_registry",
                    }
                )
        return entry

    def _fresh(self) -> Dict[str, Any]:
        state: Dict[str, Any] = {"providers": {}, "revalidation": {}, "updated_at": ""}
        self._provider_bucket(state, DEEPSEEK)
        self._provider_bucket(state, NVIDIA)
        self._ensure_registry(state)
        return state

    def _provider_bucket(self, state: Dict[str, Any], provider: str) -> Dict[str, Any]:
        providers = state.setdefault("providers", {})
        bucket = providers.get(provider)
        if not isinstance(bucket, dict):
            bucket = {}
            providers[provider] = bucket
        bucket.setdefault("models", {})
        bucket.setdefault("last_error_class", "")
        bucket.setdefault("last_error_at", "")
        bucket.setdefault("last_discovery_at", "")
        bucket.setdefault("listed_models", [])
        bucket.setdefault("listed_count", 0)
        bucket.setdefault("discovery_error", "")
        bucket.setdefault("circuit_open_until", 0.0)
        bucket.setdefault("balance", None)
        bucket.setdefault("balance_checked_at", "")
        bucket.setdefault("balance_note", "")
        return bucket

    def _ensure_entry(
        self, state: Dict[str, Any], provider: str, model: str
    ) -> Dict[str, Any]:
        bucket = self._provider_bucket(state, provider)
        models = bucket["models"]
        entry = models.get(model)
        if not isinstance(entry, dict):
            entry = self.default_entry(provider, model)
            models[model] = entry
            return entry
        for key, value in self.default_entry(provider, model).items():
            entry.setdefault(key, value)
        return entry

    def _ensure_registry(self, state: Dict[str, Any]) -> None:
        for spec in NVIDIA_ACTIVE_MODELS:
            self._ensure_entry(state, NVIDIA, spec["model"])
        for spec in NVIDIA_DIAGNOSTIC_MODELS:
            self._ensure_entry(state, NVIDIA, spec["model"])

    def peek(
        self, state: Dict[str, Any], provider: str, model: str
    ) -> Dict[str, Any]:
        """The entry of a model without writing it into the state."""
        bucket = state.get("providers", {}).get(provider) or {}
        entry = (bucket.get("models") or {}).get(model)
        if isinstance(entry, dict):
            return entry
        return self.default_entry(provider, model)

    def provider_bucket(self, state: Dict[str, Any], provider: str) -> Dict[str, Any]:
        providers = state.get("providers") or {}
        bucket = providers.get(provider)
        return bucket if isinstance(bucket, dict) else {}

    # -- persistence -----------------------------------------------------
    def _merge(self, stored: Any) -> Dict[str, Any]:
        state = self._fresh()
        if not isinstance(stored, dict):
            return state
        providers = stored.get("providers")
        if isinstance(providers, dict):
            for provider in PROVIDER_ORDER:
                raw = providers.get(provider)
                if not isinstance(raw, dict):
                    continue
                target = self._provider_bucket(state, provider)
                for key in (
                    "last_error_class",
                    "last_error_at",
                    "last_discovery_at",
                    "discovery_error",
                    "balance_checked_at",
                    "balance_note",
                ):
                    if key in raw:
                        target[key] = str(raw.get(key) or "")
                target["balance"] = (
                    raw.get("balance") if isinstance(raw.get("balance"), dict) else None
                )
                target["listed_count"] = _int(raw.get("listed_count"))
                listed = raw.get("listed_models")
                if isinstance(listed, list):
                    target["listed_models"] = [
                        str(item) for item in listed if isinstance(item, str)
                    ][:500]
                target["circuit_open_until"] = _float(raw.get("circuit_open_until"))
                models = raw.get("models")
                if isinstance(models, dict):
                    for model, entry in models.items():
                        if not isinstance(entry, dict):
                            continue
                        clean = self.default_entry(provider, str(model))
                        for key in (
                            "group",
                            "status",
                            "error_class",
                            "last_error",
                            "last_attempt_at",
                            "last_success_at",
                            "source",
                        ):
                            if key in entry:
                                clean[key] = str(entry.get(key) or clean[key])
                        clean["failures"] = _int(entry.get("failures"))
                        clean["status_code"] = _int(entry.get("status_code"))
                        clean["latency_ms"] = _int(entry.get("latency_ms"))
                        clean["circuit_open_until"] = _float(
                            entry.get("circuit_open_until")
                        )
                        clean["next_revalidation_at"] = _float(
                            entry.get("next_revalidation_at")
                        )
                        target["models"][str(model)] = clean
        revalidation = stored.get("revalidation")
        if isinstance(revalidation, dict):
            state["revalidation"] = {
                "last_tick_at": str(revalidation.get("last_tick_at") or ""),
                "last_tick_ok": bool(revalidation.get("last_tick_ok")),
                "last_tick_probes": _int(revalidation.get("last_tick_probes")),
                "last_tick_error": str(revalidation.get("last_tick_error") or ""),
            }
        state["updated_at"] = str(stored.get("updated_at") or "")
        return state

    async def load(self) -> Dict[str, Any]:
        stored = await self.cache.get_json(self.settings.redis_prefix + HEALTH_KEY)
        if not isinstance(stored, dict):
            state = self._memory
            if not isinstance(state.get("providers"), dict) or not state["providers"]:
                state = self._fresh()
            self._ensure_registry(state)
            return state
        state = self._merge(stored)
        self._memory = state
        return state

    async def save(self, state: Dict[str, Any]) -> None:
        state["updated_at"] = _now()
        self._memory = state
        # ttl=0 keeps the health/circuit state in Redis without expiry, so
        # memory pressure (volatile-lru) never evicts it.
        await self.cache.set_json(
            self.settings.redis_prefix + HEALTH_KEY,
            state,
            ttl=0,
        )

    def _fresh_state(self) -> Dict[str, Any]:
        return self._fresh()

    # -- eligibility -----------------------------------------------------
    def provider_eligible(
        self, state: Dict[str, Any], provider: str, now: Optional[float] = None
    ) -> bool:
        now = time.time() if now is None else now
        bucket = self.provider_bucket(state, provider)
        return _float(bucket.get("circuit_open_until")) <= now

    def eligible(
        self,
        state: Dict[str, Any],
        provider: str,
        model: str,
        now: Optional[float] = None,
    ) -> bool:
        now = time.time() if now is None else now
        if not self.provider_eligible(state, provider, now):
            return False
        entry = self.peek(state, provider, model)
        if entry.get("status") not in ("healthy", "unverified"):
            return False
        return _float(entry.get("circuit_open_until")) <= now

    # -- transitions -----------------------------------------------------
    def _cooldown(self, error_class: str, failures: int) -> float:
        if error_class in PROVIDER_LEVEL_CLASSES:
            return max(60.0, float(self.settings.nvidia_unavailable_cooldown_seconds))
        if error_class in PERSISTENT_CLASSES:
            return max(60.0, float(self.settings.nvidia_unavailable_cooldown_seconds))
        if error_class == "rate_limited":
            return max(10.0, float(self.settings.nvidia_rate_limit_cooldown_seconds))
        base = max(10.0, float(self.settings.nvidia_cooldown_seconds))
        ceiling = max(
            base, float(self.settings.nvidia_unavailable_cooldown_seconds)
        )
        return min(base * (2 ** max(0, failures - 1)), ceiling)

    async def record_success(
        self, provider: str, model: str, latency_ms: int
    ) -> Dict[str, Any]:
        async with self._lock:
            state = await self.load()
            entry = self._ensure_entry(state, provider, model)
            bucket = self._provider_bucket(state, provider)
            now = time.time()
            entry["status"] = "healthy"
            entry["failures"] = 0
            entry["error_class"] = ""
            entry["last_error"] = ""
            entry["status_code"] = 200
            entry["latency_ms"] = max(0, int(latency_ms))
            entry["last_attempt_at"] = _now()
            entry["last_success_at"] = entry["last_attempt_at"]
            entry["circuit_open_until"] = 0.0
            entry["next_revalidation_at"] = now + max(
                60.0, float(self.settings.nvidia_revalidate_interval)
            )
            entry["source"] = "live"
            bucket["last_error_class"] = ""
            bucket["circuit_open_until"] = 0.0
            await self.save(state)
            return entry

    async def record_failure(
        self,
        provider: str,
        model: str,
        error_class: str,
        status: int = 0,
        message: str = "",
    ) -> Dict[str, Any]:
        error_class = error_class or "unknown"
        async with self._lock:
            state = await self.load()
            entry = self._ensure_entry(state, provider, model)
            bucket = self._provider_bucket(state, provider)
            now = time.time()
            entry["failures"] = _int(entry.get("failures")) + 1
            entry["error_class"] = error_class
            entry["last_error"] = str(message or "")[:300]
            entry["status_code"] = _int(status)
            entry["last_attempt_at"] = _now()
            entry["source"] = "live"
            threshold = max(1, int(self.settings.nvidia_failure_threshold))
            if error_class in PERSISTENT_CLASSES or error_class in PROVIDER_LEVEL_CLASSES:
                entry["status"] = "unavailable"
            elif entry["failures"] >= threshold:
                entry["status"] = "unavailable"
            else:
                entry["status"] = "degraded"
            cooldown = self._cooldown(error_class, entry["failures"])
            entry["circuit_open_until"] = now + cooldown
            entry["next_revalidation_at"] = now + cooldown
            if error_class in PROVIDER_LEVEL_CLASSES:
                bucket["last_error_class"] = error_class
                bucket["last_error_at"] = _now()
                bucket["circuit_open_until"] = now + cooldown
            await self.save(state)
            return entry

    async def record_discovery(
        self,
        provider: str,
        listed: Optional[List[str]],
        error_class: str = "",
        error: str = "",
        status: int = 0,
    ) -> Dict[str, Any]:
        """Store one live GET /models check and reconcile the active models."""
        async with self._lock:
            state = await self.load()
            bucket = self._provider_bucket(state, provider)
            now = time.time()
            bucket["last_discovery_at"] = _now()
            bucket["discovery_error"] = str(error or "")[:300]
            if error_class:
                bucket["last_error_class"] = error_class
                bucket["last_error_at"] = _now()
                bucket["circuit_open_until"] = now + self._cooldown(error_class, 1)
                await self.save(state)
                return state
            bucket["last_error_class"] = ""
            bucket["last_error_at"] = ""
            bucket["circuit_open_until"] = 0.0
            names = [str(item) for item in (listed or []) if isinstance(item, str)]
            bucket["listed_models"] = names[:500]
            bucket["listed_count"] = len(names)
            listed_set = set(names)
            if provider == NVIDIA:
                for spec in NVIDIA_ACTIVE_MODELS:
                    model = spec["model"]
                    entry = self._ensure_entry(state, provider, model)
                    if model not in listed_set:
                        if entry.get("error_class") != "not_listed":
                            entry["failures"] = _int(entry.get("failures")) + 1
                            entry["error_class"] = "not_listed"
                            entry["last_error"] = "not in GET /v1/models"
                            entry["status"] = "unavailable"
                            entry["last_attempt_at"] = _now()
                            entry["source"] = "live"
                            cooldown = self._cooldown(
                                "not_listed", entry["failures"]
                            )
                            entry["circuit_open_until"] = now + cooldown
                            entry["next_revalidation_at"] = now + cooldown
                    elif entry.get("error_class") == "not_listed":
                        entry["status"] = "unverified"
                        entry["error_class"] = ""
                        entry["last_error"] = ""
                        entry["failures"] = 0
                        entry["circuit_open_until"] = 0.0
                        entry["next_revalidation_at"] = 0.0
                        entry["source"] = "live"
            await self.save(state)
            return state

    async def record_balance(
        self, provider: str, balance: Optional[Dict[str, Any]], note: str = ""
    ) -> None:
        async with self._lock:
            state = await self.load()
            bucket = self._provider_bucket(state, provider)
            bucket["balance"] = balance if isinstance(balance, dict) else None
            bucket["balance_checked_at"] = _now()
            bucket["balance_note"] = str(note or "")[:300]
            await self.save(state)

    async def record_revalidation(self, report: Dict[str, Any]) -> None:
        async with self._lock:
            state = await self.load()
            state["revalidation"] = {
                "last_tick_at": str(report.get("at") or _now()),
                "last_tick_ok": bool(report.get("ok")),
                "last_tick_probes": len(report.get("probes") or []),
                "last_tick_error": str(report.get("error") or "")[:300],
            }
            await self.save(state)


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------
@dataclass
class ProviderResult:
    provider: str
    model: str
    ok: bool
    status: int
    elapsed_ms: int
    usage: Dict[str, int]
    visible_text: str = ""
    visible_chars: int = 0
    reasoning_only: bool = False
    finish_reason: str = ""
    answer: Dict[str, Any] = field(default_factory=dict)
    error: str = ""
    error_class: str = ""
    trace: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "ok": self.ok,
            "status": self.status,
            "error_class": self.error_class,
            "error": self.error,
            "elapsed_ms": self.elapsed_ms,
            "usage": {name: _int((self.usage or {}).get(name)) for name in USAGE_FIELDS},
            "extra": {name: _int((self.usage or {}).get(name)) for name in EXTRA_FIELDS},
            "visible_chars": self.visible_chars,
            "reasoning_only": self.reasoning_only,
            "finish_reason": self.finish_reason,
            "trace": self.trace,
        }


def _clean_sources(items: List[dict]) -> List[dict]:
    seen = set()
    out: List[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url.startswith("http") or url in seen:
            continue
        seen.add(url)
        out.append(
            {"title": collapse(str(item.get("title") or url))[:200], "url": url[:500]}
        )
        if len(out) >= 20:
            break
    return out


def tool_trace(data: Dict[str, Any]) -> Dict[str, Any]:
    """What DeepSeek's agent did: its server-tool steps, queries and sources."""
    data = data if isinstance(data, dict) else {}
    choices = data.get("choices") if isinstance(data.get("choices"), list) else []
    message: Dict[str, Any] = {}
    if choices and isinstance(choices[0], dict) and isinstance(choices[0].get("message"), dict):
        message = choices[0]["message"]
    steps = 0
    queries: List[str] = []
    raw_sources: List[dict] = []
    calls = (
        message.get("server_tool_calls")
        if isinstance(message.get("server_tool_calls"), list)
        else []
    )
    for step in calls:
        if not isinstance(step, dict):
            continue
        for call in step.get("calls") or []:
            if not isinstance(call, dict):
                continue
            steps += 1
            action = call.get("action") if isinstance(call.get("action"), dict) else {}
            if action.get("type") == "search":
                for query in action.get("queries") or []:
                    text = collapse(str(query))
                    if text and text not in queries:
                        queries.append(text)
            for source in call.get("sources") or []:
                if isinstance(source, dict):
                    raw_sources.append(source)
    annotations = (
        message.get("annotations")
        if isinstance(message.get("annotations"), list)
        else []
    )
    for annotation in annotations:
        if not isinstance(annotation, dict):
            continue
        citation = annotation.get("url_citation")
        if isinstance(citation, dict):
            raw_sources.append(citation)
    return {
        "steps": steps,
        "queries": queries[:30],
        "sources": _clean_sources(raw_sources),
    }


DEEPSEEK_SYSTEM_INSTRUCTION = (
    "You are the Aigameria Free Tokens agent. You research the live web for free AI "
    "API tokens, free credits and free tiers a developer can still claim today. You "
    "use the web search and URL reader tools, you open and read every page you cite, "
    "and you never invent an amount, a limit, an expiry or a link. You answer with "
    "one valid JSON object only."
)

NVIDIA_SYSTEM_INSTRUCTION = (
    "You are the Aigameria Free Tokens agent answering for the NVIDIA source of the "
    "repository. No web-search tools are attached to this NVIDIA request: answer from "
    "the prompt and your own knowledge, say plainly what you could not verify, and "
    "never invent an amount, a limit, an expiry or a link. Reply with one valid JSON "
    "object when the prompt asks for JSON, otherwise a short plain answer."
)


class TokenProvider:
    """One source of the reservoir: its key, its models and its exact accounting."""

    name = ""
    title = ""
    source_id = 0

    def __init__(self, settings: Settings, client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.client = client

    @property
    def key(self) -> str:
        raise NotImplementedError

    @property
    def configured(self) -> bool:
        return bool(self.key)

    def default_model(self) -> str:
        raise NotImplementedError

    def routes(self, task: str = "chat", preferred: Optional[str] = None) -> List[str]:
        raise NotImplementedError

    async def discover(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "status": 200,
            "models": [self.default_model()],
            "count": 1,
            "error": "",
            "error_class": "",
        }

    async def balance(self) -> Tuple[Optional[Dict[str, Any]], str]:
        return None, "this provider does not expose a balance API here"

    async def complete(
        self,
        *,
        model: str,
        prompt: str,
        language: str,
        max_tokens: Optional[int] = None,
        timeout: Optional[float] = None,
    ) -> ProviderResult:
        raise NotImplementedError


class DeepSeekProvider(TokenProvider):
    """Source #1: DeepSeek with thinking + its server-side web tools."""

    name = DEEPSEEK
    title = "DeepSeek"
    source_id = 1

    @property
    def key(self) -> str:
        return (self.settings.deepseek_api_key or "").strip() or (
            os.environ.get("DEEPSEEK_API_KEY") or ""
        ).strip()

    def resolve_key(self, key: Optional[str] = None) -> str:
        """The key of one request: the ephemeral override, else the configured one."""
        return (key or "").strip() or self.key

    def default_model(self) -> str:
        return (self.settings.deepseek_model or "deepseek-flash").strip()

    @property
    def base(self) -> str:
        return (self.settings.deepseek_base or "https://api.deepseek.com").strip().rstrip("/")

    def routes(self, task: str = "chat", preferred: Optional[str] = None) -> List[str]:
        return [collapse(preferred or "") or self.default_model()]

    async def discover(self, key: Optional[str] = None) -> Dict[str, Any]:
        secret = self.resolve_key(key)
        if not secret:
            return {
                "ok": False,
                "status": 0,
                "models": [],
                "count": 0,
                "error": "no_key",
                "error_class": "not_configured",
            }
        headers = {
            "Authorization": f"Bearer {secret}",
            "Accept": "application/json",
        }
        try:
            response = await self.client.get(
                self.base + "/models",
                headers=headers,
                timeout=httpx.Timeout(
                    min(20.0, float(self.settings.deepseek_timeout)), connect=10.0
                ),
            )
        except httpx.TimeoutException as exc:
            return {
                "ok": False,
                "status": 0,
                "models": [],
                "count": 0,
                "error": redact_secrets(str(exc)[:200] or "timeout"),
                "error_class": "timeout",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "status": 0,
                "models": [],
                "count": 0,
                "error": redact_secrets(str(exc)[:300]),
                "error_class": "network",
            }
        if response.status_code != 200:
            text = redact_secrets(response.text[:300])
            return {
                "ok": False,
                "status": response.status_code,
                "models": [],
                "count": 0,
                "error": text,
                "error_class": classify_failure(response.status_code, text),
            }
        try:
            data = response.json()
        except Exception:  # noqa: BLE001
            data = {}
        ids = [
            str(item.get("id"))
            for item in ((data or {}).get("data") or [])
            if isinstance(item, dict) and item.get("id")
        ]
        return {
            "ok": True,
            "status": 200,
            "models": ids,
            "count": len(ids),
            "error": "",
            "error_class": "",
        }

    async def balance(self, key: Optional[str] = None) -> Tuple[Optional[Dict[str, Any]], str]:
        secret = self.resolve_key(key)
        if not secret:
            return None, "no key configured"
        try:
            response = await self.client.get(
                self.base + "/user/balance",
                headers={
                    "Authorization": f"Bearer {secret}",
                    "Accept": "application/json",
                },
                timeout=httpx.Timeout(15.0, connect=10.0),
            )
        except Exception as exc:  # noqa: BLE001
            return None, f"balance call failed: {redact_secrets(str(exc)[:120])}"
        if response.status_code != 200:
            return None, f"balance call answered HTTP {response.status_code}"
        try:
            data = response.json()
        except Exception:  # noqa: BLE001
            return None, "balance answer was not JSON"
        if not isinstance(data, dict):
            return None, "balance answer had an unexpected shape"
        infos = []
        for item in data.get("balance_infos") or []:
            if not isinstance(item, dict):
                continue
            infos.append(
                {
                    "currency": str(item.get("currency") or ""),
                    "total_balance": str(item.get("total_balance") or ""),
                    "granted_balance": str(item.get("granted_balance") or ""),
                    "topped_up_balance": str(item.get("topped_up_balance") or ""),
                }
            )
        return (
            {
                "status": 200,
                "is_available": bool(data.get("is_available")),
                "balance_infos": infos,
                "checked_at": _now(),
            },
            "live answer of GET /user/balance",
        )

    async def complete(
        self,
        *,
        model: str,
        prompt: str,
        language: str,
        max_tokens: Optional[int] = None,
        timeout: Optional[float] = None,
        key: Optional[str] = None,
    ) -> ProviderResult:
        started = time.perf_counter()
        chosen = collapse(model or "") or self.default_model()
        zero = parse_usage(DEEPSEEK, {})
        secret = self.resolve_key(key)
        if not secret:
            return ProviderResult(
                provider=DEEPSEEK,
                model=chosen,
                ok=False,
                status=0,
                elapsed_ms=0,
                usage=zero,
                error="no_key",
                error_class="not_configured",
            )
        payload = {
            "model": chosen,
            "thinking": {"type": "enabled"},
            "tools": [{"type": "deepseek_web_search"}, {"type": "deepseek_read_url"}],
            "messages": [
                {"role": "system", "content": DEEPSEEK_SYSTEM_INSTRUCTION},
                {"role": "user", "content": prompt},
            ],
            "max_tokens": max(
                256, int(max_tokens or self.settings.deepseek_max_tokens)
            ),
            "stream": False,
        }
        headers = {
            "Authorization": f"Bearer {secret}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        try:
            response = await self.client.post(
                self.base + "/chat/completions",
                json=payload,
                headers=headers,
                timeout=httpx.Timeout(
                    float(timeout or self.settings.deepseek_timeout), connect=10.0
                ),
            )
        except httpx.TimeoutException as exc:
            return ProviderResult(
                provider=DEEPSEEK,
                model=chosen,
                ok=False,
                status=0,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                usage=zero,
                error=redact_secrets(str(exc)[:300] or "timeout"),
                error_class="timeout",
            )
        except Exception as exc:  # noqa: BLE001
            return ProviderResult(
                provider=DEEPSEEK,
                model=chosen,
                ok=False,
                status=0,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                usage=zero,
                error=redact_secrets(str(exc)[:400]),
                error_class="network",
            )
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        try:
            data = response.json()
        except Exception:  # noqa: BLE001
            data = {}
        if not isinstance(data, dict):
            data = {}
        usage = parse_usage(DEEPSEEK, data.get("usage") or {})
        error_obj = data.get("error") if isinstance(data.get("error"), dict) else {}
        choices = data.get("choices") if isinstance(data.get("choices"), list) else []
        message: Dict[str, Any] = {}
        finish_reason = ""
        if choices and isinstance(choices[0], dict):
            message = choices[0].get("message") if isinstance(choices[0].get("message"), dict) else {}
            finish_reason = str(choices[0].get("finish_reason") or "")
        answer_text = str(message.get("content") or "").strip()
        trace = tool_trace(data)
        parsed = extract_json(answer_text) if answer_text else None
        answer = (
            parsed
            if isinstance(parsed, dict)
            else ({"summary": answer_text[:6000]} if answer_text else {})
        )
        reasoning_only = (not answer_text) and usage["reasoning_tokens"] > 0
        error_text = ""
        error_class = ""
        if response.status_code >= 400:
            error_text = redact_secrets(
                str(
                    error_obj.get("message")
                    or response.text[:300]
                    or f"HTTP {response.status_code}"
                )
            )
            error_class = classify_failure(response.status_code, error_text)
        elif error_obj:
            error_text = redact_secrets(
                str(error_obj.get("message") or "generation failed")
            )
            error_class = "generation_failed"
        elif not answer_text and not reasoning_only:
            error_text = "the model returned an empty answer"
            error_class = "empty_response"
        ok = not error_class and (bool(answer_text) or reasoning_only)
        return ProviderResult(
            provider=DEEPSEEK,
            model=chosen,
            ok=ok,
            status=response.status_code,
            elapsed_ms=elapsed_ms,
            usage=usage,
            visible_text=answer_text[:8000],
            visible_chars=len(answer_text),
            reasoning_only=reasoning_only,
            finish_reason=finish_reason,
            answer=answer,
            error="" if ok else error_text,
            error_class="" if ok else (error_class or "unknown"),
            trace=trace,
        )


class NvidiaProvider(TokenProvider):
    """Source #2: the 7 verified NVIDIA models on integrate.api.nvidia.com."""

    name = NVIDIA
    title = "NVIDIA"
    source_id = 2

    @property
    def key(self) -> str:
        return (self.settings.nvidia_api_key or "").strip() or (
            os.environ.get("NVIDIA_API_KEY") or ""
        ).strip()

    def resolve_key(self, key: Optional[str] = None) -> str:
        """The key of one request: the ephemeral override, else the configured one."""
        return (key or "").strip() or self.key

    @property
    def base(self) -> str:
        return (
            (self.settings.nvidia_base or "https://integrate.api.nvidia.com")
            .strip()
            .rstrip("/")
        )

    def default_model(self) -> str:
        routes = nvidia_routes("chat")
        return routes[0] if routes else NVIDIA_ACTIVE_MODELS[0]["model"]

    def routes(self, task: str = "chat", preferred: Optional[str] = None) -> List[str]:
        return nvidia_routes(task, preferred)

    async def discover(self, key: Optional[str] = None) -> Dict[str, Any]:
        secret = self.resolve_key(key)
        if not secret:
            return {
                "ok": False,
                "status": 0,
                "models": [],
                "count": 0,
                "error": "no_key",
                "error_class": "not_configured",
            }
        headers = {
            "Authorization": f"Bearer {secret}",
            "Accept": "application/json",
        }
        try:
            response = await self.client.get(
                self.base + "/v1/models",
                headers=headers,
                timeout=httpx.Timeout(
                    float(self.settings.nvidia_discovery_timeout), connect=10.0
                ),
            )
        except httpx.TimeoutException as exc:
            return {
                "ok": False,
                "status": 0,
                "models": [],
                "count": 0,
                "error": redact_secrets(str(exc)[:200] or "timeout"),
                "error_class": "timeout",
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "status": 0,
                "models": [],
                "count": 0,
                "error": redact_secrets(str(exc)[:300]),
                "error_class": "network",
            }
        if response.status_code != 200:
            text = redact_secrets(response.text[:300])
            return {
                "ok": False,
                "status": response.status_code,
                "models": [],
                "count": 0,
                "error": text,
                "error_class": classify_failure(response.status_code, text),
            }
        try:
            data = response.json()
        except Exception:  # noqa: BLE001
            data = {}
        ids = [
            str(item.get("id"))
            for item in ((data or {}).get("data") or [])
            if isinstance(item, dict) and item.get("id")
        ]
        return {
            "ok": True,
            "status": 200,
            "models": ids,
            "count": len(ids),
            "error": "",
            "error_class": "",
        }

    async def balance(self) -> Tuple[Optional[Dict[str, Any]], str]:
        # The public NVIDIA API has no balance/quota endpoint this service uses.
        return None, "NVIDIA's API exposes no balance endpoint to this service"

    async def complete(
        self,
        *,
        model: str,
        prompt: str,
        language: str,
        max_tokens: Optional[int] = None,
        timeout: Optional[float] = None,
        key: Optional[str] = None,
    ) -> ProviderResult:
        started = time.perf_counter()
        chosen = collapse(model or "") or self.default_model()
        zero = parse_usage(NVIDIA, {})
        secret = self.resolve_key(key)
        if not secret:
            return ProviderResult(
                provider=NVIDIA,
                model=chosen,
                ok=False,
                status=0,
                elapsed_ms=0,
                usage=zero,
                error="no_key",
                error_class="not_configured",
            )
        cap = max(16, int(self.settings.nvidia_max_tokens_cap))
        budget = max(16, min(int(max_tokens or self.settings.nvidia_max_tokens), cap))
        time_limit = max(1.0, float(timeout or self.settings.nvidia_timeout))
        deadline = started + time_limit
        headers = {
            "Authorization": f"Bearer {secret}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        url = self.base + "/v1/chat/completions"
        total_usage = {name: 0 for name in COUNTER_FIELDS}
        calls: List[Dict[str, Any]] = []
        status = 0
        error_text = ""
        error_class = ""
        visible_text = ""
        finish_reason = ""
        # Two calls at most: when the whole budget went into reasoning the
        # reply is empty; retry once with a doubled budget so the caller gets
        # visible text. Both calls are billed and their exact usage is summed.
        # The whole pair shares one deadline of `timeout` seconds.
        for attempt in range(2):
            remaining = deadline - time.perf_counter()
            if remaining <= 1.5:
                error_class = "timeout"
                error_text = "per-call time budget exhausted"
                calls.append(
                    {
                        "budget": budget,
                        "status": 0,
                        "ms": 0,
                        "error_class": error_class,
                        "error": error_text,
                    }
                )
                break
            request_timeout = httpx.Timeout(remaining, connect=min(10.0, remaining))
            payload = {
                "model": chosen,
                "messages": [
                    {"role": "system", "content": NVIDIA_SYSTEM_INSTRUCTION},
                    {"role": "user", "content": prompt},
                ],
                "max_tokens": budget,
                "temperature": 0.2,
                "stream": False,
            }
            call_started = time.perf_counter()
            try:
                response = await self.client.post(
                    url, json=payload, headers=headers, timeout=request_timeout
                )
            except httpx.TimeoutException as exc:
                error_class = "timeout"
                error_text = redact_secrets(str(exc)[:300] or "timeout")
                calls.append(
                    {
                        "budget": budget,
                        "status": 0,
                        "ms": int((time.perf_counter() - call_started) * 1000),
                        "error_class": error_class,
                        "error": error_text,
                    }
                )
                break
            except Exception as exc:  # noqa: BLE001
                error_class = "network"
                error_text = redact_secrets(str(exc)[:300])
                calls.append(
                    {
                        "budget": budget,
                        "status": 0,
                        "ms": int((time.perf_counter() - call_started) * 1000),
                        "error_class": error_class,
                        "error": error_text,
                    }
                )
                break
            call_ms = int((time.perf_counter() - call_started) * 1000)
            try:
                data = response.json()
            except Exception:  # noqa: BLE001
                data = {}
            if not isinstance(data, dict):
                data = {}
            call_usage = parse_usage(NVIDIA, data.get("usage") or {})
            total_usage = add_counters(total_usage, call_usage)
            error_obj = (
                data.get("error") if isinstance(data.get("error"), dict) else {}
            )
            choices = (
                data.get("choices") if isinstance(data.get("choices"), list) else []
            )
            message: Dict[str, Any] = {}
            finish_reason = ""
            if choices and isinstance(choices[0], dict):
                if isinstance(choices[0].get("message"), dict):
                    message = choices[0]["message"]
                finish_reason = str(choices[0].get("finish_reason") or "")
            visible_text = str(message.get("content") or "").strip()
            status = response.status_code
            calls.append(
                {
                    "budget": budget,
                    "status": status,
                    "ms": call_ms,
                    "usage": {name: call_usage[name] for name in COUNTER_FIELDS},
                    "visible_chars": len(visible_text),
                    "finish_reason": finish_reason,
                }
            )
            if status >= 400 or error_obj:
                error_text = redact_secrets(
                    str(error_obj.get("message") or "")[:300]
                    or (response.text[:300] if status >= 400 else "generation failed")
                )
                error_class = (
                    classify_failure(status, error_text)
                    if status >= 400
                    else "generation_failed"
                )
                break
            if visible_text:
                break
            reasoning_only_now = total_usage["reasoning_tokens"] > 0
            if (
                attempt == 0
                and finish_reason == "length"
                and reasoning_only_now
                and budget * 2 <= cap
            ):
                budget = budget * 2
                continue
            break

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        reasoning_only = (not visible_text) and total_usage["reasoning_tokens"] > 0
        if not error_class and status and 200 <= status < 300:
            if not visible_text and not reasoning_only:
                error_class = "empty_response"
                error_text = "empty visible answer with no reasoning tokens"
        ok = (
            not error_class
            and 200 <= status < 300
            and (bool(visible_text) or reasoning_only)
        )
        parsed = extract_json(visible_text) if visible_text else None
        answer = (
            parsed
            if isinstance(parsed, dict)
            else ({"summary": visible_text[:6000]} if visible_text else {})
        )
        return ProviderResult(
            provider=NVIDIA,
            model=chosen,
            ok=ok,
            status=status,
            elapsed_ms=elapsed_ms,
            usage=total_usage,
            visible_text=visible_text[:8000],
            visible_chars=len(visible_text),
            reasoning_only=reasoning_only,
            finish_reason=finish_reason,
            answer=answer,
            error="" if ok else (error_text or "failed"),
            error_class="" if ok else (error_class or "unknown"),
            trace={"calls": calls, "model_calls": len(calls)},
        )
