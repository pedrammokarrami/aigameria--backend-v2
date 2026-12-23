"""Redis-backed ledger/health persistence tests against a real Redis.

Run where a Redis answers (the CI job starts a redis:7-alpine service):

    AIGAMERIA_TEST_REDIS_URL=redis://127.0.0.1:6379/3 \
        pytest -q tests/test_redis_live.py

Skipped when no Redis URL is set (never faked). Every key lives under a
unique prefix and is deleted at the end of the test.
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from typing import Any

import httpx
import pytest

from app.cache import ResponseCache
from app.config import Settings
from app.free_tokens import FreeTokenReservoir
from app.token_providers import DEEPSEEK, NVIDIA, HealthTracker

REDIS_URL = (os.environ.get("AIGAMERIA_TEST_REDIS_URL") or "").strip()

pytestmark = pytest.mark.skipif(
    not REDIS_URL,
    reason="AIGAMERIA_TEST_REDIS_URL is not set; real Redis tests skipped",
)


def _settings(prefix: str, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "deepseek_api_key": "",
        "deepseek_model": "deepseek-flash",
        "nvidia_api_key": "local-test-value",
        "redis_url": REDIS_URL,
        "redis_prefix": prefix,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _prefix() -> str:
    return f"ci_ft_{uuid.uuid4().hex[:10]}:"


def _nvidia_reply(
    *,
    content: str = "ok",
    prompt: int = 23,
    completion: int = 16,
    reasoning: int = 14,
) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "model": "test-model",
        "choices": [
            {
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
            "prompt_tokens_details": {"cached_tokens": 0},
            "completion_tokens_details": {"reasoning_tokens": reasoning},
        },
    }


def test_ledger_and_health_survive_a_new_reservoir_on_real_redis() -> None:
    prefix = _prefix()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_nvidia_reply(content="ok"))

    async def scenario() -> Any:
        settings = _settings(prefix)
        cache = ResponseCache(settings)
        assert await cache.connect() is True
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            first = FreeTokenReservoir(settings, client, cache)
            result = await first.run(
                prompt="hi",
                provider=NVIDIA,
                model="nvidia/nemotron-3-ultra-550b-a55b",
                task="chat",
                failover=False,
            )
            ledger_ttl = await cache.ttl(prefix + "free_tokens:ledger")
            health_ttl = await cache.ttl(prefix + "free_tokens:health")
        await cache.close()

        # A brand new cache + reservoir reads the same counters from Redis.
        settings2 = _settings(prefix)
        cache2 = ResponseCache(settings2)
        assert await cache2.connect() is True
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client2:
            second = FreeTokenReservoir(settings2, client2, cache2)
            snap = await second.snapshot()
            ledger = await cache2.get_json(prefix + "free_tokens:ledger")
            health_state = await cache2.get_json(prefix + "free_tokens:health")
        await cache2.delete(prefix + "free_tokens:ledger")
        await cache2.delete(prefix + "free_tokens:health")
        await cache2.close()
        return result, ledger_ttl, health_ttl, snap, ledger, health_state

    result, ledger_ttl, health_ttl, snap, ledger, health_state = asyncio.run(scenario())
    assert result["ok"] is True
    assert result["recorded"] is True
    assert result["usage"]["total_tokens"] == 39
    assert ledger_ttl == -1  # kept in Redis without expiry (volatile-lru safe)
    assert health_ttl == -1
    assert isinstance(ledger, dict)
    assert isinstance(health_state, dict)
    nvidia = [item for item in snap["sources"] if item["provider"] == NVIDIA][0]
    assert nvidia["usage"]["live"]["total_tokens"] == 39
    assert nvidia["runs"] == 1
    assert nvidia["usage"]["baseline"]["total_tokens"] == 291
    assert snap["totals"]["live"]["total_tokens"] == 39
    assert snap["totals"]["total"]["total_tokens"] == 330


def test_v1_ledger_in_real_redis_is_migrated() -> None:
    prefix = _prefix()

    async def scenario() -> Any:
        settings = _settings(prefix)
        cache = ResponseCache(settings)
        assert await cache.connect() is True
        await cache.set_json(
            prefix + "free_tokens:ledger",
            {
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
            },
            ttl=0,
        )
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:
            reservoir = FreeTokenReservoir(settings, client, cache)
            summary = await reservoir.usage_summary()
            state = await HealthTracker(settings, cache).load()
        await cache.delete(prefix + "free_tokens:ledger")
        await cache.delete(prefix + "free_tokens:health")
        await cache.close()
        return summary, state

    summary, state = asyncio.run(scenario())
    deepseek = summary["providers"][DEEPSEEK]
    assert deepseek["usage"]["live"]["total_tokens"] == 39
    assert deepseek["usage"]["live"]["cached_tokens"] == 5
    assert deepseek["runs"] == 1
    assert len(deepseek["runs_history"]) == 1
    nvidia = summary["providers"][NVIDIA]
    assert nvidia["usage"]["live"]["total_tokens"] == 0
    assert nvidia["usage"]["baseline"]["total_tokens"] == 291
    assert summary["totals"]["baseline"]["total_tokens"] == 291
    assert "nvidia/nemotron-3-ultra-550b-a55b" in state["providers"][NVIDIA]["models"]
    assert len(state["providers"][NVIDIA]["models"]) == 33


def test_circuit_state_survives_a_new_health_tracker_on_real_redis() -> None:
    prefix = _prefix()

    async def scenario() -> Any:
        settings = _settings(prefix)
        cache = ResponseCache(settings)
        assert await cache.connect() is True
        health = HealthTracker(settings, cache)
        await health.record_failure(
            NVIDIA,
            "nvidia/ising-calibration-1.5-31b",
            "degraded_400",
            400,
            "DEGRADED function cannot be invoked",
        )
        await cache.close()

        cache2 = ResponseCache(_settings(prefix))
        assert await cache2.connect() is True
        health2 = HealthTracker(_settings(prefix), cache2)
        state = await health2.load()
        entry = health2.peek(state, NVIDIA, "nvidia/ising-calibration-1.5-31b")
        await cache2.delete(prefix + "free_tokens:ledger")
        await cache2.delete(prefix + "free_tokens:health")
        await cache2.close()
        return entry

    entry = asyncio.run(scenario())
    assert entry["status"] == "unavailable"
    assert entry["error_class"] == "degraded_400"
    assert entry["failures"] == 1
    assert entry["circuit_open_until"] > time.time()
