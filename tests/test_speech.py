from __future__ import annotations

from app.speech import (
    GENRES,
    VOICE_LOCALES,
    genre_of,
    speech_plan,
    spoken_text,
    voice_profile,
)
from app.translator import LANGUAGE_NAMES


def test_every_language_the_coach_reads_has_a_voice() -> None:
    for language in LANGUAGE_NAMES:
        profile = voice_profile("default", language)
        assert profile["locale"], language
        assert profile["locale"].split("-")[0] == language
    assert "he" in VOICE_LOCALES


def test_no_two_genres_speak_alike() -> None:
    rates = [genre["rate"] for genre in GENRES]
    tones = [genre["tone"] for genre in GENRES]
    assert len(set(rates)) == len(GENRES), "every genre has its own pace"
    assert len(set(tones)) == len(GENRES), "and its own tone"


def test_the_game_names_its_genre() -> None:
    assert genre_of("best sensitivity in valorant")["id"] == "shooter"
    assert genre_of("", "Call of Duty Warzone")["id"] == "battle-royale"
    assert genre_of("boss guide with a build")["id"] == "rpg"
    assert genre_of("formation and tactics in EA FC 27")["id"] == "sports"
    assert genre_of("how do I play better today")["id"] == "default"


def test_a_shooter_coach_is_quicker_than_a_role_playing_coach() -> None:
    shooter = voice_profile("shooter", "en")
    rpg = voice_profile("rpg", "en")
    assert shooter["rate"] > rpg["rate"]
    assert shooter["pitch"] > rpg["pitch"]


def test_the_spoken_answer_is_short_and_in_its_language() -> None:
    plan = speech_plan(
        {"summary": "خلاصه", "steps": ["قدم اول", "قدم دوم", "قدم سوم", "قدم چهارم"], "pro_tips": ["نکته"]},
        question="بهترین تنظیمات حساسیت در Warzone؟",
        game="Call of Duty Warzone",
        language="fa",
    )
    assert plan["ok"] is True
    assert plan["language"] == "fa"
    assert plan["genre"] == "battle-royale"
    assert plan["voice"]["locale"] == "fa-IR"
    assert plan["tone"] == voice_profile("battle-royale", "fa")["tone"]
    assert plan["text"].startswith("خلاصه")
    assert "قدم چهارم" not in plan["text"], "the coach says three steps at most"
    assert len(plan["text"]) <= 600


def test_an_empty_answer_asks_for_no_voice() -> None:
    plan = speech_plan({}, question="", language="en")
    assert plan["ok"] is False
    assert plan["text"] == ""


def test_the_language_is_the_answer_s_own_when_it_is_not_named() -> None:
    plan = speech_plan({"summary": "Use a slower sense and hold the angle."}, question="aim tips", language=None)
    assert plan["language"] == "en"
    assert plan["voice"]["locale"] == "en-US"
    assert plan["genre"] == "shooter"


def test_a_long_answer_is_cut_at_a_sentence() -> None:
    text = "Hold the angle. " * 80
    spoken = spoken_text({"summary": text}, limit=120)
    assert len(spoken) <= 120
    assert spoken.endswith(".")
