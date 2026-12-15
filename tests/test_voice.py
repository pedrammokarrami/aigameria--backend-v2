from __future__ import annotations

from app.hear import hear
from app.say import VOICES, say_options
from app.speech import GENRES
from app.translator import LANGUAGE_NAMES


def test_every_language_has_a_coach_voice() -> None:
    for language in LANGUAGE_NAMES:
        options = say_options("default", language)
        assert options["voice"], language
        assert options["voice"].split("-")[0] == language
    assert set(VOICES) >= set(LANGUAGE_NAMES) | {"he"}
    assert say_options("default", "fa")["voice"] == "fa-IR-FaridNeural"


def test_no_two_genres_are_said_the_same_way() -> None:
    seen = set()
    for genre in GENRES:
        options = say_options(genre["id"], "fa")
        key = (options["rate"], options["pitch"])
        assert key not in seen, genre["id"]
        seen.add(key)


def test_a_shooter_is_said_quicker_than_a_role_playing_answer() -> None:
    shooter = say_options("shooter", "fa")
    rpg = say_options("rpg", "fa")
    assert int(shooter["rate"].rstrip("%")) > int(rpg["rate"].rstrip("%"))
    assert int(shooter["pitch"].rstrip("Hz")) > int(rpg["pitch"].rstrip("Hz"))
    assert shooter["rate"].startswith("+")


async def test_nothing_to_hear_asks_for_no_words() -> None:
    answer = await hear(b"", language="fa")
    assert answer["ok"] is False
    assert answer["text"] == ""
    assert answer["reason"]


async def test_nothing_to_say_asks_for_no_voice() -> None:
    from app.say import say

    answer = await say("   ", language="fa")
    assert answer["ok"] is False
    assert answer["audio"] == b""
    assert answer["reason"]
