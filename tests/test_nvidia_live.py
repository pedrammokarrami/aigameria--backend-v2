"""Live NVIDIA integration tests: real HTTP against integrate.api.nvidia.com.

Run with a real key in the environment:

    NVIDIA_API_KEY=nvapi-... pytest -q tests/test_nvidia_live.py

Without the key every test is skipped (never faked). The key is never printed
or written to a file; it is only read from the environment.
"""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.free_tokens import FreeTokenReservoir
from app.token_providers import (
    DEEPSEEK,
    NVIDIA,
    NvidiaProvider,
    nvidia_active_ids,
)

LIVE_KEY = (
    os.environ.get("NVIDIA_API_KEY") or os.environ.get("AIGAMERIA_NVIDIA_API_KEY") or ""
).strip()

pytestmark = pytest.mark.skipif(
    not LIVE_KEY,
    reason="NVIDIA_API_KEY (or AIGAMERIA_NVIDIA_API_KEY) is not set; live tests skipped",
)


class _FakeCache:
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
        "nvidia_api_key": LIVE_KEY,
        "redis_prefix": "live_adk:",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=15.0))


def test_nvidia_authentication_is_real() -> None:
    """The key authenticates (200) and a wrong key is an auth failure (401)."""

    async def scenario() -> Any:
        async with _client() as client:
            good = await NvidiaProvider(_settings(), client).discover()
            bad = await NvidiaProvider(
                _settings(nvidia_api_key="wrong-test-key"), client
            ).discover()
        return good, bad

    good, bad = asyncio.run(scenario())
    assert good["ok"] is True, good
    assert good["status"] == 200
    assert len(good["models"]) >= 7
    assert all(model in good["models"] for model in nvidia_active_ids())
    assert bad["ok"] is False
    assert bad["status"] == 401
    assert bad["error_class"] == "auth"


def test_every_active_model_answers_with_exact_usage() -> None:
    """At least one successful real request per activated model + real usage."""

    async def scenario() -> Any:
        settings = _settings(nvidia_max_tokens=32)
        cache = _FakeCache()
        async with _client() as client:
            reservoir = FreeTokenReservoir(settings, client, cache)
            results: dict[str, Any] = {}
            for model in nvidia_active_ids():
                results[model] = await reservoir.run(
                    prompt="Reply with the single word: ok",
                    provider=NVIDIA,
                    model=model,
                    task="chat",
                    max_tokens=32,
                    failover=False,
                )
            snap = await reservoir.snapshot()
        return results, snap

    results, snap = asyncio.run(scenario())
    total = 0
    for model, result in results.items():
        assert result["ok"] is True, (model, result.get("error"), result.get("attempts"))
        usage = result["usage"]
        assert usage["prompt_tokens"] > 0, model
        assert usage["completion_tokens"] > 0, model
        assert usage["total_tokens"] == usage["prompt_tokens"] + usage["completion_tokens"]
        assert usage["reasoning_tokens"] <= usage["completion_tokens"]
        assert usage["cached_tokens"] <= usage["prompt_tokens"]
        assert result["recorded"] is True
        total += usage["total_tokens"]
    assert snap["totals"]["live"]["total_tokens"] == total
    assert snap["totals"]["baseline"]["total_tokens"] == 291
    assert snap["totals"]["total"]["total_tokens"] == total + 291
    for item in snap["nvidia"]["active_models"]:
        assert item["health"]["status"] == "healthy", item["model"]


def test_reasoning_tokens_are_reported_beside_visible_output() -> None:
    """Reasoning tokens are counted inside completion, never as visible text."""

    async def scenario() -> Any:
        settings = _settings(nvidia_max_tokens=128)
        async with _client() as client:
            reservoir = FreeTokenReservoir(settings, client, _FakeCache())
            return await reservoir.run(
                prompt="Reply with the single word: ok",
                provider=NVIDIA,
                model="nvidia/nemotron-3-ultra-550b-a55b",
                task="reasoning",
                max_tokens=128,
                failover=False,
            )

    result = asyncio.run(scenario())
    assert result["ok"] is True, result.get("error")
    usage = result["usage"]
    assert usage["reasoning_tokens"] > 0
    assert usage["reasoning_tokens"] <= usage["completion_tokens"]
    assert usage["total_tokens"] == usage["prompt_tokens"] + usage["completion_tokens"]
    assert result["reasoning_only"] is (len(result.get("text") or "") == 0)
    assert result["visible_chars"] == len(result.get("text") or "")


def test_timeout_handling_and_circuit_breaker_live() -> None:
    """A real timeout is classified as timeout, opens the circuit and is not retried immediately."""

    async def scenario() -> Any:
        cache = _FakeCache()
        async with _client() as client:
            slow = FreeTokenReservoir(
                _settings(nvidia_timeout=1.5), client, cache
            )
            timed_out = await slow.run(
                prompt="Reply with the single word: ok",
                provider=NVIDIA,
                model="z-ai/glm-5.3-flash",
                task="chat",
                max_tokens=16,
                failover=False,
            )
            state = await slow.health.load()
            entry = slow.health.peek(state, NVIDIA, "z-ai/glm-5.3-flash")
            fast = FreeTokenReservoir(_settings(nvidia_timeout=60.0), client, cache)
            routed = await fast.run(
                prompt="Reply with the single word: ok",
                provider=NVIDIA,
                task="chat",
                max_tokens=32,
                failover=False,
            )
        return timed_out, entry, routed

    timed_out, entry, routed = asyncio.run(scenario())
    assert timed_out["ok"] is False
    assert timed_out["error"] == "timeout"
    assert timed_out["elapsed_ms"] < 10000
    assert entry["circuit_open_until"] > time.time()
    assert entry["status"] in ("degraded", "unavailable")
    assert routed["ok"] is True, routed.get("error")
    assert routed["model"] in nvidia_active_ids()
    assert all(item.get("model") != "z-ai/glm-5.3-flash" for item in routed["attempts"])


def test_failover_from_a_degraded_diagnostic_model_live() -> None:
    """A real 400 DEGRADED answer fails over to a healthy active model, counted once."""

    async def scenario() -> Any:
        async with _client() as client:
            reservoir = FreeTokenReservoir(_settings(), client, _FakeCache())
            result = await reservoir.run(
                prompt="Reply with the single word: ok",
                provider=NVIDIA,
                model="nvidia/ising-calibration-1.5-31b",
                task="chat",
                max_tokens=32,
                failover=True,
            )
            snap = await reservoir.snapshot()
        return result, snap

    result, snap = asyncio.run(scenario())
    assert result["ok"] is True, result.get("error")
    assert result["model"] in nvidia_active_ids()
    assert len(result["attempts"]) >= 2
    first = result["attempts"][0]
    assert first["model"] == "nvidia/ising-calibration-1.5-31b"
    assert first["ok"] is False
    assert first["error_class"] == "degraded_400"
    assert first["recorded"] is False
    assert result["failover_from"][0] == "nvidia:nvidia/ising-calibration-1.5-31b"
    nvidia_source = [s for s in snap["sources"] if s["provider"] == NVIDIA][0]
    live = nvidia_source["usage"]["live"]
    assert live["total_tokens"] == result["usage"]["total_tokens"]
    assert live["cached_tokens"] <= live["prompt_tokens"]
    assert live["reasoning_tokens"] <= live["completion_tokens"]
    assert nvidia_source["runs"] == 1  # the failed 400 carried no usage: one run recorded


def test_no_fake_balances_or_quota_figures_live(monkeypatch: Any) -> None:
    """The baseline is labelled as historical measurement; balances are only real answers."""
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("AIGAMERIA_DEEPSEEK_API_KEY", raising=False)

    async def scenario() -> Any:
        async with _client() as client:
            reservoir = FreeTokenReservoir(_settings(), client, _FakeCache())
            before = await reservoir.snapshot()
            check = await reservoir.check_live()
            after = await reservoir.snapshot()
        return before, check, after

    before, check, after = asyncio.run(scenario())
    baseline = before["nvidia"]["baseline"]
    assert baseline["total_tokens"] == 291
    assert baseline["measured_at"] == "2026-12-22"
    assert "NOT remaining quota" in baseline["note"]
    assert before["totals"]["live"]["total_tokens"] == 0

    nvidia_check = [item for item in check["results"] if item["provider"] == NVIDIA][0]
    assert nvidia_check["ok"] is True
    assert nvidia_check["listed"] >= 7
    assert nvidia_check["balance"] is None  # the API has no balance endpoint here
    assert "no balance endpoint" in nvidia_check["balance_note"]

    nvidia_source = [s for s in after["sources"] if s["provider"] == NVIDIA][0]
    assert nvidia_source["balance"] is None
    assert "no balance endpoint" in nvidia_source["balance_note"]
    assert after["nvidia"]["discovery"]["listed_count"] >= 7
    assert all(
        model in after["nvidia"]["discovery"]["listed_models"]
        for model in nvidia_active_ids()
    )
    deepseek_source = [s for s in after["sources"] if s["provider"] == DEEPSEEK][0]
    assert deepseek_source["configured"] is False
    assert deepseek_source["balance"] is None


def test_live_verification_runs_one_real_call_per_active_model() -> None:
    """The verify endpoint: auth, discovery and one real call per active model."""

    async def scenario() -> Any:
        async with _client() as client:
            reservoir = FreeTokenReservoir(_settings(), client, _FakeCache())
            return await reservoir.verify_nvidia()

    verify = asyncio.run(scenario())
    assert verify["ok"] is True, json_safe(verify)
    assert len(verify["models"]) == 7
    for item in verify["models"]:
        assert item["ok"] is True, (item["model"], item.get("error"))
        assert item["recorded"] is True
        assert all(item["invariants"].values()), (item["model"], item["invariants"])
        usage = item["usage"]
        assert usage["total_tokens"] == usage["prompt_tokens"] + usage["completion_tokens"]
    live_total = verify["totals"]["live"]["total_tokens"]
    assert live_total == sum(item["usage"]["total_tokens"] for item in verify["models"])
    assert verify["totals"]["baseline"]["total_tokens"] == 291
    assert verify["totals"]["total"]["total_tokens"] == live_total + 291


def json_safe(value: Any) -> Any:
    """A compact view for assertion messages (no key values are present)."""
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [json_safe(item) for item in value]
    return value
