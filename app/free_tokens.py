"""Free Tokens Reservoir («مخزن توکن‌های رایگان»): the providers and the ledger.

Source #1 is DeepSeek, source #2 is NVIDIA (see ``app/token_providers.py``).
This module owns what both sources share: the prompt, the per-provider ledger
of exact token counters, route planning with failover, live availability
checks, the NVIDIA verification run and the background revalidation.

Every number the page, the API and the email report show comes from the exact
``usage`` object of a provider response (or, for the imported NVIDIA baseline,
from the stored measurements of the 2026-12-22 verification test — explicitly
labelled as historical measurements, NOT remaining quota and NOT available
free credits). ``cached_tokens`` and ``reasoning_tokens`` are subsets of
``prompt_tokens`` and ``completion_tokens``: they are stored beside them and
never added on top, so nothing is double-counted.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx

from . import diagnostics
from .cache import ResponseCache
from .config import Settings
from .token_providers import (
    COUNTER_FIELDS,
    DEEPSEEK,
    EXTRA_FIELDS,
    NVIDIA,
    NVIDIA_ACTIVE_MODELS,
    NVIDIA_BASELINE_NOTE,
    NVIDIA_DIAGNOSTIC_MODELS,
    NVIDIA_TASKS,
    NVIDIA_VERIFIED_AT,
    NVIDIA_VERIFIED_TEST,
    NVIDIA_VERIFY_PROMPT,
    PROVIDER_ORDER,
    REQUEST_CLASSES,
    USAGE_FIELDS,
    DeepSeekProvider,
    HealthTracker,
    NvidiaProvider,
    ProviderResult,
    _int,
    _now,
    nvidia_baseline,
    nvidia_model_spec,
    parse_usage,
)
from .utils import collapse

log = logging.getLogger(__name__)

SECTION_NAME = "مخزن توکن‌های رایگان"
SECTION_NAME_EN = "Free Tokens Repository"
LEDGER_KEY = "free_tokens:ledger"
LEDGER_VERSION = 2
RUNS_KEPT = 12

DEFAULT_PROMPT = """You are the Aigameria «مخزن توکن‌های رایگان» agent — a live-web researcher for free AI API tokens and credits.

Your job: run a COMPLETE deep search on the live web, right now, and find the best free ways to get AI model tokens / free API credits that are real and still working. Focus on:
- free API tokens, free credits and free tiers for AI model APIs (especially DeepSeek and OpenAI-compatible gateways),
- free trial credits a developer can claim today from the provider's own API, credits or pricing page,
- free daily or monthly allowances and free model endpoints an app can call without a card,
- the exact amount of tokens/credits offered, the exact link, how to claim it, the expiry or limits, and whether a card or a signup is required.

Method (do not skip it):
1. Search the web in English with several different queries (official pricing pages, credits/token pages and recent 2026 pages). Open every page that matters with the URL reader.
2. Only keep an offer you actually read on a page. Never invent an amount, a limit, an expiry or a link.
3. Prefer the provider's own official page over blog posts. If sources disagree, say so in "notes".
4. Rank the offers by how much you get, how reliable the source is and how easy it is to claim.

Return ONLY one valid JSON object (no prose, no code fences) in this exact shape:
{
  "summary": "خلاصهٔ کوتاه فارسی از بهترین راه‌های دریافت توکن رایگان",
  "offers": [
    {
      "provider": "provider name",
      "what": "free tokens / free credits / free tier",
      "amount": "exact amount and unit, or empty when the page did not state one",
      "how": "how to claim it, step by step",
      "link": "https://...",
      "requires_card": false,
      "expires": "date or limit, or empty",
      "confidence": "high | medium | low",
      "checked_from": "url of the page you read it on"
    }
  ],
  "steps": ["ordered steps to claim the best offers"],
  "best": "one sentence: the single best offer and why",
  "notes": "disagreements, limits, anything you could not verify",
  "sources": [{"title": "...", "url": "https://..."}]
}

Write the human-readable text in Persian (فارسی); keep provider names, URLs and API words in English exactly as they appear on the page."""


def _empty_usage() -> Dict[str, int]:
    return {name: 0 for name in USAGE_FIELDS}


def empty_counters() -> Dict[str, int]:
    counters = {name: 0 for name in COUNTER_FIELDS}
    counters["runs"] = 0
    return counters


def empty_provider_ledger() -> Dict[str, Any]:
    return {
        "counters": empty_counters(),
        "runs_history": [],
        "updated_at": "",
    }


def empty_ledger() -> Dict[str, Any]:
    return {"version": LEDGER_VERSION, "providers": {}, "updated_at": ""}


class FreeTokenReservoir:
    """The reservoir: route a prompt to a healthy provider model and record the
    exact usage of every billed call, per provider, never double-counted.

    The ledger lives in Redis under this service's own prefix
    (``aigameria_adk:free_tokens:ledger``) with a memory fallback, so the
    counters survive a restart when Redis is up and still read correctly when
    it is down. Health/circuit state lives beside it under
    ``aigameria_adk:free_tokens:health``.
    """

    def __init__(
        self,
        settings: Settings,
        client: httpx.AsyncClient,
        cache: ResponseCache,
    ) -> None:
        self.settings = settings
        self.client = client
        self.cache = cache
        self.health = HealthTracker(settings, cache)
        self.providers: Dict[str, Any] = {
            DEEPSEEK: DeepSeekProvider(settings, client),
            NVIDIA: NvidiaProvider(settings, client),
        }
        self._memory: Dict[str, Any] = self._ensure_ledger(empty_ledger())
        self._lock = asyncio.Lock()
        self._task: Optional[asyncio.Task] = None

    # -- configuration ---------------------------------------------------
    @property
    def prompt(self) -> str:
        return (self.settings.free_tokens_prompt or "").strip() or DEFAULT_PROMPT

    @property
    def email(self) -> str:
        return (self.settings.free_tokens_email or "").strip() or "tokens@aigameria.com"

    # -- ledger ----------------------------------------------------------
    def _merge_provider(self, stored: Any) -> Dict[str, Any]:
        entry = empty_provider_ledger()
        if not isinstance(stored, dict):
            return entry
        raw = stored.get("counters") if isinstance(stored.get("counters"), dict) else {}
        for name in COUNTER_FIELDS:
            entry["counters"][name] = _int(raw.get(name))
        entry["counters"]["runs"] = _int(raw.get("runs"))
        history = stored.get("runs_history")
        if isinstance(history, list):
            entry["runs_history"] = [
                item for item in history if isinstance(item, dict)
            ][-RUNS_KEPT:]
        entry["updated_at"] = str(stored.get("updated_at") or "")
        return entry

    def _provider_ledger(
        self, ledger: Dict[str, Any], provider: str
    ) -> Dict[str, Any]:
        providers = ledger.setdefault("providers", {})
        raw = providers.get(provider)
        if not isinstance(raw, dict):
            raw = empty_provider_ledger()
            providers[provider] = raw
        if not isinstance(raw.get("counters"), dict):
            raw["counters"] = empty_counters()
        counters = raw["counters"]
        for name in COUNTER_FIELDS:
            counters[name] = _int(counters.get(name))
        counters["runs"] = _int(counters.get("runs"))
        if not isinstance(raw.get("runs_history"), list):
            raw["runs_history"] = []
        if not isinstance(raw.get("updated_at"), str):
            raw["updated_at"] = ""
        return raw

    def _ensure_ledger(self, ledger: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(ledger, dict):
            ledger = empty_ledger()
        ledger["version"] = LEDGER_VERSION
        if not isinstance(ledger.get("providers"), dict):
            ledger["providers"] = {}
        for name in PROVIDER_ORDER:
            self._provider_ledger(ledger, name)
        if not isinstance(ledger.get("updated_at"), str):
            ledger["updated_at"] = ""
        return ledger

    def _migrate(self, stored: Dict[str, Any]) -> Dict[str, Any]:
        if isinstance(stored.get("providers"), dict):
            ledger = empty_ledger()
            for name in PROVIDER_ORDER:
                raw = stored["providers"].get(name)
                if isinstance(raw, dict):
                    ledger["providers"][name] = self._merge_provider(raw)
            ledger["updated_at"] = str(stored.get("updated_at") or "")
            return self._ensure_ledger(ledger)
        # v1 was one flat DeepSeek ledger: prompt_cache_hit_tokens was cached.
        legacy = empty_provider_ledger()
        counters = legacy["counters"]
        counters["prompt_tokens"] = _int(stored.get("prompt_tokens"))
        counters["completion_tokens"] = _int(stored.get("completion_tokens"))
        counters["total_tokens"] = _int(stored.get("total_tokens"))
        counters["reasoning_tokens"] = _int(stored.get("reasoning_tokens"))
        counters["cached_tokens"] = _int(stored.get("cache_hit_tokens"))
        counters["cache_miss_tokens"] = _int(stored.get("cache_miss_tokens"))
        counters["searches"] = _int(stored.get("searches"))
        counters["fetches"] = _int(stored.get("fetches"))
        counters["image_searches"] = _int(stored.get("image_searches"))
        counters["runs"] = _int(stored.get("runs"))
        history = stored.get("runs_history")
        if isinstance(history, list):
            legacy["runs_history"] = [
                item for item in history if isinstance(item, dict)
            ][-RUNS_KEPT:]
        legacy["updated_at"] = str(stored.get("updated_at") or "")
        ledger = empty_ledger()
        ledger["providers"][DEEPSEEK] = legacy
        ledger["updated_at"] = str(stored.get("updated_at") or "")
        return self._ensure_ledger(ledger)

    async def _load(self) -> Dict[str, Any]:
        stored = await self.cache.get_json(self.settings.redis_prefix + LEDGER_KEY)
        if not isinstance(stored, dict):
            return self._ensure_ledger(self._memory)
        ledger = self._migrate(stored)
        self._memory = ledger
        return ledger

    async def _save(self, ledger: Dict[str, Any]) -> None:
        ledger["updated_at"] = _now()
        self._memory = ledger
        # ttl=0 keeps the ledger in Redis without expiry, so cache eviction
        # under memory pressure never loses the exact token counters.
        await self.cache.set_json(
            self.settings.redis_prefix + LEDGER_KEY,
            ledger,
            ttl=0,
        )

    async def _record_attempt(
        self, result: ProviderResult, prompt: str, language: str, kind: str
    ) -> bool:
        """Add one billed (or successful) provider call to its provider ledger."""
        async with self._lock:
            ledger = await self._load()
            entry = self._provider_ledger(ledger, result.provider)
            counters = entry["counters"]
            usage = result.usage if isinstance(result.usage, dict) else {}
            for name in COUNTER_FIELDS:
                counters[name] = _int(counters.get(name)) + _int(usage.get(name))
            counters["runs"] = _int(counters.get("runs")) + 1
            history = list(entry.get("runs_history") or [])
            history.append(
                {
                    "at": _now(),
                    "kind": kind,
                    "provider": result.provider,
                    "model": result.model,
                    "language": language,
                    "ok": bool(result.ok),
                    "error": str(result.error or "")[:300],
                    "error_class": str(result.error_class or ""),
                    "elapsed_ms": int(result.elapsed_ms),
                    "usage": {name: _int(usage.get(name)) for name in USAGE_FIELDS},
                    "extra": {name: _int(usage.get(name)) for name in EXTRA_FIELDS},
                    "visible_chars": int(result.visible_chars),
                    "reasoning_only": bool(result.reasoning_only),
                    "finish_reason": str(result.finish_reason or ""),
                    "prompt": prompt[:1200],
                    "answer": result.answer,
                    "trace": result.trace,
                }
            )
            entry["runs_history"] = history[-RUNS_KEPT:]
            entry["updated_at"] = _now()
            await self._save(ledger)
            return True

    async def usage_summary(self) -> Dict[str, Any]:
        """Exact usage per provider: live counters, imported baseline, total."""
        ledger = await self._load()
        providers: Dict[str, Any] = {}
        live_totals = _empty_usage()
        baseline_totals = _empty_usage()
        total_totals = _empty_usage()
        for name in PROVIDER_ORDER:
            provider = self.providers[name]
            entry = self._provider_ledger(ledger, name)
            counters = entry["counters"]
            live = {field: _int(counters.get(field)) for field in USAGE_FIELDS}
            baseline = nvidia_baseline() if name == NVIDIA else _empty_usage()
            total = {field: live[field] + baseline[field] for field in USAGE_FIELDS}
            providers[name] = {
                "id": provider.source_id,
                "provider": name,
                "title": provider.title,
                "configured": provider.configured,
                "model": provider.default_model(),
                "runs": _int(counters.get("runs")),
                "usage": {"live": live, "baseline": baseline, "total": total},
                "extra": {field: _int(counters.get(field)) for field in EXTRA_FIELDS},
                "runs_history": list(entry.get("runs_history") or []),
                "updated_at": str(entry.get("updated_at") or ""),
            }
            for field in USAGE_FIELDS:
                live_totals[field] += live[field]
                baseline_totals[field] += baseline[field]
                total_totals[field] += total[field]
        return {
            "providers": providers,
            "totals": {
                "live": live_totals,
                "baseline": baseline_totals,
                "total": total_totals,
            },
            "updated_at": str(ledger.get("updated_at") or ""),
        }

    # -- snapshot --------------------------------------------------------
    async def snapshot(self) -> Dict[str, Any]:
        """The admin dashboard data: every provider's real health and usage."""
        summary = await self.usage_summary()
        state = await self.health.load()
        nvidia_bucket = self.health.provider_bucket(state, NVIDIA)
        nvidia_models = nvidia_bucket.get("models") or {}
        active_models: List[Dict[str, Any]] = []
        for spec in NVIDIA_ACTIVE_MODELS:
            model = spec["model"]
            entry = nvidia_models.get(model) or self.health.default_entry(NVIDIA, model)
            active_models.append(
                {
                    "model": model,
                    "capabilities": dict(spec["capabilities"]),
                    "baseline": dict(spec["baseline"]),
                    "health": entry,
                }
            )
        diagnostic_models: List[Dict[str, Any]] = []
        for spec in NVIDIA_DIAGNOSTIC_MODELS:
            model = spec["model"]
            entry = nvidia_models.get(model) or self.health.default_entry(NVIDIA, model)
            diagnostic_models.append(
                {
                    "model": model,
                    "failure_class": spec["failure_class"],
                    "failure_status": spec["failure_status"],
                    "failure_note": spec["failure_note"],
                    "health": entry,
                }
            )
        sources: List[Dict[str, Any]] = []
        for name in PROVIDER_ORDER:
            prov = summary["providers"][name]
            bucket = self.health.provider_bucket(state, name)
            sources.append(
                {
                    "id": prov["id"],
                    "provider": name,
                    "title": prov["title"],
                    "configured": prov["configured"],
                    "model": prov["model"],
                    "health": {
                        "last_error_class": str(bucket.get("last_error_class") or ""),
                        "last_error_at": str(bucket.get("last_error_at") or ""),
                        "circuit_open_until": float(
                            bucket.get("circuit_open_until") or 0.0
                        ),
                        "last_discovery_at": str(
                            bucket.get("last_discovery_at") or ""
                        ),
                        "listed_count": _int(bucket.get("listed_count")),
                        "discovery_error": str(bucket.get("discovery_error") or ""),
                    },
                    "usage": prov["usage"],
                    "extra": prov["extra"],
                    "runs": prov["runs"],
                    "runs_history": prov["runs_history"],
                    "balance": bucket.get("balance")
                    if isinstance(bucket.get("balance"), dict)
                    else None,
                    "balance_checked_at": str(bucket.get("balance_checked_at") or ""),
                    "balance_note": str(bucket.get("balance_note") or ""),
                    "updated_at": prov["updated_at"],
                }
            )
        return {
            "ok": True,
            "section": SECTION_NAME,
            "section_en": SECTION_NAME_EN,
            "prompt": self.prompt,
            "language": "fa",
            "email": self.email,
            "tasks": list(NVIDIA_TASKS),
            "sources": sources,
            "totals": summary["totals"],
            "nvidia": {
                "baseline": {
                    **nvidia_baseline(),
                    "measured_at": NVIDIA_VERIFIED_AT,
                    "test": NVIDIA_VERIFIED_TEST,
                    "note": NVIDIA_BASELINE_NOTE,
                },
                "active_models": active_models,
                "diagnostic_models": diagnostic_models,
                "active_count": len(NVIDIA_ACTIVE_MODELS),
                "diagnostic_count": len(NVIDIA_DIAGNOSTIC_MODELS),
                "discovery": {
                    "last_check_at": str(nvidia_bucket.get("last_discovery_at") or ""),
                    "listed_count": _int(nvidia_bucket.get("listed_count")),
                    "listed_models": list(nvidia_bucket.get("listed_models") or []),
                    "error": str(nvidia_bucket.get("discovery_error") or ""),
                },
                "revalidation": {
                    "enabled": bool(self.settings.nvidia_revalidation_enabled),
                    "interval_s": float(self.settings.nvidia_revalidate_interval),
                    "batch": int(self.settings.nvidia_revalidate_batch),
                    "state": state.get("revalidation") or {},
                },
            },
            "revalidation": state.get("revalidation") or {},
            "updated_at": summary["updated_at"],
            "note": (
                "اعداد «زنده» از فیلد usage پاسخ واقعی هر ارائه‌دهنده می‌آیند و فقط با "
                "عدد صحیح جمع می‌شوند؛ «پایه» اندازه‌گیری تاریخی تست ۲۰۲۶-۱۲-۲۲ است، نه "
                "موجودی یا اعتبار رایگان باقی‌مانده؛ cached زیرمجموعهٔ prompt و "
                "reasoning زیرمجموعهٔ completion است و دوباره جمع نمی‌شود."
            ),
        }

    async def health_summary(self) -> Dict[str, Any]:
        """A short health view for /health (never holds key values)."""
        state = await self.health.load()
        sources: List[Dict[str, Any]] = []
        for name in PROVIDER_ORDER:
            provider = self.providers[name]
            bucket = self.health.provider_bucket(state, name)
            models_state = bucket.get("models") or {}
            if name == NVIDIA:
                active = [spec["model"] for spec in NVIDIA_ACTIVE_MODELS]
            else:
                active = [provider.default_model()]
            counts = {"healthy": 0, "unverified": 0, "degraded": 0, "unavailable": 0}
            for model in active:
                entry = models_state.get(model) or self.health.default_entry(name, model)
                status = str(entry.get("status") or "unverified")
                if status in counts:
                    counts[status] += 1
            sources.append(
                {
                    "provider": name,
                    "source_id": provider.source_id,
                    "configured": provider.configured,
                    "state": str(bucket.get("last_error_class") or "")
                    or ("up" if provider.configured else "not_configured"),
                    "models": counts,
                    "last_discovery_at": str(bucket.get("last_discovery_at") or ""),
                }
            )
        return {"sources": sources, "revalidation": state.get("revalidation") or {}}

    async def nvidia_health(self) -> Dict[str, Any]:
        """Production readiness of NVIDIA source #2 (never holds key values).

        status: "ok" when at least one active model is eligible, "degraded"
        when the key is set but every active model's circuit is open,
        "unavailable" when some are open and none is eligible, and
        "not_configured" when no key is set (the keyless service still
        answers from the other providers).
        """
        state = await self.health.load()
        now = time.time()
        bucket = self.health.provider_bucket(state, NVIDIA)
        counts = {"healthy": 0, "unverified": 0, "degraded": 0, "unavailable": 0}
        circuits_open = 0
        eligible = 0
        for spec in NVIDIA_ACTIVE_MODELS:
            entry = self.health.peek(state, NVIDIA, spec["model"])
            status = str(entry.get("status") or "unverified")
            if status in counts:
                counts[status] += 1
            if float(entry.get("circuit_open_until") or 0.0) > now:
                circuits_open += 1
            if self.health.eligible(state, NVIDIA, spec["model"], now):
                eligible += 1
        configured = self.providers[NVIDIA].configured
        if not configured:
            overall = "not_configured"
        elif eligible <= 0:
            overall = "unavailable" if circuits_open >= len(NVIDIA_ACTIVE_MODELS) else "degraded"
        elif circuits_open > 0 or counts["unavailable"] > 0 or counts["degraded"] > 0:
            overall = "degraded"
        else:
            overall = "ok"
        summary = await self.usage_summary()
        usage = summary["providers"].get(NVIDIA, {}).get("usage", {})
        revalidation = state.get("revalidation") or {}
        return {
            "ok": overall in ("ok", "degraded", "not_configured"),
            "status": overall,
            "provider": NVIDIA,
            "source_id": 2,
            "configured": configured,
            "active_models": len(NVIDIA_ACTIVE_MODELS),
            "diagnostic_models": len(NVIDIA_DIAGNOSTIC_MODELS),
            "models": counts,
            "eligible_models": eligible,
            "circuits_open": circuits_open,
            "discovery": {
                "last_check_at": str(bucket.get("last_discovery_at") or ""),
                "listed_count": _int(bucket.get("listed_count")),
                "error": str(bucket.get("discovery_error") or ""),
            },
            "revalidation": {
                "enabled": bool(self.settings.nvidia_revalidation_enabled),
                "interval_s": float(self.settings.nvidia_revalidate_interval),
                "batch": int(self.settings.nvidia_revalidate_batch),
                "last_tick_at": str(revalidation.get("last_tick_at") or ""),
                "last_tick_ok": bool(revalidation.get("last_tick_ok")),
                "last_tick_probes": _int(revalidation.get("last_tick_probes")),
            },
            "baseline": {
                **nvidia_baseline(),
                "measured_at": NVIDIA_VERIFIED_AT,
                "note": NVIDIA_BASELINE_NOTE,
            },
            "usage": usage,
            "checked_at": _now(),
        }

    # -- routing ---------------------------------------------------------
    async def _plan(
        self,
        want: str,
        preferred: Optional[str],
        task: str,
        key: Optional[str] = None,
        provider_keys: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        state = await self.health.load()
        now = time.time()
        overrides = provider_keys if isinstance(provider_keys, dict) else {}
        candidates: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []
        providers_to_try = (
            [want] if want in PROVIDER_ORDER else list(PROVIDER_ORDER)
        )
        preferred_provider = ""
        if preferred:
            preferred_provider = (
                NVIDIA if nvidia_model_spec(preferred) is not None else DEEPSEEK
            )
        for pname in providers_to_try:
            provider = self.providers[pname]
            override = str(overrides.get(pname) or "").strip()
            has_key = provider.configured or bool(override) or (
                pname == NVIDIA and bool((key or "").strip())
            )
            if not has_key:
                skipped.append(
                    {"provider": pname, "model": "", "reason": "not_configured"}
                )
                continue
            if not self.health.provider_eligible(state, pname, now):
                skipped.append(
                    {
                        "provider": pname,
                        "model": "",
                        "reason": "provider_circuit_open",
                        "error_class": str(
                            self.health.provider_bucket(state, pname).get(
                                "last_error_class"
                            )
                            or ""
                        ),
                    }
                )
                continue
            use_preferred = preferred if preferred_provider == pname else None
            models = provider.routes(task, use_preferred)
            if not models:
                skipped.append(
                    {
                        "provider": pname,
                        "model": "",
                        "reason": f"no_model_for_task:{task}",
                    }
                )
                continue
            for model in models:
                if use_preferred and model == use_preferred:
                    # An explicitly named model is attempted once even when its
                    # circuit is open: the caller asked for it by name.
                    candidates.append(
                        {"provider": pname, "model": model, "explicit": True}
                    )
                    continue
                if self.health.eligible(state, pname, model, now):
                    candidates.append(
                        {"provider": pname, "model": model, "explicit": False}
                    )
                else:
                    entry = self.health.peek(state, pname, model)
                    skipped.append(
                        {
                            "provider": pname,
                            "model": model,
                            "reason": "circuit_open",
                            "error_class": str(entry.get("error_class") or ""),
                            "next_revalidation_at": float(
                                entry.get("next_revalidation_at") or 0.0
                            ),
                        }
                    )
        return {"candidates": candidates, "skipped": skipped}

    # -- the run ---------------------------------------------------------
    async def run(
        self,
        prompt: Optional[str] = None,
        language: Optional[str] = None,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        task: Optional[str] = None,
        max_tokens: Optional[int] = None,
        failover: Optional[bool] = None,
        timeout: Optional[float] = None,
        key: Optional[str] = None,
        provider_keys: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """One routed request; every billed call is recorded exactly once.

        ``key`` is an ephemeral NVIDIA key for this one run (as before);
        ``provider_keys`` maps a provider name to a server-side key used for
        this run only (the Token Vault's encrypted provider secrets). Neither
        the key values nor ``provider_keys`` are ever echoed in the result.
        """
        started = time.perf_counter()
        text = collapse(prompt or "") or self.prompt
        lang = collapse(language or "")[:12] or "fa"
        want = (provider or "").strip().lower() or "auto"
        if want not in ("auto", DEEPSEEK, NVIDIA):
            want = "auto"
        wanted_task = (task or "chat").strip().lower()
        if wanted_task not in NVIDIA_TASKS:
            wanted_task = "chat"
        preferred = collapse(model or "") or None
        allow_failover = (
            bool(self.settings.free_tokens_failover)
            if failover is None
            else bool(failover)
        )
        base: Dict[str, Any] = {
            "section": SECTION_NAME,
            "section_en": SECTION_NAME_EN,
            "prompt": text[:6000],
            "language": lang,
            "requested_provider": want,
            "requested_model": preferred or "",
            "task": wanted_task,
        }
        plan = await self._plan(want, preferred, wanted_task, key, provider_keys)
        candidates = list(plan["candidates"])
        if not allow_failover:
            candidates = candidates[:1]
        candidates = candidates[: max(1, int(self.settings.nvidia_max_attempts))]
        if not candidates:
            overrides = provider_keys if isinstance(provider_keys, dict) else {}
            configured = (
                any(p.configured for p in self.providers.values())
                or bool((key or "").strip())
                or any(bool(str(value or "").strip()) for value in overrides.values())
            )
            error = "not_configured" if not configured else "no_healthy_model"
            message = (
                "کلید هیچ ارائه‌دهنده‌ای ثبت نشده است. AIGAMERIA_DEEPSEEK_API_KEY یا "
                "AIGAMERIA_NVIDIA_API_KEY را روی سرور تنظیم کنید."
                if error == "not_configured"
                else "هیچ مدل سالمی برای این درخواست پیدا نشد (مدار مدل‌ها باز است)."
            )
            diagnostics.record(
                "free_tokens.no_candidate", f"{error}: {plan['skipped']}"
            )
            summary = await self.usage_summary()
            return {
                "ok": False,
                "error": error,
                "message": message,
                "provider": "",
                "model": "",
                "attempts": [],
                "skipped": plan["skipped"],
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
                "recorded": False,
                "usage": _empty_usage(),
                "totals": summary["totals"],
                **base,
            }

        attempts: List[Dict[str, Any]] = []
        winner: Optional[ProviderResult] = None
        overrides = provider_keys if isinstance(provider_keys, dict) else {}
        for index, cand in enumerate(candidates):
            pname = str(cand["provider"])
            mname = str(cand["model"])
            prov = self.providers[pname]
            use_key = str(overrides.get(pname) or "").strip()
            if not use_key and pname == NVIDIA and (key or "").strip():
                use_key = str(key or "").strip()
            res = await prov.complete(
                model=mname,
                prompt=text,
                language=lang,
                max_tokens=max_tokens,
                timeout=timeout,
                key=use_key or None,
            )
            attempt = {
                "attempt": index + 1,
                "explicit": bool(cand.get("explicit")),
                **res.to_dict(),
            }
            billed = any(
                _int(res.usage.get(name)) > 0
                for name in ("prompt_tokens", "completion_tokens", "total_tokens")
            )
            recorded = False
            if billed or res.ok:
                recorded = await self._record_attempt(res, text, lang, kind="run")
            attempt["recorded"] = recorded
            attempts.append(attempt)
            if res.ok:
                await self.health.record_success(pname, mname, res.elapsed_ms)
                winner = res
                break
            if res.error_class and res.error_class not in REQUEST_CLASSES:
                await self.health.record_failure(
                    pname, mname, res.error_class, res.status, res.error
                )
            diagnostics.record(
                "free_tokens.attempt",
                f"{pname}/{mname} {res.error_class or res.status}: {res.error[:160]}",
            )
            if res.error_class in REQUEST_CLASSES:
                break

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        summary = await self.usage_summary()
        if winner is None:
            last = attempts[-1] if attempts else {}
            used = _empty_usage()
            for item in attempts:
                item_usage = (
                    item.get("usage") if isinstance(item.get("usage"), dict) else {}
                )
                for name in USAGE_FIELDS:
                    used[name] += _int(item_usage.get(name))
            return {
                "ok": False,
                "error": str(last.get("error_class") or "failed"),
                "message": str(last.get("error") or "all candidate models failed"),
                "provider": str(last.get("provider") or ""),
                "model": str(last.get("model") or ""),
                "attempts": attempts,
                "skipped": plan["skipped"],
                "elapsed_ms": elapsed_ms,
                "recorded": any(bool(item.get("recorded")) for item in attempts),
                "usage": used,
                "totals": summary["totals"],
                "provider_usage": summary["providers"]
                .get(str(last.get("provider") or ""), {})
                .get("usage", {}),
                **base,
            }
        failover_from = [
            f"{item.get('provider')}:{item.get('model')}" for item in attempts[:-1]
        ]
        provider_usage = summary["providers"].get(winner.provider, {}).get("usage", {})
        return {
            "ok": True,
            "provider": winner.provider,
            "model": winner.model,
            "attempts": attempts,
            "failover_from": failover_from,
            "skipped": plan["skipped"],
            "elapsed_ms": elapsed_ms,
            "recorded": any(bool(item.get("recorded")) for item in attempts),
            "usage": {
                name: _int((winner.usage or {}).get(name)) for name in USAGE_FIELDS
            },
            "extra": {
                name: _int((winner.usage or {}).get(name)) for name in EXTRA_FIELDS
            },
            "totals": summary["totals"],
            "provider_usage": provider_usage,
            "answer": winner.answer,
            "text": winner.visible_text,
            "visible_chars": winner.visible_chars,
            "reasoning_only": winner.reasoning_only,
            "finish_reason": winner.finish_reason,
            "trace": winner.trace,
            **base,
        }

    # -- live availability check -----------------------------------------
    async def check_live(self, key: Optional[str] = None) -> Dict[str, Any]:
        """Live availability check now: GET /models (+ DeepSeek balance)."""
        results: List[Dict[str, Any]] = []
        for name in PROVIDER_ORDER:
            provider = self.providers[name]
            has_key = provider.configured or (
                name == NVIDIA and bool((key or "").strip())
            )
            if not has_key:
                results.append(
                    {
                        "provider": name,
                        "configured": False,
                        "ok": False,
                        "error": "not_configured",
                    }
                )
                continue
            if name == NVIDIA:
                discovery = await provider.discover(key=key)
            else:
                discovery = await provider.discover()
            await self.health.record_discovery(
                name,
                discovery.get("models") or [],
                str(discovery.get("error_class") or ""),
                str(discovery.get("error") or ""),
                _int(discovery.get("status")),
            )
            balance, note = await provider.balance()
            await self.health.record_balance(name, balance, note)
            results.append(
                {
                    "provider": name,
                    "configured": True,
                    "ok": bool(discovery.get("ok")),
                    "status": _int(discovery.get("status")),
                    "listed": _int(discovery.get("count")),
                    "error_class": str(discovery.get("error_class") or ""),
                    "error": str(discovery.get("error") or ""),
                    "balance": balance,
                    "balance_note": note,
                    "checked_at": _now(),
                }
            )
        configured = [item for item in results if item.get("configured")]
        return {
            "ok": bool(configured) and all(item.get("ok") for item in configured),
            "at": _now(),
            "results": results,
        }

    # -- NVIDIA live verification ----------------------------------------
    async def verify_nvidia(self, key: Optional[str] = None) -> Dict[str, Any]:
        """Real HTTP acceptance run of NVIDIA: auth, discovery, one call per active model."""
        provider = self.providers[NVIDIA]
        if not provider.configured and not (key or "").strip():
            return {
                "ok": False,
                "error": "not_configured",
                "message": (
                    "کلید NVIDIA ثبت نشده است. AIGAMERIA_NVIDIA_API_KEY را روی سرور "
                    "(فایل .env یا متغیر محیطی) تنظیم کنید."
                ),
            }
        started = time.perf_counter()
        budget = max(10.0, float(self.settings.nvidia_verify_budget))
        deadline = started + budget
        discovery = await provider.discover(key=key)
        await self.health.record_discovery(
            NVIDIA,
            discovery.get("models") or [],
            str(discovery.get("error_class") or ""),
            str(discovery.get("error") or ""),
            _int(discovery.get("status")),
        )
        checks: List[Dict[str, Any]] = [
            {
                "check": "authentication + model discovery",
                "ok": bool(discovery.get("ok")),
                "status": _int(discovery.get("status")),
                "listed": _int(discovery.get("count")),
                "error_class": str(discovery.get("error_class") or ""),
                "error": str(discovery.get("error") or ""),
            }
        ]
        listed = discovery.get("models") or []
        listed_active = [
            spec["model"]
            for spec in NVIDIA_ACTIVE_MODELS
            if spec["model"] in listed
        ]
        checks.append(
            {
                "check": "all 7 active models listed",
                "ok": len(listed_active) == len(NVIDIA_ACTIVE_MODELS),
                "listed_active": len(listed_active),
            }
        )
        models_report: List[Dict[str, Any]] = []
        for spec in NVIDIA_ACTIVE_MODELS:
            model = spec["model"]
            remaining = deadline - time.perf_counter()
            if remaining <= 2.0:
                zero = {name: 0 for name in USAGE_FIELDS}
                checks.append(
                    {
                        "check": f"model {model}",
                        "ok": False,
                        "status": 0,
                        "error_class": "budget_exhausted",
                        "error": "verify budget exhausted before this model",
                        "usage": zero,
                    }
                )
                models_report.append(
                    {
                        "model": model,
                        "ok": False,
                        "status": 0,
                        "error_class": "budget_exhausted",
                        "error": "verify budget exhausted before this model",
                        "usage": zero,
                        "reasoning_only": False,
                        "visible_chars": 0,
                        "finish_reason": "",
                        "elapsed_ms": 0,
                        "recorded": False,
                        "invariants": {},
                        "capabilities": dict(spec["capabilities"]),
                        "baseline": dict(spec["baseline"]),
                    }
                )
                continue
            res = await provider.complete(
                model=model,
                prompt=NVIDIA_VERIFY_PROMPT,
                language="en",
                max_tokens=64,
                timeout=min(float(self.settings.nvidia_verify_timeout), max(2.0, remaining)),
                key=key,
            )
            usage = res.usage if isinstance(res.usage, dict) else parse_usage(NVIDIA, {})
            billed = any(
                _int(usage.get(name)) > 0
                for name in ("prompt_tokens", "completion_tokens", "total_tokens")
            )
            recorded = False
            if billed or res.ok:
                recorded = await self._record_attempt(
                    res, NVIDIA_VERIFY_PROMPT, "en", kind="verify"
                )
            if res.ok:
                await self.health.record_success(NVIDIA, model, res.elapsed_ms)
            elif res.error_class:
                await self.health.record_failure(
                    NVIDIA, model, res.error_class, res.status, res.error
                )
            invariants = {
                "total_is_prompt_plus_completion": _int(usage.get("total_tokens"))
                == _int(usage.get("prompt_tokens"))
                + _int(usage.get("completion_tokens")),
                "reasoning_within_completion": _int(usage.get("reasoning_tokens"))
                <= _int(usage.get("completion_tokens")),
                "cached_within_prompt": _int(usage.get("cached_tokens"))
                <= _int(usage.get("prompt_tokens")),
                "reasoning_not_visible": (not res.reasoning_only)
                or not res.visible_text,
            }
            checks.append(
                {
                    "check": f"model {model}",
                    "ok": bool(res.ok) and all(invariants.values()),
                    "status": res.status,
                    "error_class": res.error_class,
                    "error": res.error,
                    "usage": {name: _int(usage.get(name)) for name in USAGE_FIELDS},
                }
            )
            models_report.append(
                {
                    "model": model,
                    "ok": bool(res.ok),
                    "status": res.status,
                    "error_class": res.error_class,
                    "error": res.error,
                    "usage": {name: _int(usage.get(name)) for name in USAGE_FIELDS},
                    "reasoning_only": bool(res.reasoning_only),
                    "visible_chars": int(res.visible_chars),
                    "finish_reason": res.finish_reason,
                    "elapsed_ms": int(res.elapsed_ms),
                    "recorded": recorded,
                    "invariants": invariants,
                    "capabilities": dict(spec["capabilities"]),
                    "baseline": dict(spec["baseline"]),
                }
            )
        ok = all(bool(item.get("ok")) for item in checks)
        summary = await self.usage_summary()
        return {
            "ok": ok,
            "finished_at": _now(),
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
            "checks": checks,
            "models": models_report,
            "totals": summary["totals"],
            "nvidia_usage": summary["providers"].get(NVIDIA, {}).get("usage", {}),
            "note": (
                "هر درخواست واقعی بود و usage دقیق آن در دفترکل NVIDIA ثبت شد؛ "
                "«پایه» جدا از این اجرای زنده گزارش می‌شود."
            ),
        }

    # -- background revalidation -----------------------------------------
    async def revalidate(self, limit: Optional[int] = None) -> Dict[str, Any]:
        """One bounded revalidation tick: discovery + at most N due probes."""
        provider = self.providers[NVIDIA]
        if not provider.configured:
            return {"ok": False, "error": "not_configured", "at": _now()}
        started = time.perf_counter()
        batch = max(1, int(limit or self.settings.nvidia_revalidate_batch))
        discovery = await provider.discover()
        await self.health.record_discovery(
            NVIDIA,
            discovery.get("models") or [],
            str(discovery.get("error_class") or ""),
            str(discovery.get("error") or ""),
            _int(discovery.get("status")),
        )
        probes: List[Dict[str, Any]] = []
        if discovery.get("ok"):
            state = await self.health.load()
            now = time.time()
            due: List[Any] = []
            for spec in list(NVIDIA_ACTIVE_MODELS) + list(NVIDIA_DIAGNOSTIC_MODELS):
                model = spec["model"]
                entry = self.health.peek(state, NVIDIA, model)
                if (
                    entry.get("status") == "healthy"
                    and entry.get("group") == "active"
                ):
                    continue
                if float(entry.get("next_revalidation_at") or 0.0) > now:
                    continue
                due.append((float(entry.get("next_revalidation_at") or 0.0), model))
            due.sort()
            for _, model in due[:batch]:
                res = await provider.complete(
                    model=model,
                    prompt=NVIDIA_VERIFY_PROMPT,
                    language="en",
                    max_tokens=16,
                    timeout=self.settings.nvidia_probe_timeout,
                )
                usage = res.usage if isinstance(res.usage, dict) else parse_usage(NVIDIA, {})
                recorded = False
                if _int(usage.get("total_tokens")) > 0 or res.ok:
                    recorded = await self._record_attempt(
                        res, NVIDIA_VERIFY_PROMPT, "en", kind="revalidation"
                    )
                if res.ok:
                    await self.health.record_success(NVIDIA, model, res.elapsed_ms)
                elif res.error_class:
                    await self.health.record_failure(
                        NVIDIA, model, res.error_class, res.status, res.error
                    )
                probes.append(
                    {
                        "model": model,
                        "ok": bool(res.ok),
                        "status": res.status,
                        "error_class": res.error_class,
                        "error": res.error,
                        "usage": {name: _int(usage.get(name)) for name in USAGE_FIELDS},
                        "elapsed_ms": int(res.elapsed_ms),
                        "recorded": recorded,
                    }
                )
        report = {
            "ok": True,
            "at": _now(),
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
            "discovery": {
                "ok": bool(discovery.get("ok")),
                "status": _int(discovery.get("status")),
                "listed": _int(discovery.get("count")),
                "error": str(discovery.get("error") or ""),
            },
            "probes": probes,
            "batch": batch,
        }
        await self.health.record_revalidation(report)
        return report

    def start_background(self) -> None:
        if not bool(self.settings.nvidia_revalidation_enabled):
            return
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._background_loop())

    async def stop_background(self) -> None:
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            pass

    async def _background_loop(self) -> None:
        interval = max(60.0, float(self.settings.nvidia_revalidate_interval))
        while True:
            await asyncio.sleep(interval)
            try:
                if not self.providers[NVIDIA].configured:
                    continue
                await self.revalidate()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("free tokens revalidation tick failed: %s", exc)
                diagnostics.record("free_tokens.revalidation", exc)

    # -- the report email ------------------------------------------------
    async def email_report(self, to: Optional[str] = None) -> Dict[str, Any]:
        """A ready email draft with the exact per-provider totals. Nothing is sent."""
        summary = await self.usage_summary()
        totals = summary["totals"]
        target = collapse(to or "") or self.email
        subject = (
            f"{SECTION_NAME} — {totals['total']['total_tokens']:,} توکن "
            f"(زنده {totals['live']['total_tokens']:,} + پایه {totals['baseline']['total_tokens']:,})"
        )
        lines = [
            f"{SECTION_NAME} ({SECTION_NAME_EN})",
            f"زمان گزارش (UTC): {_now()}",
            "",
            "جمع همهٔ منابع (زنده + پایه):",
            f"  total: {totals['total']['total_tokens']:,}"
            f" = prompt {totals['total']['prompt_tokens']:,} + completion {totals['total']['completion_tokens']:,}",
            f"  reasoning (زیرمجموعهٔ completion): {totals['total']['reasoning_tokens']:,}",
            f"  cached (زیرمجموعهٔ prompt): {totals['total']['cached_tokens']:,}",
            f"  live: {totals['live']['total_tokens']:,} | baseline: {totals['baseline']['total_tokens']:,}",
            "",
        ]
        for name in PROVIDER_ORDER:
            prov = summary["providers"][name]
            usage = prov["usage"]
            live = usage["live"]
            baseline = usage["baseline"]
            lines.extend(
                [
                    f"[{prov['id']}] {prov['title']} ({name}) — configured: "
                    f"{'yes' if prov['configured'] else 'no'}",
                    f"  live total: {live['total_tokens']:,} | baseline: {baseline['total_tokens']:,}",
                    f"  live prompt: {live['prompt_tokens']:,} | completion: {live['completion_tokens']:,}"
                    f" | reasoning: {live['reasoning_tokens']:,} | cached: {live['cached_tokens']:,}",
                    f"  runs: {prov['runs']:,}",
                    "",
                ]
            )
        history = (
            (summary["providers"].get(NVIDIA, {}) or {}).get("runs_history") or []
        )
        if history:
            lines.append("آخرین اجراهای NVIDIA:")
            for item in reversed(history[-5:]):
                item_usage = (
                    item.get("usage") if isinstance(item.get("usage"), dict) else {}
                )
                verdict = "OK" if item.get("ok") else "FAILED"
                lines.append(
                    f"- {item.get('at', '')} | {item.get('model', '')} | "
                    f"{_int(item_usage.get('total_tokens')):,} توکن | "
                    f"{_int(item.get('elapsed_ms'))} ms | {verdict}"
                )
            lines.append("")
        lines.append(NVIDIA_BASELINE_NOTE)
        body = "\n".join(lines)
        mailto = f"mailto:{target}?subject={quote(subject)}&body={quote(body)}"
        return {
            "ok": True,
            "to": target,
            "subject": subject,
            "text": body,
            "mailto": mailto,
            "totals": totals,
            "note": "این فقط پیش‌نویس ایمیل است؛ چیزی از سرور فرستاده نمی‌شود.",
        }
