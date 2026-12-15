from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional

from .speech import GENRES

# The coach's voice in each language: the keyless Edge voice that reads it,
# one man's voice per language, the same list of languages the coach answers in.
VOICES: Dict[str, str] = {
    "fa": "fa-IR-FaridNeural",
    "en": "en-US-GuyNeural",
    "ar": "ar-SA-HamedNeural",
    "es": "es-ES-AlvaroNeural",
    "fr": "fr-FR-HenriNeural",
    "de": "de-DE-ConradNeural",
    "ru": "ru-RU-DmitryNeural",
    "tr": "tr-TR-AhmetNeural",
    "pt": "pt-BR-AntonioNeural",
    "it": "it-IT-DiegoNeural",
    "zh": "zh-CN-YunxiNeural",
    "ja": "ja-JP-KeitaNeural",
    "ko": "ko-KR-InJoonNeural",
    "hi": "hi-IN-MadhurNeural",
    "id": "id-ID-ArdiNeural",
    "th": "th-TH-NiwatNeural",
    "vi": "vi-VN-NamMinhNeural",
    "nl": "nl-NL-MaartenNeural",
    "pl": "pl-PL-MarekNeural",
    "uk": "uk-UA-OstapNeural",
    "he": "he-IL-AvriNeural",
}


def say_options(genre_id: str, language: str, voice: Optional[str] = None) -> Dict[str, str]:
    """The voice, the pace and the pitch of one genre, in one language."""
    code = str(language or "en").strip().lower()[:2] or "en"
    genre = next((item for item in GENRES if item["id"] == genre_id), GENRES[-1])
    rate = round((float(genre["rate"]) - 1) * 100)
    pitch = round((float(genre["pitch"]) - 1) * 28)
    return {
        "language": code,
        "voice": voice or VOICES.get(code, "en-US-GuyNeural"),
        "genre": genre["id"],
        "rate": f"{rate:+d}%",
        "pitch": f"{pitch:+d}Hz",
    }


async def say(
    text: str,
    *,
    language: str = "fa",
    genre: Optional[str] = None,
    voice: Optional[str] = None,
    timeout: float = 12.0,
) -> Dict[str, Any]:
    """One answer as speech: mp3 read by the keyless Edge voice of its genre."""
    said = str(text or "").strip()
    if not said:
        return {"ok": False, "audio": b"", "reason": "nothing to say"}
    options = say_options(genre or "default", language, voice)
    try:
        import edge_tts
    except Exception as error:  # noqa: BLE001
        return {"ok": False, "audio": b"", "reason": f"edge-tts is not installed: {error}", **options}

    async def run() -> bytes:
        communicate = edge_tts.Communicate(
            said, options["voice"], rate=options["rate"], pitch=options["pitch"]
        )
        audio = bytearray()
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                audio.extend(chunk["data"])
        return bytes(audio)

    try:
        audio = await asyncio.wait_for(run(), timeout=timeout)
    except Exception as error:  # noqa: BLE001
        return {"ok": False, "audio": b"", "reason": f"the voice did not answer: {error}", **options}
    if not audio:
        return {"ok": False, "audio": b"", "reason": "the voice gave no audio", **options}
    return {"ok": True, "audio": audio, "mime": "audio/mpeg", **options}
