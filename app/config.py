from __future__ import annotations

import os
from functools import lru_cache
from typing import List

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime configuration, read from AIGAMERIA_* env vars / .env."""

    model_config = SettingsConfigDict(
        env_prefix="AIGAMERIA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    service_name: str = "aigameria-adk-backend"
    version: str = "1.0.0"
    host: str = "0.0.0.0"
    # The platform (Cloud Run) injects PORT; the VPS Compose file sets AIGAMERIA_PORT.
    port: int = Field(
        default_factory=lambda: int(os.environ.get("PORT", "8095") or 8095)
    )
    log_level: str = "INFO"

    # ------------------------------------------------------------------
    # Cache: dedicated Redis DB + prefix, so nothing collides with other
    # services that share the same Redis instance.
    # ------------------------------------------------------------------
    redis_url: str = "redis://127.0.0.1:6379/3"
    redis_prefix: str = "aigameria_adk:"
    exact_cache_ttl: int = 60 * 60 * 24  # final answer per language: 24h
    shared_cache_ttl: int = 60 * 60 * 6  # shared English answer: 6h
    memory_cache_size: int = 512
    memory_cache_ttl: int = 120

    # ------------------------------------------------------------------
    # Upstream (keyless bridges + search)
    #
    # request_timeout stays below the 60s gateway limit in front of the
    # container, so the service answers with a clean JSON 504 before the
    # platform kills the request.
    # ------------------------------------------------------------------
    request_timeout: float = 45.0
    upstream_timeout: float = 20.0
    search_timeout: float = 6.0
    fetch_timeout: float = 4.0
    max_search_queries: int = 3
    max_search_results_per_query: int = 5
    reddit_search: bool = True
    max_pages: int = 3
    max_chars_per_page: int = 3500
    max_context_chars: int = 12000
    bridge_failure_threshold: int = 3
    bridge_cooldown_seconds: float = 90.0

    # Keyless bridge pool. No API keys, no signups, no credit cards.
    pollinations_base: str = "https://text.pollinations.ai"
    # Newest model on the anonymous tier: GET /models on 2026-12-14 answered
    # "openai-fast" — GPT-6 Luna, no reasoning (Azure). "openai" is still an
    # alias of it; the canonical name is pinned so a renamed alias cannot move
    # the pool onto an older model without saying so. See docs/MODEL_SOURCES.md.
    pollinations_model: str = "openai-fast"
    pollinations_token: str = ""  # optional free token, not required
    ddg_base: str = "https://duckduckgo.com"
    ddg_model: str = "gpt-4o-mini"
    # Optional local / already-free OpenAI-compatible endpoint, comma separated.
    local_openai_base: str = ""
    local_openai_model: str = ""
    local_openai_key: str = ""
    # Petros Token Pools: the Aigameria AI pool (OpenAI-compatible). When the
    # base URL and API key are set it is the first bridge for every answer and
    # translation; empty keeps the keyless bridge pool exactly as it is.
    petros_base_url: str = ""
    petros_api_key: str = ""
    petros_model: str = "petros-auto"

    # ------------------------------------------------------------------
    # Google ADK gaming agent.
    #
    # OFF by default: the ADK + LiteLlm stack is memory-heavy and its model
    # call goes back through this same container, which can stall when the
    # platform limits concurrent requests per instance. The direct router
    # pipeline serves the platform; enable ADK on a larger VPS, and point
    # adk_model_base at an external keyless endpoint to avoid the self-call.
    # ------------------------------------------------------------------
    adk_enabled: bool = False
    adk_model: str = "openai/aigameria-router"
    adk_model_base: str = ""
    adk_app_name: str = "aigameria"
    adk_user_id: str = "aigameria-user"

    # ------------------------------------------------------------------
    # Free Tokens Repository («مخزن توکن‌های رایگان»): the DeepSeek agent.
    #
    # The visitor's own DeepSeek key (env AIGAMERIA_DEEPSEEK_API_KEY, or
    # DEEPSEEK_API_KEY) turns the agent on. With no key the section stays
    # keyless and reports no exact token numbers instead of estimating.
    # deepseek_model is the newest model: deepseek-flash is served by
    # DeepSeek-V4.1-Flash-1214, with thinking and the server-side web
    # tools (deepseek_web_search + deepseek_read_url) for the deep search.
    # ------------------------------------------------------------------
    deepseek_api_key: str = ""
    deepseek_base: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-flash"
    deepseek_timeout: float = 180.0
    deepseek_max_tokens: int = 16000
    free_tokens_prompt: str = ""
    free_tokens_email: str = "tokens@aigameria.com"

    # ------------------------------------------------------------------
    # Free Tokens Repository source #2: NVIDIA (integrate.api.nvidia.com,
    # the build.nvidia.com OpenAI-compatible API).
    #
    # The visitor's own NVIDIA key (env AIGAMERIA_NVIDIA_API_KEY, or
    # NVIDIA_API_KEY) turns source #2 on; empty = source #2 is not
    # configured. Only the 7 models the 2026-12-22 verification test
    # answered are active; the other 26 listed models stay in a separate
    # diagnostic registry and are never auto-routed.
    #
    # Reliability: a failing model's circuit opens for a cooldown (doubling
    # with consecutive transient failures, capped at the unavailable
    # cooldown) and is skipped by routing until its revalidation is due;
    # the background revalidation only probes models that are due, at most
    # nvidia_revalidate_batch per tick, once per nvidia_revalidate_interval.
    # ------------------------------------------------------------------
    nvidia_api_key: str = ""
    nvidia_base: str = "https://integrate.api.nvidia.com"
    nvidia_timeout: float = 60.0
    nvidia_probe_timeout: float = 25.0
    nvidia_discovery_timeout: float = 20.0
    nvidia_verify_timeout: float = 45.0
    nvidia_max_tokens: int = 1024
    nvidia_max_tokens_cap: int = 4096
    nvidia_max_attempts: int = 3
    nvidia_failure_threshold: int = 2
    nvidia_cooldown_seconds: float = 1800.0
    nvidia_unavailable_cooldown_seconds: float = 21600.0
    nvidia_rate_limit_cooldown_seconds: float = 60.0
    nvidia_revalidate_interval: float = 21600.0
    nvidia_revalidate_batch: int = 3
    nvidia_revalidation_enabled: bool = True
    nvidia_verify_budget: float = 150.0
    free_tokens_failover: bool = True

    # ------------------------------------------------------------------
    # Production security gate.
    #
    # Every Free Tokens admin endpoint (snapshot, models, email, run, check,
    # revalidate, verify and /health/nvidia) requires the X-Admin-Token
    # header to match AIGAMERIA_ADMIN_TOKEN. With no token configured it
    # fails closed (401): only an explicit development opt-in
    # (AIGAMERIA_ENVIRONMENT=development AND AIGAMERIA_ADMIN_ALLOW_OPEN=true)
    # leaves the admin API open without a token. The default environment is
    # production. The token is never written to a file, logged or returned.
    # ------------------------------------------------------------------
    environment: str = "production"
    admin_token: str = ""
    admin_allow_open: bool = False

    # ------------------------------------------------------------------
    # AIGAMERIA Universal Free Token Vault (app/token_vault.py).
    #
    # A provider-independent API at /api/v1/token-vault/... that consuming
    # projects call with their own project credential. Provider names,
    # provider keys, the model registry and every routing decision stay on
    # this server; the public responses are sanitized. Provider keys can
    # come from the env vars above or be stored encrypted at rest with
    # vault_master_key (Fernet; the key itself is never stored).
    # ------------------------------------------------------------------
    vault_master_key: str = ""
    vault_require_tls: bool = True
    vault_default_credential_ttl_s: int = 30 * 24 * 3600
    vault_requests_per_minute: int = 20
    vault_requests_per_day: int = 500
    vault_tokens_per_day: int = 200000
    vault_max_input_chars: int = 8000
    vault_max_request_bytes: int = 65536
    vault_max_output_tokens: int = 4096
    vault_idempotency_ttl_s: int = 24 * 3600
    vault_store_max_projects: int = 200

    cors_origins: str = "*"

    @property
    def cors_origin_list(self) -> List[str]:
        raw = (self.cors_origins or "*").strip()
        if not raw or raw == "*":
            return ["*"]
        return [origin.strip() for origin in raw.split(",") if origin.strip()]

    @property
    def local_openai_bases(self) -> List[str]:
        return [base.strip().rstrip("/") for base in (self.local_openai_base or "").split(",") if base.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
