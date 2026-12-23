from __future__ import annotations

import asyncio
import json
import time
from typing import Any, List

import httpx

from app.cache import ResponseCache, redact_url
from app.config import Settings
from app.free_tokens import FreeTokenReservoir
from app.token_providers import (
    DEEPSEEK,
    NVIDIA,
    NVIDIA_ACTIVE_MODELS,
    NVIDIA_DIAGNOSTIC_MODELS,
    NvidiaProvider,
    USAGE_FIELDS,
    HealthTracker,
    classify_failure,
    nvidia_active_ids,
    nvidia_baseline,
    nvidia_diagnostic_ids,
    nvidia_model_spec,
    nvidia_routes,
    parse_usage,
    redact_secrets,
)


class _FakeCache:
    """In-memory stand-in for the Redis JSON tier of ResponseCache."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    async def get_json(self, key: str) -> Any:
        return self.data.get(key)

    async def set_json(self, key: str, value: Any, ttl: int | None = None) -> None:
        self.data[key] = value


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "deepseek_api_key": "",
        "deepseek_model": "deepseek-flash",
        "nvidia_api_key": "",
        "redis_prefix": "test_adk:",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _clear_key_env(monkeypatch: Any) -> None:
    for name in (
        "NVIDIA_API_KEY",
        "DEEPSEEK_API_KEY",
        "AIGAMERIA_NVIDIA_API_KEY",
        "AIGAMERIA_DEEPSEEK_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)


def _nvidia_reply(
    *,
    content: str = "ok",
    finish_reason: str = "stop",
    prompt: int = 23,
    completion: int = 16,
    reasoning: int = 14,
    cached: int = 0,
) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "model": "test-model",
        "choices": [
            {
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
            "prompt_tokens_details": {"cached_tokens": cached},
            "completion_tokens_details": {"reasoning_tokens": reasoning},
        },
    }


def _deepseek_reply() -> dict[str, Any]:
    answer = {"summary": "خلاصه", "steps": ["یک"]}
    return {
        "id": "chatcmpl-test",
        "model": "deepseek-flash",
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": json.dumps(answer, ensure_ascii=False),
                    "server_tool_calls": [
                        {
                            "index": 0,
                            "calls": [
                                {
                                    "type": "deepseek_web_search",
                                    "kind": "deep_search",
                                    "action": {"type": "search", "queries": ["free tokens"]},
                                    "status": "completed",
                                    "sources": [{"url": "https://example.com/x", "title": "X"}],
                                }
                            ],
                        }
                    ],
                    "annotations": [
                        {
                            "type": "url_citation",
                            "url_citation": {"url": "https://example.com/x", "title": "X"},
                        }
                    ],
                }
            }
        ],
        "usage": {
            "prompt_tokens": 1905,
            "completion_tokens": 72,
            "total_tokens": 1977,
            "prompt_cache_hit_tokens": 1024,
            "prompt_cache_miss_tokens": 881,
            "completion_tokens_details": {"reasoning_tokens": 31},
            "server_tool_use": {"tool_search": 2, "tool_fetch": 1},
        },
    }


# -- registry and baseline --------------------------------------------------
def test_registry_has_seven_active_and_twenty_six_diagnostic_models() -> None:
    assert len(NVIDIA_ACTIVE_MODELS) == 7
    assert len(NVIDIA_DIAGNOSTIC_MODELS) == 26
    active = set(nvidia_active_ids())
    diagnostic = set(nvidia_diagnostic_ids())
    assert active.isdisjoint(diagnostic)
    assert len(active | diagnostic) == 33


def test_diagnostic_registry_keeps_the_verified_failure_classes() -> None:
    counts: dict[str, int] = {}
    for spec in NVIDIA_DIAGNOSTIC_MODELS:
        counts[spec["failure_class"]] = counts.get(spec["failure_class"], 0) + 1
    assert counts == {
        "account_404": 11,
        "endpoint_404": 4,
        "degraded_400": 3,
        "safety_503": 1,
        "timeout": 7,
    }


def test_baseline_is_the_verified_2026_12_22_measurement() -> None:
    baseline = nvidia_baseline()
    assert baseline == {
        "prompt_tokens": 193,
        "completion_tokens": 98,
        "reasoning_tokens": 92,
        "cached_tokens": 48,
        "total_tokens": 291,
    }
    # The reported total is prompt + completion only; cached and reasoning are
    # subsets, never added on top.
    assert baseline["total_tokens"] == baseline["prompt_tokens"] + baseline["completion_tokens"]
    assert baseline["reasoning_tokens"] <= baseline["completion_tokens"]
    assert baseline["cached_tokens"] <= baseline["prompt_tokens"]


def test_active_models_carry_only_verified_capabilities() -> None:
    for spec in NVIDIA_ACTIVE_MODELS:
        caps = spec["capabilities"]
        assert caps["chat"] is True
        assert caps["streaming"] == "unverified"
        assert caps["vision"] == "unverified"
        assert caps["embeddings"] is False
        assert caps["visible_text"] in ("verified", "empty_at_16_tokens")
    laguna = nvidia_model_spec("poolside/laguna-xs-2.1")
    assert laguna is not None
    assert laguna["capabilities"]["reasoning"] is False
    assert laguna["capabilities"]["visible_text"] == "verified"
    assert laguna["baseline"]["cached_tokens"] == 48
    ultra = nvidia_model_spec("nvidia/nemotron-3-ultra-550b-a55b")
    assert ultra is not None
    assert ultra["capabilities"]["reasoning"] is True
    assert ultra["capabilities"]["visible_text"] == "verified"
    assert nvidia_model_spec("nvidia/ising-calibration-1.5-31b")["kind"] == "diagnostic"


def test_routing_uses_capabilities_not_one_size_fits_all() -> None:
    chat = nvidia_routes("chat")
    assert len(chat) == 7
    assert chat[0] == "nvidia/nemotron-3-ultra-550b-a55b"
    reasoned = nvidia_routes("reasoning")
    assert "poolside/laguna-xs-2.1" not in reasoned
    assert len(reasoned) == 6
    visible = nvidia_routes("visible")
    assert set(visible) == {
        "nvidia/nemotron-3-ultra-550b-a55b",
        "poolside/laguna-xs-2.1",
    }
    # the 26 diagnostic models are never auto-routed
    for model in nvidia_diagnostic_ids():
        assert model not in chat
    explicit = nvidia_routes("chat", preferred="nvidia/ising-calibration-1.5-31b")
    assert explicit[0] == "nvidia/ising-calibration-1.5-31b"
    assert len(explicit) == 8


# -- failure classification and usage parsing -------------------------------
def test_classify_failure_names_each_class() -> None:
    assert classify_failure(401, "Authentication Fails") == "auth"
    assert classify_failure(402, "insufficient balance") == "balance"
    assert classify_failure(404, "Function not found for account 'a'") == "account_404"
    assert classify_failure(404, "Function id 'a' not found in account 'b'") == "account_404"
    assert classify_failure(404, "404 page not found") == "endpoint_404"
    assert classify_failure(400, "DEGRADED function cannot be invoked") == "degraded_400"
    assert classify_failure(400, "bad max_tokens") == "invalid_request"
    assert classify_failure(503, "content safety screening is temporarily unavailable") == "safety_503"
    assert classify_failure(503, "upstream down") == "server_error"
    assert classify_failure(429, "too many requests") == "rate_limited"
    assert classify_failure(500, "internal error") == "server_error"
    assert classify_failure(0, "connect failed") == "network"
    assert classify_failure(0, "", timed_out=True) == "timeout"
    assert classify_failure(200, "The model failed to generate", timed_out=False) == "generation_failed"


def test_parse_usage_never_double_counts_cached_or_reasoning() -> None:
    laguna = parse_usage(
        NVIDIA,
        {
            "prompt_tokens": 50,
            "completion_tokens": 2,
            "total_tokens": 52,
            "prompt_tokens_details": {"cached_tokens": 48},
            "completion_tokens_details": {"reasoning_tokens": 0},
        },
    )
    assert laguna["prompt_tokens"] == 50
    assert laguna["cached_tokens"] == 48
    assert laguna["total_tokens"] == 52  # not 50 + 2 + 48
    reasoning = parse_usage(
        NVIDIA,
        {
            "prompt_tokens": 23,
            "completion_tokens": 16,
            "total_tokens": 39,
            "completion_tokens_details": {"reasoning_tokens": 16},
        },
    )
    assert reasoning["total_tokens"] == 39  # not 23 + 16 + 16
    assert reasoning["reasoning_tokens"] == 16
    deepseek = parse_usage(
        DEEPSEEK,
        {
            "prompt_tokens": 1905,
            "completion_tokens": 72,
            "total_tokens": 1977,
            "prompt_cache_hit_tokens": 1024,
            "prompt_cache_miss_tokens": 881,
            "completion_tokens_details": {"reasoning_tokens": 31},
            "server_tool_use": {"tool_search": 2, "tool_fetch": 1},
        },
    )
    assert deepseek["cached_tokens"] == 1024
    assert deepseek["cache_miss_tokens"] == 881
    assert deepseek["reasoning_tokens"] == 31
    assert deepseek["searches"] == 2
    assert deepseek["fetches"] == 1
    assert deepseek["total_tokens"] == 1977
    messages = parse_usage(
        DEEPSEEK,
        {
            "input_tokens": 1905,
            "output_tokens": 72,
            "cache_read_input_tokens": 1024,
            "output_tokens_details": {"thinking_tokens": 12},
        },
    )
    assert messages["prompt_tokens"] == 1905
    assert messages["completion_tokens"] == 72
    assert messages["total_tokens"] == 1977
    assert messages["cached_tokens"] == 1024
    assert messages["reasoning_tokens"] == 12


# -- health and circuit breaker ---------------------------------------------
def test_health_circuit_opens_and_blocks_retry_until_revalidated() -> None:
    async def scenario() -> None:
        settings = _settings(nvidia_api_key="local-test-value", nvidia_cooldown_seconds=120.0)
        cache = _FakeCache()
        health = HealthTracker(settings, cache)
        model = "nvidia/nemotron-3-ultra-550b-a55b"
        state = await health.load()
        assert health.eligible(state, NVIDIA, model) is True  # unverified is eligible
        await health.record_failure(NVIDIA, model, "timeout", 0, "no response")
        state = await health.load()
        entry = health.peek(state, NVIDIA, model)
        assert entry["status"] == "degraded"
        assert entry["failures"] == 1
        assert entry["circuit_open_until"] > time.time()
        assert entry["next_revalidation_at"] > time.time()
        assert health.eligible(state, NVIDIA, model) is False
        await health.record_success(NVIDIA, model, 900)
        state = await health.load()
        entry = health.peek(state, NVIDIA, model)
        assert entry["status"] == "healthy"
        assert entry["failures"] == 0
        assert entry["circuit_open_until"] == 0.0
        assert health.eligible(state, NVIDIA, model) is True
        # a diagnostic model is unavailable from the registry and not eligible
        diag = health.peek(state, NVIDIA, "nvidia/ising-calibration-1.5-31b")
        assert diag["status"] == "unavailable"
        assert diag["error_class"] == "degraded_400"
        assert health.eligible(state, NVIDIA, "nvidia/ising-calibration-1.5-31b") is False

    asyncio.run(scenario())


def test_persistent_failure_uses_the_long_unavailable_cooldown() -> None:
    async def scenario() -> None:
        settings = _settings(
            nvidia_api_key="local-test-value",
            nvidia_unavailable_cooldown_seconds=7200.0,
        )
        health = HealthTracker(settings, _FakeCache())
        model = "nvidia/ising-calibration-1.5-31b"
        before = time.time()
        await health.record_failure(NVIDIA, model, "degraded_400", 400, "DEGRADED")
        state = await health.load()
        entry = health.peek(state, NVIDIA, model)
        assert entry["status"] == "unavailable"
        assert entry["circuit_open_until"] >= before + 7000.0

    asyncio.run(scenario())


def test_provider_level_auth_failure_blocks_the_whole_provider() -> None:
    async def scenario() -> None:
        settings = _settings(deepseek_api_key="local-test-value")
        health = HealthTracker(settings, _FakeCache())
        state = await health.load()
        assert health.provider_eligible(state, DEEPSEEK) is True
        await health.record_failure(DEEPSEEK, "deepseek-flash", "auth", 401, "invalid key")
        state = await health.load()
        assert health.provider_eligible(state, DEEPSEEK) is False
        assert health.provider_bucket(state, DEEPSEEK)["last_error_class"] == "auth"

    asyncio.run(scenario())


def test_discovery_marks_unlisted_models_and_restores_them() -> None:
    async def scenario() -> None:
        settings = _settings(nvidia_api_key="local-test-value")
        health = HealthTracker(settings, _FakeCache())
        missing = "nvidia/nemotron-3-ultra-550b-a55b"
        listed = [model for model in nvidia_active_ids() if model != missing]
        await health.record_discovery(NVIDIA, listed)
        state = await health.load()
        entry = health.peek(state, NVIDIA, missing)
        assert entry["status"] == "unavailable"
        assert entry["error_class"] == "not_listed"
        assert health.eligible(state, NVIDIA, missing) is False
        await health.record_discovery(NVIDIA, nvidia_active_ids())
        state = await health.load()
        entry = health.peek(state, NVIDIA, missing)
        assert entry["status"] == "unverified"
        assert entry["error_class"] == ""
        assert health.eligible(state, NVIDIA, missing) is True
        # a failed discovery marks the provider-level error
        await health.record_discovery(NVIDIA, [], "auth", "invalid key", 401)
        state = await health.load()
        assert health.provider_eligible(state, NVIDIA) is False
        assert health.provider_bucket(state, NVIDIA)["last_error_class"] == "auth"

    asyncio.run(scenario())


# -- reservoir runs ---------------------------------------------------------
def test_reservoir_run_records_nvidia_exact_usage_and_aggregates() -> None:
    captured: List[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("authorization"),
                "body": body,
            }
        )
        return httpx.Response(200, json=_nvidia_reply(content="ok", prompt=23, completion=16, reasoning=14))

    async def scenario() -> Any:
        settings = _settings(nvidia_api_key="local-test-value")
        cache = _FakeCache()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reservoir = FreeTokenReservoir(settings, client, cache)
            first = await reservoir.run(
                prompt="hi", provider=NVIDIA, model="nvidia/nemotron-3-ultra-550b-a55b",
                task="chat", failover=False,
            )
            second = await reservoir.run(
                prompt="hi", provider=NVIDIA, model="nvidia/nemotron-3-ultra-550b-a55b",
                task="chat", failover=False,
            )
            snap = await reservoir.snapshot()
            email = await reservoir.email_report()
        return first, second, snap, email

    first, second, snap, email = asyncio.run(scenario())
    assert captured[0]["url"] == "https://integrate.api.nvidia.com/v1/chat/completions"
    assert captured[0]["auth"] == "Bearer local-test-value"
    assert captured[0]["body"]["model"] == "nvidia/nemotron-3-ultra-550b-a55b"
    assert captured[0]["body"]["stream"] is False
    assert "tools" not in captured[0]["body"]

    assert first["ok"] is True
    assert first["usage"] == {
        "prompt_tokens": 23,
        "completion_tokens": 16,
        "reasoning_tokens": 14,
        "cached_tokens": 0,
        "total_tokens": 39,
    }
    assert first["totals"]["live"]["total_tokens"] == 39
    assert first["totals"]["baseline"]["total_tokens"] == 291
    assert first["totals"]["total"]["total_tokens"] == 330
    assert first["failover_from"] == []
    assert first["recorded"] is True

    assert second["totals"]["live"]["total_tokens"] == 78
    assert second["totals"]["total"]["total_tokens"] == 369

    sources = {item["provider"]: item for item in snap["sources"]}
    nvidia = sources[NVIDIA]
    deepseek = sources[DEEPSEEK]
    assert nvidia["usage"]["live"]["total_tokens"] == 78
    assert nvidia["usage"]["baseline"]["total_tokens"] == 291
    assert nvidia["usage"]["total"]["total_tokens"] == 369
    assert nvidia["runs"] == 2
    assert len(nvidia["runs_history"]) == 2
    assert deepseek["usage"]["live"]["total_tokens"] == 0
    assert deepseek["usage"]["baseline"]["total_tokens"] == 0
    assert snap["totals"]["total"]["total_tokens"] == 369

    nvidia_baseline_section = snap["nvidia"]["baseline"]
    assert nvidia_baseline_section == {
        "prompt_tokens": 193,
        "completion_tokens": 98,
        "reasoning_tokens": 92,
        "cached_tokens": 48,
        "total_tokens": 291,
        "measured_at": "2026-12-22",
        "test": nvidia_baseline_section["test"],
        "note": nvidia_baseline_section["note"],
    }
    assert "NOT remaining quota" in nvidia_baseline_section["note"]
    assert nvidia["balance"] is None

    assert "369" in email["text"]
    assert "(زنده 78 + پایه 291)" in email["subject"]
    assert "[2] NVIDIA" in email["text"]
    assert "[1] DeepSeek" in email["text"]
    assert email["mailto"].startswith("mailto:tokens@aigameria.com?")


def test_reservoir_failover_records_only_the_answering_model() -> None:
    calls: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content.decode("utf-8"))["model"]
        calls.append(model)
        if model == "nvidia/ising-calibration-1.5-31b":
            return httpx.Response(
                400,
                json={
                    "status": 400,
                    "title": "Bad Request",
                    "detail": "Function id 'x': DEGRADED function cannot be invoked",
                },
            )
        return httpx.Response(200, json=_nvidia_reply(content="ok"))

    async def scenario() -> Any:
        settings = _settings(nvidia_api_key="local-test-value")
        cache = _FakeCache()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reservoir = FreeTokenReservoir(settings, client, cache)
            result = await reservoir.run(
                prompt="hi", provider=NVIDIA, model="nvidia/ising-calibration-1.5-31b",
                task="chat", failover=True,
            )
            snap = await reservoir.snapshot()
        return result, snap

    result, snap = asyncio.run(scenario())
    assert result["ok"] is True
    assert result["model"] != "nvidia/ising-calibration-1.5-31b"
    assert calls[0] == "nvidia/ising-calibration-1.5-31b"
    assert len(calls) == 2
    assert len(result["attempts"]) == 2
    assert result["attempts"][0]["ok"] is False
    assert result["attempts"][0]["error_class"] == "degraded_400"
    assert result["attempts"][0]["recorded"] is False
    assert result["attempts"][1]["ok"] is True
    assert result["attempts"][1]["recorded"] is True
    assert result["failover_from"] == ["nvidia:nvidia/ising-calibration-1.5-31b"]
    sources = {item["provider"]: item for item in snap["sources"]}
    assert sources[NVIDIA]["usage"]["live"]["total_tokens"] == 39
    assert sources[NVIDIA]["runs"] == 1
    active_health = {m["model"]: m["health"] for m in snap["nvidia"]["active_models"]}
    assert active_health[result["model"]]["status"] == "healthy"
    diag_health = {m["model"]: m["health"] for m in snap["nvidia"]["diagnostic_models"]}
    assert diag_health["nvidia/ising-calibration-1.5-31b"]["error_class"] == "degraded_400"
    assert diag_health["nvidia/ising-calibration-1.5-31b"]["status"] == "unavailable"


def test_reservoir_retries_reasoning_only_reply_with_a_bigger_budget() -> None:
    budgets: List[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        budgets.append(body["max_tokens"])
        if len(budgets) == 1:
            return httpx.Response(
                200,
                json=_nvidia_reply(content="", finish_reason="length", prompt=23, completion=16, reasoning=16),
            )
        return httpx.Response(
            200,
            json=_nvidia_reply(content="ok", finish_reason="stop", prompt=23, completion=20, reasoning=10),
        )

    async def scenario() -> Any:
        settings = _settings(nvidia_api_key="local-test-value")
        cache = _FakeCache()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reservoir = FreeTokenReservoir(settings, client, cache)
            result = await reservoir.run(
                prompt="hi", provider=NVIDIA, model="nvidia/nemotron-3-ultra-550b-a55b",
                task="chat", max_tokens=16, failover=False,
            )
            snap = await reservoir.snapshot()
        return result, snap

    result, snap = asyncio.run(scenario())
    assert budgets == [16, 32]
    assert result["ok"] is True
    assert result["trace"]["model_calls"] == 2
    assert len(result["attempts"]) == 1
    assert result["usage"]["prompt_tokens"] == 46
    assert result["usage"]["completion_tokens"] == 36
    assert result["usage"]["reasoning_tokens"] == 26
    assert result["usage"]["total_tokens"] == 82
    assert result["recorded"] is True
    sources = {item["provider"]: item for item in snap["sources"]}
    assert sources[NVIDIA]["usage"]["live"]["total_tokens"] == 82
    assert sources[NVIDIA]["runs"] == 1


def test_reservoir_handles_empty_visible_answer_with_reasoning() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_nvidia_reply(content="", finish_reason="stop", prompt=23, completion=16, reasoning=16),
        )

    async def scenario() -> Any:
        settings = _settings(nvidia_api_key="local-test-value")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reservoir = FreeTokenReservoir(settings, client, _FakeCache())
            return await reservoir.run(
                prompt="hi", provider=NVIDIA, model="nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
                task="chat", failover=False,
            )

    result = asyncio.run(scenario())
    assert result["ok"] is True
    assert result["reasoning_only"] is True
    assert result["text"] == ""
    assert result["visible_chars"] == 0
    assert result["answer"] == {}
    assert result["usage"]["reasoning_tokens"] == 16
    assert result["usage"]["total_tokens"] == 39


def test_reservoir_timeout_opens_circuit_and_is_not_retried() -> None:
    calls: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content.decode("utf-8"))["model"]
        calls.append(model)
        if model == "nvidia/nemotron-3-ultra-550b-a55b":
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(200, json=_nvidia_reply(content="ok"))

    async def scenario() -> Any:
        settings = _settings(
            nvidia_api_key="local-test-value",
            nvidia_cooldown_seconds=600.0,
        )
        cache = _FakeCache()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reservoir = FreeTokenReservoir(settings, client, cache)
            first = await reservoir.run(prompt="hi", provider=NVIDIA, task="chat", failover=False)
            second = await reservoir.run(prompt="hi", provider=NVIDIA, task="chat", failover=False)
            snap = await reservoir.snapshot()
        return first, second, snap

    first, second, snap = asyncio.run(scenario())
    assert first["ok"] is False
    assert first["error"] == "timeout"
    assert calls.count("nvidia/nemotron-3-ultra-550b-a55b") == 1
    assert second["ok"] is True
    assert second["model"] != "nvidia/nemotron-3-ultra-550b-a55b"
    assert calls.count("nvidia/nemotron-3-ultra-550b-a55b") == 1  # never retried
    skipped = [item for item in second["skipped"] if item.get("model") == "nvidia/nemotron-3-ultra-550b-a55b"]
    assert skipped and skipped[0]["reason"] == "circuit_open"
    active_health = {m["model"]: m["health"] for m in snap["nvidia"]["active_models"]}
    assert active_health["nvidia/nemotron-3-ultra-550b-a55b"]["status"] == "degraded"
    assert active_health["nvidia/nemotron-3-ultra-550b-a55b"]["error_class"] == "timeout"


def test_reservoir_reports_not_configured_without_keys(monkeypatch: Any) -> None:
    _clear_key_env(monkeypatch)

    async def scenario() -> Any:
        settings = _settings()
        async with httpx.AsyncClient() as client:
            reservoir = FreeTokenReservoir(settings, client, _FakeCache())
            result = await reservoir.run(prompt="hi")
            snap = await reservoir.snapshot()
        return result, snap

    result, snap = asyncio.run(scenario())
    assert result["ok"] is False
    assert result["error"] == "not_configured"
    assert result["attempts"] == []
    assert result["usage"]["total_tokens"] == 0
    assert snap["totals"]["live"]["total_tokens"] == 0
    assert snap["totals"]["baseline"]["total_tokens"] == 291
    assert all(item["configured"] is False for item in snap["sources"])


def test_ledger_migrates_the_v1_deepseek_ledger() -> None:
    async def scenario() -> Any:
        settings = _settings()
        cache = _FakeCache()
        cache.data[settings.redis_prefix + "free_tokens:ledger"] = {
            "prompt_tokens": 23,
            "completion_tokens": 16,
            "total_tokens": 39,
            "cache_hit_tokens": 5,
            "cache_miss_tokens": 18,
            "reasoning_tokens": 14,
            "searches": 2,
            "fetches": 1,
            "image_searches": 0,
            "runs": 1,
            "runs_history": [{"at": "2026-12-22T00:00:00Z", "ok": True}],
            "updated_at": "2026-12-22T00:00:00Z",
        }
        async with httpx.AsyncClient() as client:
            reservoir = FreeTokenReservoir(settings, client, cache)
            return await reservoir.usage_summary()

    summary = asyncio.run(scenario())
    deepseek = summary["providers"][DEEPSEEK]
    assert deepseek["usage"]["live"]["total_tokens"] == 39
    assert deepseek["usage"]["live"]["cached_tokens"] == 5
    assert deepseek["runs"] == 1
    assert len(deepseek["runs_history"]) == 1
    nvidia = summary["providers"][NVIDIA]
    assert nvidia["usage"]["live"]["total_tokens"] == 0
    assert nvidia["usage"]["baseline"]["total_tokens"] == 291
    assert summary["totals"]["live"]["total_tokens"] == 39
    assert summary["totals"]["baseline"]["total_tokens"] == 291
    assert summary["totals"]["total"]["total_tokens"] == 330


# -- DeepSeek source #1 still works through the same architecture ----------
def test_deepseek_run_sends_thinking_and_tools_and_records_usage() -> None:
    captured: List[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("authorization"),
                "body": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(200, json=_deepseek_reply())

    async def scenario() -> Any:
        settings = _settings(deepseek_api_key="local-test-value")
        cache = _FakeCache()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reservoir = FreeTokenReservoir(settings, client, cache)
            result = await reservoir.run(prompt="hi", provider=DEEPSEEK, failover=False)
            snap = await reservoir.snapshot()
        return result, snap

    result, snap = asyncio.run(scenario())
    assert captured[0]["url"] == "https://api.deepseek.com/chat/completions"
    assert captured[0]["auth"] == "Bearer local-test-value"
    assert captured[0]["body"]["model"] == "deepseek-flash"
    assert captured[0]["body"]["thinking"] == {"type": "enabled"}
    assert captured[0]["body"]["tools"] == [
        {"type": "deepseek_web_search"},
        {"type": "deepseek_read_url"},
    ]
    assert result["ok"] is True
    assert result["usage"] == {
        "prompt_tokens": 1905,
        "completion_tokens": 72,
        "reasoning_tokens": 31,
        "cached_tokens": 1024,
        "total_tokens": 1977,
    }
    assert result["extra"]["searches"] == 2
    assert result["extra"]["fetches"] == 1
    assert result["answer"]["summary"] == "خلاصه"
    assert result["trace"]["steps"] == 1
    assert result["trace"]["queries"] == ["free tokens"]
    assert result["trace"]["sources"] == [{"title": "X", "url": "https://example.com/x"}]
    sources = {item["provider"]: item for item in snap["sources"]}
    assert sources[DEEPSEEK]["usage"]["live"]["total_tokens"] == 1977
    assert sources[DEEPSEEK]["usage"]["baseline"]["total_tokens"] == 0
    assert snap["totals"]["live"]["total_tokens"] == 1977
    assert snap["totals"]["baseline"]["total_tokens"] == 291
    assert snap["totals"]["total"]["total_tokens"] == 2268


def test_deepseek_failed_generation_still_records_its_exact_usage() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "error": {"message": "The model failed to generate a complete response."},
                "usage": {
                    "prompt_tokens": 1905,
                    "completion_tokens": 0,
                    "total_tokens": 1905,
                },
            },
        )

    async def scenario() -> Any:
        settings = _settings(deepseek_api_key="local-test-value")
        cache = _FakeCache()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reservoir = FreeTokenReservoir(settings, client, cache)
            result = await reservoir.run(prompt="hi", provider=DEEPSEEK, failover=False)
            snap = await reservoir.snapshot()
        return result, snap

    result, snap = asyncio.run(scenario())
    assert result["ok"] is False
    assert result["error"] == "generation_failed"
    assert result["recorded"] is True
    assert result["usage"]["total_tokens"] == 1905
    sources = {item["provider"]: item for item in snap["sources"]}
    assert sources[DEEPSEEK]["usage"]["live"]["total_tokens"] == 1905
    assert sources[DEEPSEEK]["runs"] == 1


def test_deepseek_401_records_nothing_and_blocks_the_provider() -> None:
    calls: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(
            401,
            json={"error": {"message": "Authentication Fails, Your key is invalid"}},
        )

    async def scenario() -> Any:
        settings = _settings(deepseek_api_key="local-test-value")
        cache = _FakeCache()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reservoir = FreeTokenReservoir(settings, client, cache)
            first = await reservoir.run(prompt="hi", provider=DEEPSEEK, failover=False)
            second = await reservoir.run(prompt="hi", provider=DEEPSEEK, failover=False)
            snap = await reservoir.snapshot()
        return first, second, snap

    first, second, snap = asyncio.run(scenario())
    assert first["ok"] is False
    assert first["error"] == "auth"
    assert first["recorded"] is False
    assert first["usage"]["total_tokens"] == 0
    assert second["ok"] is False
    assert second["attempts"] == []  # provider circuit is open: no second HTTP call
    assert len(calls) == 1
    sources = {item["provider"]: item for item in snap["sources"]}
    assert sources[DEEPSEEK]["usage"]["live"]["total_tokens"] == 0
    assert sources[DEEPSEEK]["runs"] == 0
    assert sources[DEEPSEEK]["health"]["last_error_class"] == "auth"


# -- discovery, balance, verification and revalidation ----------------------
def test_check_live_reports_real_discovery_and_real_balance_only() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/user/balance"):
            return httpx.Response(
                200,
                json={
                    "is_available": True,
                    "balance_infos": [
                        {
                            "currency": "CNY",
                            "total_balance": "12.50",
                            "granted_balance": "2.50",
                            "topped_up_balance": "10.00",
                        }
                    ],
                },
            )
        if "deepseek" in url:
            return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]})
        return httpx.Response(
            200,
            json={"data": [{"id": model} for model in nvidia_active_ids()] + [{"id": "vendor/new-model"}]},
        )

    async def scenario() -> Any:
        settings = _settings(
            deepseek_api_key="local-test-value",
            nvidia_api_key="local-test-value",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reservoir = FreeTokenReservoir(settings, client, _FakeCache())
            result = await reservoir.check_live()
            snap = await reservoir.snapshot()
        return result, snap

    result, snap = asyncio.run(scenario())
    assert result["ok"] is True
    by_provider = {item["provider"]: item for item in result["results"]}
    assert by_provider[DEEPSEEK]["ok"] is True
    assert by_provider[DEEPSEEK]["listed"] == 1
    assert by_provider[DEEPSEEK]["balance"]["is_available"] is True
    assert by_provider[NVIDIA]["ok"] is True
    assert by_provider[NVIDIA]["listed"] == 8
    assert by_provider[NVIDIA]["balance"] is None
    sources = {item["provider"]: item for item in snap["sources"]}
    assert sources[DEEPSEEK]["balance"]["balance_infos"][0]["total_balance"] == "12.50"
    assert sources[DEEPSEEK]["balance_checked_at"] != ""
    assert sources[NVIDIA]["balance"] is None
    assert "no balance endpoint" in sources[NVIDIA]["balance_note"]
    assert snap["nvidia"]["discovery"]["listed_count"] == 8
    assert "vendor/new-model" in snap["nvidia"]["discovery"]["listed_models"]
    # the snapshot never leaks key values or the word api_key
    blob = json.dumps(snap).lower()
    assert "api_key" not in blob
    assert "local-test-value" not in blob


def test_verify_nvidia_runs_one_real_call_per_active_model() -> None:
    posted: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200, json={"data": [{"id": model} for model in nvidia_active_ids()]}
            )
        body = json.loads(request.content.decode("utf-8"))
        posted.append(body["model"])
        return httpx.Response(200, json=_nvidia_reply(content="ok", prompt=23, completion=16, reasoning=14))

    async def scenario() -> Any:
        settings = _settings(nvidia_api_key="local-test-value")
        cache = _FakeCache()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reservoir = FreeTokenReservoir(settings, client, cache)
            result = await reservoir.verify_nvidia()
            snap = await reservoir.snapshot()
        return result, snap

    result, snap = asyncio.run(scenario())
    assert result["ok"] is True
    assert posted == nvidia_active_ids()
    assert len(result["models"]) == 7
    for item in result["models"]:
        assert item["ok"] is True
        assert item["recorded"] is True
        assert all(item["invariants"].values())
        assert item["usage"]["total_tokens"] == 39
    assert result["totals"]["live"]["total_tokens"] == 273
    assert result["totals"]["baseline"]["total_tokens"] == 291
    assert result["totals"]["total"]["total_tokens"] == 564
    sources = {item["provider"]: item for item in snap["sources"]}
    assert sources[NVIDIA]["runs"] == 7
    for item in snap["nvidia"]["active_models"]:
        assert item["health"]["status"] == "healthy"


def test_revalidation_is_bounded_and_does_not_retry_freshly_probed_models() -> None:
    posted: List[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200, json={"data": [{"id": model} for model in nvidia_active_ids()]}
            )
        body = json.loads(request.content.decode("utf-8"))
        posted.append(body["model"])
        return httpx.Response(
            400,
            json={
                "status": 400,
                "title": "Bad Request",
                "detail": "Function id 'x': DEGRADED function cannot be invoked",
            },
        )

    async def scenario() -> Any:
        settings = _settings(nvidia_api_key="local-test-value")
        cache = _FakeCache()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reservoir = FreeTokenReservoir(settings, client, cache)
            first = await reservoir.revalidate(limit=2)
            second = await reservoir.revalidate(limit=2)
            snap = await reservoir.snapshot()
        return first, second, snap

    first, second, snap = asyncio.run(scenario())
    assert first["ok"] is True
    assert first["discovery"]["ok"] is True
    assert len(first["probes"]) == 2
    assert len(second["probes"]) == 2
    first_models = {item["model"] for item in first["probes"]}
    second_models = {item["model"] for item in second["probes"]}
    assert first_models.isdisjoint(second_models)
    for item in first["probes"]:
        assert item["ok"] is False
        assert item["error_class"] == "degraded_400"
    # the probed models are now in cooldown, not due again until cooldown ends
    diag_health = {m["model"]: m["health"] for m in snap["nvidia"]["diagnostic_models"]}
    for model in first_models:
        entry = diag_health[model]
        assert entry["status"] == "unavailable"
        assert entry["next_revalidation_at"] > time.time()
    assert snap["revalidation"]["last_tick_at"] != ""
    assert snap["revalidation"]["last_tick_probes"] == 2


def test_nvidia_provider_capabilities_are_not_assumed_for_embeddings() -> None:
    async def scenario() -> Any:
        settings = _settings(nvidia_api_key="local-test-value")
        provider = NvidiaProvider(settings, httpx.AsyncClient())
        try:
            return provider.routes("visible"), provider.routes("reasoning"), provider.default_model()
        finally:
            await provider.client.aclose()

    visible, reasoned, default = asyncio.run(scenario())
    assert visible == ["nvidia/nemotron-3-ultra-550b-a55b", "poolside/laguna-xs-2.1"]
    assert "poolside/laguna-xs-2.1" not in reasoned
    assert default == "nvidia/nemotron-3-ultra-550b-a55b"
    # no active model claims embeddings: the verified test used chat only
    for spec in NVIDIA_ACTIVE_MODELS:
        assert spec["capabilities"]["embeddings"] is False


def test_exact_usage_fields_are_always_present_in_snapshot() -> None:
    async def scenario() -> Any:
        settings = _settings()
        async with httpx.AsyncClient() as client:
            reservoir = FreeTokenReservoir(settings, client, _FakeCache())
            return await reservoir.snapshot()

    snap = asyncio.run(scenario())
    for source in snap["sources"]:
        for scope in ("live", "baseline", "total"):
            assert set(source["usage"][scope]) == set(USAGE_FIELDS)
    for scope in ("live", "baseline", "total"):
        assert set(snap["totals"][scope]) == set(USAGE_FIELDS)
    assert snap["totals"]["total"] == {
        field: snap["totals"]["live"][field] + snap["totals"]["baseline"][field]
        for field in USAGE_FIELDS
    }


# -- production hardening: secrets, persistence, readiness -------------------
class _RedisProbe:
    """A tiny stand-in for the redis client to inspect TTL handling."""

    def __init__(self) -> None:
        self.values: dict[str, Any] = {}
        self.expiry: dict[str, Any] = {}

    async def set(self, key: str, value: Any, ex: Any = None) -> None:
        self.values[key] = value
        self.expiry[key] = ex

    async def get(self, key: str) -> Any:
        return self.values.get(key)

    async def delete(self, key: str) -> None:
        self.values.pop(key, None)
        self.expiry.pop(key, None)

    async def ttl(self, key: str) -> int:
        if key not in self.values:
            return -2
        return -1 if self.expiry.get(key) is None else int(self.expiry[key])

    async def ping(self) -> bool:
        return True

    async def aclose(self) -> None:
        pass


def test_redact_secrets_strips_full_and_masked_key_fragments() -> None:
    text = (
        "Authentication Fails, Your api key: ****26ee is invalid "
        "(nvapi-ABCDEF1234567890 and sk-abcdef1234567890)"
    )
    out = redact_secrets(text)
    assert "26ee" not in out
    assert "nvapi-ABCDEF1234567890" not in out
    assert "sk-abcdef1234567890" not in out
    assert "[redacted-key]" in out
    assert "api key: [redacted]" in out
    assert redact_secrets("nothing to hide here") == "nothing to hide here"
    # ordinary words that merely contain "sk-" are left alone
    assert redact_secrets("task-management guide") == "task-management guide"


def test_error_text_never_carries_a_key_value() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={
                "error": {
                    "message": "Authentication Fails, Your api key: ****26ee is invalid",
                    "type": "authentication_error",
                }
            },
        )

    async def scenario() -> Any:
        settings = _settings(nvidia_api_key="nvapi-SECRETVALUE1234567890")
        cache = _FakeCache()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reservoir = FreeTokenReservoir(settings, client, cache)
            result = await reservoir.run(
                prompt="hi", provider=NVIDIA, model="nvidia/nemotron-3-ultra-550b-a55b",
                task="chat", failover=False,
            )
            snap = await reservoir.snapshot()
        return result, snap, cache

    result, snap, cache = asyncio.run(scenario())
    assert result["ok"] is False
    assert result["error"] == "auth"
    assert result["attempts"] and result["attempts"][0]["error_class"] == "auth"
    assert "Authentication Fails" in result["message"]
    assert "[redacted]" in result["message"]
    blob = json.dumps({"result": result, "snap": snap, "cache": cache.data})
    assert "SECRETVALUE1234567890" not in blob
    assert "nvapi-" not in blob
    assert "26ee" not in blob


def test_redact_url_hides_redis_credentials() -> None:
    assert redact_url("redis://:s3cret@redis:6379/3") == "redis://:***@redis:6379/3"
    assert (
        redact_url("redis://user:s3cret@redis:6379/3")
        == "redis://user:***@redis:6379/3"
    )
    assert redact_url("redis://redis:6379/3") == "redis://redis:6379/3"
    assert redact_url("not a url") == "not a url"


def test_ledger_and_health_keys_are_kept_without_expiry() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_nvidia_reply(content="ok"))

    async def scenario() -> Any:
        settings = _settings(
            nvidia_api_key="local-test-value",
            redis_prefix="ttl_adk:",
        )
        cache = ResponseCache(settings)
        probe = _RedisProbe()
        cache._redis = probe
        cache._redis_ok = True
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reservoir = FreeTokenReservoir(settings, client, cache)
            result = await reservoir.run(
                prompt="hi", provider=NVIDIA, model="nvidia/nemotron-3-ultra-550b-a55b",
                task="chat", failover=False,
            )
            ledger_ttl = await cache.ttl(settings.redis_prefix + "free_tokens:ledger")
            health_ttl = await cache.ttl(settings.redis_prefix + "free_tokens:health")
        await cache.set_json("answer:demo", {"ok": True})
        answer_ttl = await cache.ttl("answer:demo")
        return result, ledger_ttl, health_ttl, answer_ttl

    result, ledger_ttl, health_ttl, answer_ttl = asyncio.run(scenario())
    assert result["ok"] is True
    # ttl=0 = stored without expiry (kept out of volatile-lru eviction)
    assert ledger_ttl == -1
    assert health_ttl == -1
    # ordinary cache entries keep the shared ttl
    assert answer_ttl > 0


def test_nvidia_health_not_configured_without_a_key(monkeypatch: Any) -> None:
    _clear_key_env(monkeypatch)

    async def scenario() -> Any:
        async with httpx.AsyncClient() as client:
            reservoir = FreeTokenReservoir(_settings(), client, _FakeCache())
            return await reservoir.nvidia_health()

    health = asyncio.run(scenario())
    assert health["ok"] is True
    assert health["status"] == "not_configured"
    assert health["configured"] is False
    assert health["active_models"] == 7
    assert health["diagnostic_models"] == 26
    assert health["baseline"]["total_tokens"] == 291
    assert health["eligible_models"] == 7
    blob = json.dumps(health).lower()
    assert "api_key" not in blob
    assert "nvapi-" not in blob


def test_nvidia_health_is_ok_when_the_active_models_are_eligible() -> None:
    async def scenario() -> Any:
        async with httpx.AsyncClient() as client:
            reservoir = FreeTokenReservoir(
                _settings(nvidia_api_key="local-test-value"), client, _FakeCache()
            )
            return await reservoir.nvidia_health()

    health = asyncio.run(scenario())
    assert health["ok"] is True
    assert health["status"] == "ok"
    assert health["configured"] is True
    assert health["eligible_models"] == 7
    assert health["circuits_open"] == 0
    assert health["models"] == {
        "healthy": 0,
        "unverified": 7,
        "degraded": 0,
        "unavailable": 0,
    }
    blob = json.dumps(health).lower()
    assert "api_key" not in blob
    assert "local-test-value" not in blob


def test_nvidia_health_is_degraded_after_one_model_opens_its_circuit() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "status": 400,
                "title": "Bad Request",
                "detail": "Function id 'x': DEGRADED function cannot be invoked",
            },
        )

    async def scenario() -> Any:
        settings = _settings(nvidia_api_key="local-test-value")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reservoir = FreeTokenReservoir(settings, client, _FakeCache())
            await reservoir.run(
                prompt="hi", provider=NVIDIA, model="nvidia/nemotron-3-ultra-550b-a55b",
                task="chat", max_tokens=32, failover=False,
            )
            return await reservoir.nvidia_health()

    health = asyncio.run(scenario())
    assert health["ok"] is True
    assert health["status"] == "degraded"
    assert health["circuits_open"] == 1
    assert health["eligible_models"] == 6
    assert health["models"]["unavailable"] == 1


def test_admin_gate_fails_closed_in_production() -> None:
    from app.main import _admin_problem

    def settings(**overrides: Any) -> Settings:
        values: dict[str, Any] = {
            "environment": "production",
            "admin_token": "",
            "admin_allow_open": False,
        }
        values.update(overrides)
        return Settings(_env_file=None, **values)

    closed = settings()
    assert _admin_problem(None, closed) == (401, "admin token is not configured")
    assert _admin_problem("anything", closed) == (401, "admin token is not configured")
    # the opt-in flag alone does not open production
    assert _admin_problem(None, settings(admin_allow_open=True)) == (
        401,
        "admin token is not configured",
    )
    # explicit development opt-in opens it without a token
    dev_open = settings(environment="development", admin_allow_open=True)
    assert _admin_problem(None, dev_open) is None
    assert _admin_problem("anything", dev_open) is None
    # development without the opt-in still fails closed
    assert _admin_problem(None, settings(environment="development")) == (
        401,
        "admin token is not configured",
    )


def test_admin_gate_checks_the_configured_token() -> None:
    from app.main import _admin_problem

    configured = Settings(
        _env_file=None,
        environment="production",
        admin_token="s3cret-value",
        admin_allow_open=False,
    )
    assert _admin_problem(None, configured) == (401, "admin token required")
    assert _admin_problem("wrong", configured) == (403, "admin token rejected")
    assert _admin_problem("s3cret-value", configured) is None
    assert _admin_problem(" s3cret-value ", configured) is None


def test_the_github_secret_name_is_read_as_the_provider_key(monkeypatch: Any) -> None:
    _clear_key_env(monkeypatch)
    monkeypatch.setenv("NVIDIA_API_KEY", "ci-secret-value")

    async def scenario(settings: Settings) -> Any:
        async with httpx.AsyncClient() as client:
            return NvidiaProvider(settings, client).key

    assert asyncio.run(scenario(_settings())) == "ci-secret-value"
    # the server's own AIGAMERIA_NVIDIA_API_KEY takes precedence
    monkeypatch.setenv("AIGAMERIA_NVIDIA_API_KEY", "server-key-value")
    from_env = Settings(_env_file=None, redis_prefix="test_adk:")
    assert asyncio.run(scenario(from_env)) == "server-key-value"


def test_discovery_error_is_redacted_too() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={
                "error": {
                    "message": "Authentication Fails, Your api key: ****26ee is invalid"
                }
            },
        )

    async def scenario() -> Any:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await NvidiaProvider(
                _settings(nvidia_api_key="local-test-value"), client
            ).discover()

    found = asyncio.run(scenario())
    assert found["ok"] is False
    assert found["status"] == 401
    assert found["error_class"] == "auth"
    assert "26ee" not in found["error"]
    assert "[redacted]" in found["error"]
