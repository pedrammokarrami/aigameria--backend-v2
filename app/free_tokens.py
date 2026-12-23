"""Free Tokens Repository («مخزن توکن‌های رایگان»): the DeepSeek deep-search agent.

The section lives at /free-tokens. Its agent is the newest DeepSeek model
(``deepseek-flash``, served by DeepSeek-V4.1-Flash-1214) with thinking enabled
and DeepSeek's own server-side web tools (``deepseek_web_search`` for deep
thinking search and ``deepseek_read_url``), so the complete search runs on
DeepSeek's side and the user's key is the only account involved.

Every call records the EXACT usage the DeepSeek response reported — prompt,
completion and total tokens, cache-hit/miss input, thinking tokens, and the
server-tool request counts — and adds those integers to a ledger kept in Redis
under this service's own prefix. The page shows those exact numbers.

The visitor's own key is read from AIGAMERIA_DEEPSEEK_API_KEY (or
DEEPSEEK_API_KEY). With no key the section stays keyless and says so instead
of inventing a number.
"""

from __future__ import annotations

import asyncio
import datetime as _datetime
import logging
import os
import time
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx

from . import diagnostics
from .cache import ResponseCache
from .config import Settings
from .utils import collapse, extract_json

log = logging.getLogger(__name__)

SECTION_NAME = "مخزن توکن‌های رایگان"
SECTION_NAME_EN = "Free Tokens Repository"
LEDGER_KEY = "free_tokens:ledger"
RUNS_KEPT = 12

# The exact counters, in the order the page and the ledger read them.
TOKEN_FIELDS = (
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "cache_hit_tokens",
    "cache_miss_tokens",
    "reasoning_tokens",
    "searches",
    "fetches",
    "image_searches",
)

SYSTEM_INSTRUCTION = (
    "You are the Aigameria Free Tokens agent. You research the live web for free AI "
    "API tokens, free credits and free tiers a developer can still claim today. You "
    "use the web search and URL reader tools, you open and read every page you cite, "
    "and you never invent an amount, a limit, an expiry or a link. You answer with "
    "one valid JSON object only."
)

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


def _now() -> str:
    return _datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z"


def _int(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


def empty_ledger() -> Dict[str, Any]:
    ledger: Dict[str, Any] = {name: 0 for name in TOKEN_FIELDS}
    ledger["runs"] = 0
    ledger["runs_history"] = []
    ledger["updated_at"] = ""
    return ledger


def exact_usage(raw: Dict[str, Any]) -> Dict[str, int]:
    """The exact token counts a DeepSeek response reported, as integers.

    Reads both the OpenAI-style names (prompt_tokens / completion_tokens) and
    the Messages-style ones (input_tokens / output_tokens), so either protocol
    lands on the same counters.
    """
    raw = raw if isinstance(raw, dict) else {}
    prompt = _int(raw.get("prompt_tokens", raw.get("input_tokens")))
    completion = _int(raw.get("completion_tokens", raw.get("output_tokens")))
    total = _int(raw.get("total_tokens"))
    if not total:
        total = prompt + completion
    details = raw.get("completion_tokens_details") or raw.get("output_tokens_details") or {}
    if not isinstance(details, dict):
        details = {}
    tools = raw.get("server_tool_use") or {}
    if not isinstance(tools, dict):
        tools = {}
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        "cache_hit_tokens": _int(
            raw.get("prompt_cache_hit_tokens", raw.get("cache_read_input_tokens"))
        ),
        "cache_miss_tokens": _int(raw.get("prompt_cache_miss_tokens")),
        "reasoning_tokens": _int(
            details.get("reasoning_tokens", details.get("thinking_tokens"))
        ),
        "searches": _int(tools.get("web_search_requests", tools.get("tool_search"))),
        "fetches": _int(tools.get("web_fetch_requests", tools.get("tool_fetch"))),
        "image_searches": _int(tools.get("tool_image_search")),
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
        out.append({"title": collapse(str(item.get("title") or url))[:200], "url": url[:500]})
        if len(out) >= 20:
            break
    return out


def tool_trace(data: Dict[str, Any]) -> Dict[str, Any]:
    """What the agent did: its server-tool steps, queries and read sources."""
    data = data if isinstance(data, dict) else {}
    choices = data.get("choices") if isinstance(data.get("choices"), list) else []
    message: Dict[str, Any] = {}
    if choices and isinstance(choices[0], dict) and isinstance(choices[0].get("message"), dict):
        message = choices[0]["message"]
    steps = 0
    queries: List[str] = []
    raw_sources: List[dict] = []
    calls = message.get("server_tool_calls") if isinstance(message.get("server_tool_calls"), list) else []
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
    annotations = message.get("annotations") if isinstance(message.get("annotations"), list) else []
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


class FreeTokenAgent:
    """The DeepSeek deep-search agent that fills the Free Tokens Repository.

    The ledger of exact token counts is kept in Redis (same prefix as every
    other key of this service) and in memory, so the counters survive a
    restart when Redis is up and still read correctly when it is down.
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
        self._memory = empty_ledger()
        self._lock = asyncio.Lock()

    # -- configuration -------------------------------------------------
    @property
    def model(self) -> str:
        return (self.settings.deepseek_model or "deepseek-flash").strip()

    @property
    def key(self) -> str:
        return (
            (self.settings.deepseek_api_key or "").strip()
            or (os.environ.get("DEEPSEEK_API_KEY") or "").strip()
        )

    @property
    def configured(self) -> bool:
        return bool(self.key)

    @property
    def prompt(self) -> str:
        return (self.settings.free_tokens_prompt or "").strip() or DEFAULT_PROMPT

    @property
    def email(self) -> str:
        return (self.settings.free_tokens_email or "").strip() or "tokens@aigameria.com"

    # -- ledger ----------------------------------------------------------
    def _totals(self, ledger: Dict[str, Any]) -> Dict[str, int]:
        totals = {name: _int(ledger.get(name)) for name in TOKEN_FIELDS}
        totals["runs"] = _int(ledger.get("runs"))
        return totals

    def _merge(self, stored: Any) -> Dict[str, Any]:
        ledger = empty_ledger()
        if not isinstance(stored, dict):
            return ledger
        for name in TOKEN_FIELDS:
            ledger[name] = _int(stored.get(name))
        ledger["runs"] = _int(stored.get("runs"))
        history = stored.get("runs_history")
        if isinstance(history, list):
            ledger["runs_history"] = [
                item for item in history if isinstance(item, dict)
            ][-RUNS_KEPT:]
        ledger["updated_at"] = str(stored.get("updated_at") or "")
        return ledger

    async def _load(self) -> Dict[str, Any]:
        stored = await self.cache.get_json(self.settings.redis_prefix + LEDGER_KEY)
        if not isinstance(stored, dict):
            return self._memory
        ledger = self._merge(stored)
        self._memory = ledger
        return ledger

    async def _save(self, ledger: Dict[str, Any]) -> None:
        ledger["updated_at"] = _now()
        self._memory = ledger
        await self.cache.set_json(
            self.settings.redis_prefix + LEDGER_KEY,
            ledger,
            ttl=self.settings.exact_cache_ttl * 30,
        )

    async def snapshot(self) -> Dict[str, Any]:
        """The section as the page reads it: exact totals and recent runs."""
        ledger = await self._load()
        return {
            "ok": True,
            "section": SECTION_NAME,
            "section_en": SECTION_NAME_EN,
            "configured": self.configured,
            "model": self.model,
            "prompt": self.prompt,
            "language": "fa",
            "email": self.email,
            "totals": self._totals(ledger),
            "runs_total": _int(ledger.get("runs")),
            "runs": list(ledger.get("runs_history") or []),
            "updated_at": str(ledger.get("updated_at") or ""),
            "note": (
                "هر عدد از فیلد usage پاسخ خود DeepSeek می‌آید و فقط با عدد صحیح جمع "
                "می‌شود؛ عدد تخمینی در این بخش ثبت نمی‌شود."
            ),
        }

    # -- the agent -------------------------------------------------------
    async def run(
        self,
        prompt: Optional[str] = None,
        language: Optional[str] = None,
    ) -> Dict[str, Any]:
        """One deep-search run of the newest DeepSeek model, with exact usage."""
        started = time.perf_counter()
        text = collapse(prompt or "") or self.prompt
        lang = collapse(language or "")[:12] or "fa"
        base: Dict[str, Any] = {
            "section": SECTION_NAME,
            "section_en": SECTION_NAME_EN,
            "model": self.model,
            "prompt": text[:6000],
            "language": lang,
        }
        if not self.key:
            diagnostics.record("free_tokens.no_key", "AIGAMERIA_DEEPSEEK_API_KEY is empty")
            return {
                "ok": False,
                "error": "no_key",
                "message": (
                    "کلید DeepSeek ثبت نشده است. AIGAMERIA_DEEPSEEK_API_KEY را روی سرور "
                    "(فایل .env یا متغیر محیطی) تنظیم کنید تا شمارش دقیق توکن‌ها شروع شود."
                ),
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
                **base,
            }

        payload = {
            "model": self.model,
            "thinking": {"type": "enabled"},
            "tools": [{"type": "deepseek_web_search"}, {"type": "deepseek_read_url"}],
            "messages": [
                {"role": "system", "content": SYSTEM_INSTRUCTION},
                {"role": "user", "content": text},
            ],
            "max_tokens": max(256, int(self.settings.deepseek_max_tokens)),
            "stream": False,
        }
        headers = {
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        url = self.settings.deepseek_base.rstrip("/") + "/chat/completions"
        try:
            response = await self.client.post(
                url,
                json=payload,
                headers=headers,
                timeout=httpx.Timeout(float(self.settings.deepseek_timeout), connect=10.0),
            )
        except Exception as exc:  # noqa: BLE001
            diagnostics.record("free_tokens.failed", exc)
            return {
                "ok": False,
                "error": "network",
                "message": str(exc)[:400],
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
                **base,
            }
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        try:
            data = response.json()
        except Exception:  # noqa: BLE001
            data = {}
        if not isinstance(data, dict):
            data = {}
        usage = exact_usage(data.get("usage") or {})
        error_obj = data.get("error") if isinstance(data.get("error"), dict) else {}
        choices = data.get("choices") if isinstance(data.get("choices"), list) else []
        message: Dict[str, Any] = {}
        if choices and isinstance(choices[0], dict) and isinstance(choices[0].get("message"), dict):
            message = choices[0]["message"]
        answer_text = str(message.get("content") or "").strip()
        trace = tool_trace(data)
        parsed = extract_json(answer_text) if answer_text else None
        answer = (
            parsed
            if isinstance(parsed, dict)
            else ({"summary": answer_text[:6000]} if answer_text else {})
        )
        ok = 200 <= response.status_code < 300 and bool(answer_text) and not error_obj
        error_text = ""
        if response.status_code >= 400:
            error_text = str(
                error_obj.get("message") or response.text[:300] or f"HTTP {response.status_code}"
            )
            diagnostics.record("free_tokens.http", f"{response.status_code}: {error_text}")
        elif error_obj:
            error_text = str(error_obj.get("message") or "generation failed")
            diagnostics.record("free_tokens.error", error_text)

        billed = (
            usage["total_tokens"] > 0
            or usage["prompt_tokens"] > 0
            or usage["completion_tokens"] > 0
        )
        totals: Dict[str, int] = {}
        recorded = False
        async with self._lock:
            ledger = await self._load()
            if billed or ok:
                for name in TOKEN_FIELDS:
                    ledger[name] = _int(ledger.get(name)) + usage[name]
                ledger["runs"] = _int(ledger.get("runs")) + 1
                history = list(ledger.get("runs_history") or [])
                history.append(
                    {
                        "at": _now(),
                        "model": self.model,
                        "language": lang,
                        "ok": ok,
                        "error": "" if ok else error_text[:300],
                        "elapsed_ms": elapsed_ms,
                        "usage": usage,
                        "trace": trace,
                        "prompt": text[:1500],
                        "answer": answer,
                    }
                )
                ledger["runs_history"] = history[-RUNS_KEPT:]
                await self._save(ledger)
                recorded = True
            totals = self._totals(ledger)

        return {
            "ok": ok,
            "error": "" if ok else (error_text or "failed"),
            "message": error_text,
            "status": response.status_code,
            "elapsed_ms": elapsed_ms,
            "usage": usage,
            "totals": totals,
            "recorded": recorded,
            "trace": trace,
            "answer": answer,
            "text": answer_text[:8000],
            **base,
        }

    # -- the report email ------------------------------------------------
    async def email_report(self, to: Optional[str] = None) -> Dict[str, Any]:
        """A ready email draft with the exact token totals. Nothing is sent."""
        ledger = await self._load()
        totals = self._totals(ledger)
        target = collapse(to or "") or self.email
        subject = f"{SECTION_NAME} — {totals['total_tokens']:,} توکن"
        lines = [
            f"{SECTION_NAME} ({SECTION_NAME_EN})",
            f"زمان گزارش (UTC): {_now()}",
            f"مدل: {self.model}",
            f"تعداد اجراها: {totals['runs']:,}",
            "",
            "توکن‌های دقیق بدست‌آمده از DeepSeek:",
            f"  کل: {totals['total_tokens']:,}",
            f"  ورودی (prompt): {totals['prompt_tokens']:,}",
            f"  خروجی (completion): {totals['completion_tokens']:,}",
            f"  ورودی از کش: {totals['cache_hit_tokens']:,}",
            f"  ورودی بدون کش: {totals['cache_miss_tokens']:,}",
            f"  توکن‌های فکر (thinking): {totals['reasoning_tokens']:,}",
            f"  جستجوهای وب: {totals['searches']:,}",
            f"  صفحه‌های خوانده‌شده: {totals['fetches']:,}",
            "",
        ]
        history = list(ledger.get("runs_history") or [])[-5:]
        if history:
            lines.append("آخرین اجراها:")
            for item in reversed(history):
                item_usage = item.get("usage") if isinstance(item.get("usage"), dict) else {}
                verdict = "OK" if item.get("ok") else "FAILED"
                lines.append(
                    f"- {item.get('at', '')} | {_int(item_usage.get('total_tokens')):,} توکن"
                    f" | {_int(item.get('elapsed_ms'))} ms | {verdict}"
                )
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
