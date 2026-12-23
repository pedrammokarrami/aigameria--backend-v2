from __future__ import annotations

import asyncio

from app import translator


class FakeRouter:
    """The keyless bridge pool, answering with what a model would say."""

    def __init__(self, answer: str = "بارگذاری کن قبل از رسیدن موج") -> None:
        self.answer = answer
        self.calls = []

    async def chat(self, messages, **kwargs):
        self.calls.append(messages)
        return self.answer


def test_an_empty_line_translates_nothing() -> None:
    router = FakeRouter()
    result = asyncio.run(translator.translate_line("   ", "fa", router))
    assert result["ok"] is False
    assert result["reason"] == "empty"
    assert router.calls == []


def test_a_missing_target_translates_nothing() -> None:
    router = FakeRouter()
    result = asyncio.run(translator.translate_line("Reload!", "", router))
    assert result["ok"] is False
    assert result["reason"] == "target"


def test_the_same_language_is_the_same_line(monkeypatch) -> None:
    called = []
    monkeypatch.setattr(
        translator, "_keyless_translate_sync", lambda *args: called.append(args) or "x"
    )
    router = FakeRouter()
    result = asyncio.run(translator.translate_line("Reload!", "en", router, source="en"))
    assert result == {"ok": True, "text": "Reload!", "engine": "aigameria"}
    assert called == []
    assert router.calls == []


def test_the_keyless_chain_answers_with_the_backend_name(monkeypatch) -> None:
    seen = {}

    def keyless(text, target, source="en"):
        seen.update({"text": text, "target": target, "source": source})
        return "بارگذاری کن"

    monkeypatch.setattr(translator, "_keyless_translate_sync", keyless)
    router = FakeRouter()
    result = asyncio.run(
        translator.translate_line("Reload before the wave hits.", "fa", router, source="en")
    )
    assert result["ok"] is True
    assert result["text"] == "بارگذاری کن"
    assert result["engine"] == "aigameria"
    assert seen == {"text": "Reload before the wave hits.", "target": "fa", "source": "en"}
    assert router.calls == []


def test_the_ocr_source_is_passed_to_the_engine(monkeypatch) -> None:
    seen = {}

    def keyless(text, target, source="en"):
        seen.update({"target": target, "source": source})
        return "ترجمه"

    monkeypatch.setattr(translator, "_keyless_translate_sync", keyless)
    result = asyncio.run(
        translator.translate_line("リロード", "fa", FakeRouter(), source="ja")
    )
    assert result["ok"] is True
    assert seen == {"target": "fa", "source": "ja"}


def test_when_every_engine_fails_the_failure_is_said(monkeypatch) -> None:
    def broken(*args, **kwargs):
        raise RuntimeError("no keyless")

    class BrokenRouter(FakeRouter):
        async def chat(self, messages, **kwargs):
            raise RuntimeError("no bridge")

    monkeypatch.setattr(translator, "_keyless_translate_sync", broken)
    monkeypatch.setattr(translator, "_has_translators", lambda: False)
    result = asyncio.run(
        translator.translate_line("Reload!", "fa", BrokenRouter(), source="en")
    )
    assert result["ok"] is False
    assert result["reason"] == "translate"


def test_the_bridge_answers_when_the_keyless_chain_fails(monkeypatch) -> None:
    def broken(*args, **kwargs):
        raise RuntimeError("no keyless")

    monkeypatch.setattr(translator, "_keyless_translate_sync", broken)
    monkeypatch.setattr(translator, "_has_translators", lambda: False)
    router = FakeRouter("ترجمه از پل")
    result = asyncio.run(
        translator.translate_line("Reload!", "fa", router, source="en")
    )
    assert result == {"ok": True, "text": "ترجمه از پل", "engine": "aigameria"}
    assert len(router.calls) == 1


class FakeStringsRouter:
    """The bridge pool answering each chunk with one JSON array of strings."""

    def __init__(self, answers) -> None:
        self.answers = list(answers)
        self.calls = []

    async def chat(self, messages, **kwargs):
        self.calls.append(messages)
        return self.answers.pop(0)


def test_interface_words_go_through_the_keyless_chain(monkeypatch) -> None:
    monkeypatch.setattr(translator, "mask_terms", lambda text: (text, {}))
    monkeypatch.setattr(translator, "unmask_terms", lambda text, mapping: text)
    monkeypatch.setattr(
        translator,
        "_keyless_translate_sync",
        lambda text, target, source: {"Hello": "سلام", "World": "جهان"}[text],
    )
    router = FakeStringsRouter([])
    result = asyncio.run(translator.translate_strings(["Hello", "World"], "fa", router))
    assert result == ["سلام", "جهان"]
    assert router.calls == []


def test_interface_words_in_english_ask_nothing() -> None:
    router = FakeStringsRouter([])
    result = asyncio.run(translator.translate_strings(["Hello"], "en", router))
    assert result == ["Hello"]
    assert router.calls == []


def test_a_word_the_keyless_chain_cannot_translate_asks_the_bridge(monkeypatch) -> None:
    monkeypatch.setattr(translator, "mask_terms", lambda text: (text, {}))
    monkeypatch.setattr(translator, "unmask_terms", lambda text, mapping: text)

    def keyless(text, target, source):
        if text == "World":
            raise RuntimeError("no keyless")
        return {"Hello": "سلام"}[text]

    monkeypatch.setattr(translator, "_keyless_translate_sync", keyless)
    router = FakeStringsRouter(['["جهان"]'])
    result = asyncio.run(translator.translate_strings(["Hello", "World"], "fa", router))
    assert result == ["سلام", "جهان"]
    assert len(router.calls) == 1
    assert '["World"]' in router.calls[0][1]["content"]


def test_a_shorter_interface_answer_is_refused(monkeypatch) -> None:
    monkeypatch.setattr(translator, "mask_terms", lambda text: (text, {}))
    monkeypatch.setattr(translator, "unmask_terms", lambda text, mapping: text)

    def keyless(text, target, source):
        raise RuntimeError("no keyless")

    monkeypatch.setattr(translator, "_keyless_translate_sync", keyless)
    router = FakeStringsRouter(['["سلام"]'])
    try:
        asyncio.run(translator.translate_strings(["Hello", "World"], "fa", router))
    except ValueError as error:
        assert "length" in str(error)
    else:
        raise AssertionError("a shorter answer was accepted")


def test_the_translate_route_is_registered() -> None:
    from app.main import app

    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/api/v1/translate" in paths
    assert "/api/v1/translate/strings" in paths
    assert "/api/v1/say" in paths
    assert "/api/v1/voice" in paths
