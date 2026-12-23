from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

from app.cache import digest
from app.config import Settings
from app.deep_search import DeepSearch
from app.free_tokens import FreeTokenAgent, exact_usage, tool_trace
from app.pipeline import guess_game, guess_topic, render_markdown
from app.translator import _chunk_text, detect_language, mask_terms, unmask_terms
from app.utils import as_string_list, collapse, extract_json


def test_detect_english() -> None:
    assert detect_language("How do I beat Malenia in Elden Ring?") == "en"


def test_detect_persian_script() -> None:
    assert detect_language("چطور بهترین تنظیمات حساسیت را تنظیم کنم؟") == "fa"


def test_detect_persian_words_without_diacritics() -> None:
    assert detect_language("بهترین تنظیمات بازی") == "fa"


def test_detect_arabic() -> None:
    assert detect_language("كيف أضبط الإعدادات في اللعبة؟") == "ar"


def test_detect_other_scripts() -> None:
    assert detect_language("как настроить игру") == "ru"
    assert detect_language("游戏设置怎么调") == "zh"
    assert detect_language("ゲームの設定方法") == "ja"


def test_mask_roundtrip() -> None:
    text = "Use L1 and R2, then fix your FOV and DPI"
    masked, mapping = mask_terms(text)
    assert "L1" not in masked
    assert len(mapping) == 4
    assert unmask_terms(masked, mapping) == text


def test_extract_json_from_fence() -> None:
    parsed = extract_json('```json\n{"steps": ["a"]}\n```')
    assert parsed == {"steps": ["a"]}


def test_extract_json_with_surrounding_prose() -> None:
    parsed = extract_json('Here you go: {"summary": "ok", "steps": ["one"]} thanks')
    assert parsed["steps"] == ["one"]


def test_collapse_and_as_string_list() -> None:
    assert collapse("a   b \n c") == "a b c"
    assert as_string_list(["one", " one ", "two"]) == ["one", "two"]


def test_cache_digest_ignores_case_and_spacing() -> None:
    assert digest("Elden Ring", "Malenia", "How  do I win?") == digest(
        "elden ring", "malenia", "how do i win?"
    )


def test_guess_topic() -> None:
    assert guess_topic("best sensitivity settings for warzone") == "sensitivity and aim settings"
    assert guess_topic("best graphics settings for warzone") == "best settings"
    assert guess_topic("malenia boss guide") == "boss guide"


def test_guess_game_names_the_game_the_web_knows() -> None:
    assert guess_game("What is the best sensitivity in valorant?") == "Valorant"
    assert guess_game("best smoke lineups in CS2 on Mirage") == "CS2"
    assert guess_game("how do I get more wins in EA FC 27?") == "FC 27"
    assert guess_game("what changed in the warzone meta?") == "Warzone"


def test_guess_game_says_nothing_when_it_does_not_know() -> None:
    # A wrong game sends the research to the wrong guides, so an unknown
    # question names no game at all.
    assert guess_game("What are the best sensitivity settings?") == ""


def test_render_markdown_persian_headings() -> None:
    markdown = render_markdown(
        {
            "game": "Warzone",
            "topic": "best settings",
            "summary": "خلاصه",
            "steps": ["قدم اول"],
            "loadout_or_settings": [],
            "pro_tips": [],
            "sources": [{"title": "منبع", "url": "https://example.com"}],
            "language": "fa",
        }
    )
    assert "راهنمای گام‌به‌گام" in markdown
    assert "1. قدم اول" in markdown
    assert "https://example.com" in markdown



def test_translation_chunks_roundtrip() -> None:
    text = ("Sentence one is here. " * 400).strip()
    chunks = _chunk_text(text, limit=500)
    assert len(chunks) > 1
    assert all(len(chunk) <= 600 for chunk in chunks)
    assert "".join(chunks) == text


def test_reddit_urls_rewritten_for_fetching() -> None:
    assert (
        DeepSearch._reddit_readable_url("https://www.reddit.com/r/Eldenring/comments/x")
        == "https://old.reddit.com/r/Eldenring/comments/x"
    )
    assert (
        DeepSearch._reddit_readable_url("https://reddit.com/r/x")
        == "https://old.reddit.com/r/x"
    )
    assert (
        DeepSearch._reddit_readable_url("https://example.com/guide")
        == "https://example.com/guide"
    )


# -- Free Tokens Repository ------------------------------------------------
class _FakeCache:
    """In-memory stand-in for the Redis JSON tier of ResponseCache."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    async def get_json(self, key: str) -> Any:
        return self.data.get(key)

    async def set_json(self, key: str, value: Any, ttl: int | None = None) -> None:
        self.data[key] = value


def _free_token_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "deepseek_api_key": "",
        "deepseek_model": "deepseek-flash",
        "redis_prefix": "test_adk:",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _deepseek_reply() -> dict[str, Any]:
    answer = {
        "summary": "بهترین راه‌های دریافت توکن رایگان",
        "offers": [
            {
                "provider": "Example AI",
                "what": "free credits",
                "amount": "5 USD of tokens",
                "how": "sign up and claim the free credit",
                "link": "https://example.com/credits",
                "requires_card": False,
                "expires": "30 days after signup",
                "confidence": "high",
                "checked_from": "https://example.com/credits",
            }
        ],
        "steps": ["open the credits page", "claim the free credit"],
        "best": "Example AI gives the most free tokens today.",
        "notes": "",
        "sources": [{"title": "Credits", "url": "https://example.com/credits"}],
    }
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
                                    "action": {
                                        "type": "search",
                                        "queries": [
                                            "free DeepSeek API tokens",
                                            "free AI API credits",
                                        ],
                                    },
                                    "status": "completed",
                                    "sources": [
                                        {
                                            "url": "https://example.com/credits",
                                            "title": "Credits",
                                        }
                                    ],
                                }
                            ],
                        },
                        {
                            "index": 1,
                            "calls": [
                                {
                                    "type": "deepseek_web_search",
                                    "kind": "deep_search",
                                    "action": {
                                        "type": "open_page",
                                        "url": "https://example.com/credits",
                                    },
                                    "status": "completed",
                                }
                            ],
                        },
                    ],
                    "annotations": [
                        {
                            "type": "url_citation",
                            "url_citation": {
                                "url": "https://example.com/credits",
                                "title": "Credits",
                            },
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
            "server_tool_use": {
                "tool_search": 2,
                "tool_fetch": 1,
                "tool_image_search": 0,
            },
        },
    }


def test_exact_usage_reads_chat_completions_counts() -> None:
    usage = exact_usage(_deepseek_reply()["usage"])
    assert usage == {
        "prompt_tokens": 1905,
        "completion_tokens": 72,
        "total_tokens": 1977,
        "cache_hit_tokens": 1024,
        "cache_miss_tokens": 881,
        "reasoning_tokens": 31,
        "searches": 2,
        "fetches": 1,
        "image_searches": 0,
    }


def test_exact_usage_reads_messages_style_counts() -> None:
    usage = exact_usage(
        {
            "input_tokens": 1905,
            "output_tokens": 72,
            "cache_read_input_tokens": 1024,
            "output_tokens_details": {"thinking_tokens": 12},
            "server_tool_use": {"web_search_requests": 1, "web_fetch_requests": 0},
        }
    )
    assert usage["prompt_tokens"] == 1905
    assert usage["completion_tokens"] == 72
    assert usage["total_tokens"] == 1977
    assert usage["cache_hit_tokens"] == 1024
    assert usage["reasoning_tokens"] == 12
    assert usage["searches"] == 1


def test_tool_trace_names_the_deep_search_steps() -> None:
    trace = tool_trace(_deepseek_reply())
    assert trace["steps"] == 2
    assert trace["queries"] == ["free DeepSeek API tokens", "free AI API credits"]
    assert trace["sources"] == [{"title": "Credits", "url": "https://example.com/credits"}]


def test_free_tokens_run_records_exact_usage_and_sends_the_new_model() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json=_deepseek_reply())

    async def scenario() -> tuple[Any, Any, Any, Any]:
        settings = _free_token_settings(deepseek_api_key="local-test-value")
        cache = _FakeCache()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            agent = FreeTokenAgent(settings, client, cache)
            first = await agent.run()
            second = await agent.run()
            state = await agent.snapshot()
            draft = await agent.email_report()
        return first, second, state, draft

    first, second, state, draft = asyncio.run(scenario())

    assert captured["url"] == "https://api.deepseek.com/chat/completions"
    assert captured["auth"] == "Bearer local-test-value"
    assert captured["body"]["model"] == "deepseek-flash"
    assert captured["body"]["thinking"] == {"type": "enabled"}
    assert captured["body"]["tools"] == [
        {"type": "deepseek_web_search"},
        {"type": "deepseek_read_url"},
    ]

    assert first["ok"] is True
    assert first["usage"]["total_tokens"] == 1977
    assert first["totals"]["total_tokens"] == 1977
    assert first["answer"]["summary"] == "بهترین راه‌های دریافت توکن رایگان"
    assert first["trace"]["steps"] == 2

    assert second["totals"]["total_tokens"] == 3954
    assert state["section"] == "مخزن توکن‌های رایگان"
    assert state["configured"] is True
    assert state["totals"]["prompt_tokens"] == 3810
    assert state["totals"]["completion_tokens"] == 144
    assert state["totals"]["reasoning_tokens"] == 62
    assert state["totals"]["searches"] == 4
    assert state["totals"]["fetches"] == 2
    assert state["totals"]["runs"] == 2
    assert len(state["runs"]) == 2

    assert draft["to"] == "tokens@aigameria.com"
    assert "3,954" in draft["text"]
    assert draft["mailto"].startswith("mailto:tokens@aigameria.com?")


def test_free_tokens_run_without_a_key_reports_no_key(monkeypatch: Any) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    async def scenario() -> tuple[Any, Any]:
        settings = _free_token_settings()
        cache = _FakeCache()
        async with httpx.AsyncClient() as client:
            agent = FreeTokenAgent(settings, client, cache)
            result = await agent.run()
            state = await agent.snapshot()
        return result, state

    result, state = asyncio.run(scenario())
    assert result["ok"] is False
    assert result["error"] == "no_key"
    assert state["configured"] is False
    assert state["totals"]["total_tokens"] == 0
    assert state["totals"]["runs"] == 0


def test_free_tokens_401_keeps_the_ledger_untouched() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={
                "error": {
                    "message": "Authentication Fails, Your key is invalid",
                    "type": "authentication_error",
                    "code": "authentication_error",
                }
            },
        )

    async def scenario() -> tuple[Any, Any]:
        settings = _free_token_settings(deepseek_api_key="local-test-value")
        cache = _FakeCache()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            agent = FreeTokenAgent(settings, client, cache)
            result = await agent.run()
            state = await agent.snapshot()
        return result, state

    result, state = asyncio.run(scenario())
    assert result["ok"] is False
    assert result["error"].startswith("Authentication Fails")
    assert result["recorded"] is False
    assert state["totals"]["total_tokens"] == 0
    assert state["totals"]["runs"] == 0


def test_free_tokens_failed_generation_still_records_its_exact_usage() -> None:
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

    async def scenario() -> tuple[Any, Any]:
        settings = _free_token_settings(deepseek_api_key="local-test-value")
        cache = _FakeCache()
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            agent = FreeTokenAgent(settings, client, cache)
            result = await agent.run()
            state = await agent.snapshot()
        return result, state

    result, state = asyncio.run(scenario())
    assert result["ok"] is False
    assert result["recorded"] is True
    assert result["usage"]["total_tokens"] == 1905
    assert state["totals"]["total_tokens"] == 1905
    assert state["totals"]["runs"] == 1
