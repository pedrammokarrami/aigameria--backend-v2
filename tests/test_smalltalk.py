from __future__ import annotations

from app.smalltalk import GREETINGS, REPLIES, greeting_reply
from app.translator import LANGUAGE_NAMES


def test_a_greeting_is_answered_by_the_coach_itself() -> None:
    answer, code = greeting_reply("سلام", "fa")
    assert code == "fa"
    assert "بازی" in answer
    assert greeting_reply("Salam", "en") == (REPLIES["fa"], "fa")
    assert greeting_reply("hey", "en") == (REPLIES["en"], "en")


def test_a_question_is_not_a_greeting() -> None:
    assert greeting_reply("best sensitivity in valorant", "en") is None
    assert greeting_reply("چطور در وارزون لوداوت ببندم؟", "fa") is None
    assert greeting_reply("what changed in the warzone meta?", "en") is None
    assert greeting_reply("", "fa") is None


def test_every_language_has_a_reply_of_its_own() -> None:
    for language in LANGUAGE_NAMES:
        answer, code = greeting_reply(GREETINGS[language][0], language)
        assert code == language
        assert answer
