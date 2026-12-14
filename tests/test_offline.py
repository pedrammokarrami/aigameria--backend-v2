from __future__ import annotations

from app.cache import digest
from app.deep_search import DeepSearch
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
