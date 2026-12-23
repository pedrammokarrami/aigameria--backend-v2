from __future__ import annotations

import asyncio
import itertools
import json
import logging
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx

from .config import Settings

log = logging.getLogger(__name__)

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1",
]


class AllBridgesFailed(RuntimeError):
    """Raised when every keyless bridge in the pool failed."""


@dataclass
class Bridge:
    name: str
    kind: str  # openai_chat | ddg_chat | text_get
    base: str
    model: str = ""
    api_key: str = ""
    path: str = "/openai"
    classic: bool = True  # Pollinations classic extras (private/referrer)
    failures: int = 0
    open_until: float = 0.0

    def healthy(self, now: float) -> bool:
        return self.open_until <= now

    def state(self, now: float) -> str:
        if self.open_until > now:
            return f"cooldown({int(self.open_until - now)}s)"
        return "up" if self.failures == 0 else f"degraded({self.failures})"


class BridgeRouter:
    """Keyless model bridge pool with rotation, circuit breakers, failover.

    Bridges are tried in order. A bridge that fails ``failure_threshold`` times
    in a row is put on a cooldown and skipped until it expires, so a single
    rate-limited (HTTP 429) endpoint never slows the pool down.
    """

    def __init__(self, settings: Settings, client: httpx.AsyncClient) -> None:
        self.settings = settings
        self.client = client
        self.bridges: List[Bridge] = self._build_bridges()

    # -- pool ----------------------------------------------------------
    def _build_bridges(self) -> List[Bridge]:
        bridges: List[Bridge] = []

        if self.settings.petros_base_url and self.settings.petros_api_key:
            # Petros Token Pools first: one OpenAI-compatible door to the whole
            # Aigameria AI pool (providers, quotas, failover, usage ledger).
            base = self.settings.petros_base_url.rstrip("/")
            if not base.endswith("/v1"):
                base += "/v1"
            bridges.append(
                Bridge(
                    name="petros-pool",
                    kind="openai_chat",
                    base=base,
                    path="/chat/completions",
                    model=self.settings.petros_model or "petros-auto",
                    api_key=self.settings.petros_api_key,
                    classic=False,
                )
            )

        if self.settings.local_openai_bases:
            model = self.settings.local_openai_model or "local-model"
            for index, base in enumerate(self.settings.local_openai_bases):
                bridges.append(
                    Bridge(
                        name=f"local-openai-{index + 1}",
                        kind="openai_chat",
                        base=base if base.endswith("/v1") else base + "/v1",
                        model=model,
                        api_key=self.settings.local_openai_key or "dummy",
                    )
                )

        bridges.append(
            Bridge(
                name="pollinations-openai",
                kind="openai_chat",
                base=self.settings.pollinations_base.rstrip("/"),
                model=self.settings.pollinations_model or "openai-fast",
                api_key=self.settings.pollinations_token or "",
            )
        )
        bridges.append(
            Bridge(
                name="pollinations-text-post",
                kind="text_post",
                base=self.settings.pollinations_base.rstrip("/"),
                model=self.settings.pollinations_model or "openai-fast",
            )
        )
        bridges.append(
            Bridge(
                name="duckduckgo-ai-chat",
                kind="ddg_chat",
                base=self.settings.ddg_base.rstrip("/"),
                model=self.settings.ddg_model or "gpt-4o-mini",
            )
        )
        bridges.append(
            Bridge(
                name="pollinations-text",
                kind="text_get",
                base=self.settings.pollinations_base.rstrip("/"),
                model=self.settings.pollinations_model or "openai-fast",
            )
        )
        return bridges

    def _order(self) -> List[Bridge]:
        now = time.time()
        healthy = [bridge for bridge in self.bridges if bridge.healthy(now)]
        if not healthy:
            # Everything is in cooldown: try the least-cooling bridge anyway
            # rather than failing outright.
            return sorted(self.bridges, key=lambda bridge: bridge.open_until)[:1]
        return healthy

    def _record_failure(self, bridge: Bridge, exc: Exception) -> None:
        bridge.failures += 1
        if bridge.failures >= max(1, self.settings.bridge_failure_threshold):
            bridge.open_until = time.time() + max(5.0, self.settings.bridge_cooldown_seconds)
            bridge.failures = 0
            log.warning("bridge %s cooling down after errors: %s", bridge.name, exc)
        else:
            log.info("bridge %s failed (%d/%d): %s", bridge.name, bridge.failures, self.settings.bridge_failure_threshold, exc)

    def _session_headers(self) -> Dict[str, str]:
        return {
            "User-Agent": random.choice(USER_AGENTS),
            "Accept": "application/json",
            "Origin": "https://aigameria.ai",
            "Referer": "https://aigameria.ai/",
            "X-Aigameria-Session": f"aigameria-{random.randint(10**8, 10**9)}",
        }

    # -- public API ----------------------------------------------------
    async def chat(
        self,
        messages: List[Dict[str, str]],
        *,
        temperature: float = 0.4,
        max_tokens: int = 1800,
        timeout: Optional[float] = None,
    ) -> str:
        errors: List[str] = []
        for bridge in self._order():
            try:
                text = await asyncio.wait_for(
                    self._call(bridge, messages, temperature, max_tokens),
                    timeout=timeout or self.settings.upstream_timeout,
                )
            except Exception as exc:  # noqa: BLE001 - any bridge failure moves on
                self._record_failure(bridge, exc)
                errors.append(f"{bridge.name}: {type(exc).__name__}: {exc}")
                continue
            text = (text or "").strip()
            if not text:
                self._record_failure(bridge, RuntimeError("empty completion"))
                errors.append(f"{bridge.name}: empty completion")
                continue
            bridge.failures = 0
            return text
        raise AllBridgesFailed("; ".join(errors) or "no bridges configured")

    def health(self) -> List[Dict[str, Any]]:
        now = time.time()
        return [
            {
                "name": bridge.name,
                "kind": bridge.kind,
                "state": bridge.state(now),
            }
            for bridge in self.bridges
        ]

    # -- dispatch ------------------------------------------------------
    async def _call(
        self,
        bridge: Bridge,
        messages: List[Dict[str, str]],
        temperature: float,
        max_tokens: int,
    ) -> str:
        if bridge.kind == "openai_chat":
            return await self._openai_chat(bridge, messages, temperature, max_tokens)
        if bridge.kind == "text_post":
            return await self._text_post(bridge, messages, temperature, max_tokens)
        if bridge.kind == "ddg_chat":
            return await self._ddg_chat(bridge, messages, temperature, max_tokens)
        return await self._text_get(bridge, messages)

    async def _openai_chat(
        self,
        bridge: Bridge,
        messages: List[Dict[str, str]],
        temperature: float,
        max_tokens: int,
    ) -> str:
        headers = {
            **self._session_headers(),
            "Content-Type": "application/json",
        }
        if bridge.api_key:
            headers["Authorization"] = f"Bearer {bridge.api_key}"
        payload = {
            "model": bridge.model,
            "messages": messages,
            "temperature": max(0.0, min(1.2, temperature)),
            "max_tokens": max(64, min(4096, max_tokens)),
        }
        if bridge.classic:
            payload["private"] = True
            payload["referrer"] = "aigameria.ai"
        response = await self.client.post(f"{bridge.base}{bridge.path}", json=payload, headers=headers)
        response.raise_for_status()
        data = response.json()
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError(f"no choices in response: {str(data)[:200]}")
        message = choices[0].get("message") or {}
        return _content_to_text(message.get("content"))

    async def _text_get(self, bridge: Bridge, messages: List[Dict[str, str]]) -> str:
        prompt = _flatten(messages)
        if not prompt:
            raise RuntimeError("empty prompt")
        prompt = prompt[:6000]
        params = {"model": bridge.model, "private": "true", "referrer": "aigameria.ai"}
        url = f"{bridge.base}/{quote(prompt, safe='')}"
        response = await self.client.get(url, params=params, headers=self._session_headers())
        response.raise_for_status()
        return _content_to_text(response.text)

    async def _text_post(
        self,
        bridge: Bridge,
        messages: List[Dict[str, str]],
        temperature: float,
        max_tokens: int,
    ) -> str:
        """Pollinations' JSON API: same keyless service, no long-URL limit."""
        payload = {
            "model": bridge.model,
            "messages": messages,
            "temperature": max(0.0, min(1.2, temperature)),
            "private": True,
            "referrer": "aigameria.ai",
        }
        response = await self.client.post(
            f"{bridge.base}/",
            json=payload,
            headers={**self._session_headers(), "Content-Type": "application/json"},
        )
        response.raise_for_status()
        return _content_to_text(response.text)

    async def _ddg_chat(
        self,
        bridge: Bridge,
        messages: List[Dict[str, str]],
        temperature: float,
        max_tokens: int,
    ) -> str:
        base_headers = {
            **self._session_headers(),
            "Accept": "text/event-stream",
            "x-vqd-accept": "1",
        }
        status = await self.client.get(f"{bridge.base}/duckchat/v1/status", headers=base_headers)
        vqd = ""
        if status.status_code == 200:
            vqd = status.headers.get("x-vqd-4") or status.headers.get("X-Vqd-4") or ""
            if not vqd:
                try:
                    vqd = str((status.json() or {}).get("vqd") or "")
                except Exception:
                    vqd = ""
        if not vqd:
            # The status route can refuse without a browser token; take the
            # token DuckDuckGo embeds in its HTML search page instead.
            try:
                page = await self.client.get(
                    f"{bridge.base}/",
                    params={"q": _flatten(messages)[:300]},
                    headers={**base_headers, "Accept": "text/html,application/xhtml+xml"},
                )
                match = re.search(r'vqd="([^"]+)"', page.text)
                if match:
                    vqd = match.group(1)
            except Exception as exc:  # noqa: BLE001
                log.debug("could not fetch the DuckDuckGo page token: %s", exc)
        if not vqd:
            raise RuntimeError("missing x-vqd-4 token")

        headers = {
            **base_headers,
            "x-vqd-4": vqd,
            "Content-Type": "application/json",
        }
        payload = {
            "model": bridge.model,
            "messages": messages,
            "canFetchMetadata": False,
        }
        chunks: List[str] = []
        async with self.client.stream(
            "POST",
            f"{bridge.base}/duckchat/v1/chat",
            json=payload,
            headers=headers,
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                line = (line or "").strip()
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw in {"[DONE]", ""}:
                    if raw == "[DONE]":
                        break
                    continue
                try:
                    event = json.loads(raw)
                except Exception:
                    continue
                if event.get("action") == "error":
                    raise RuntimeError(str(event.get("type") or event)[:200])
                message = event.get("message")
                if message:
                    chunks.append(str(message))
        return "".join(chunks)


def _flatten(messages: List[Dict[str, str]]) -> str:
    parts: List[str] = []
    for message in messages or []:
        role = str(message.get("role") or "user")
        content = _content_to_text(message.get("content"))
        if not content:
            continue
        if role == "system":
            parts.append(f"System: {content}")
        elif role == "assistant":
            parts.append(f"Assistant: {content}")
        else:
            parts.append(content if len(messages) == 1 else f"User: {content}")
    return "\n\n".join(parts)


def _content_to_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        pieces: List[str] = []
        for item in content:
            if isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    pieces.append(text)
            elif isinstance(item, str):
                pieces.append(item)
        return "".join(pieces)
    return str(content)
