from __future__ import annotations

from typing import Any, Dict, List, Optional

from .translator import detect_language

# Every language the coach answers in has a voice: the two-letter code the
# answer is written in is the one the device speaks it in.
VOICE_LOCALES: Dict[str, str] = {
    "en": "en-US",
    "fa": "fa-IR",
    "ar": "ar-SA",
    "es": "es-ES",
    "fr": "fr-FR",
    "de": "de-DE",
    "ru": "ru-RU",
    "tr": "tr-TR",
    "pt": "pt-BR",
    "it": "it-IT",
    "zh": "zh-CN",
    "ja": "ja-JP",
    "ko": "ko-KR",
    "hi": "hi-IN",
    "id": "id-ID",
    "th": "th-TH",
    "vi": "vi-VN",
    "nl": "nl-NL",
    "pl": "pl-PL",
    "uk": "uk-UA",
    "he": "he-IL",
}

# What the game is, and how a coach of that game speaks. No two genres share a
# pace or a tone: a shooter coach is quick and sharp, a role-playing coach is
# slow and steady, a battle royale coach calls the drop calmly.
GENRES: List[Dict[str, Any]] = [
    {
        "id": "battle-royale",
        "name": "Battle Royale",
        "tone": "calm and tactical, like a drop caller",
        "keywords": (
            "warzone", "battle royale", "apex legends", "fortnite", "pubg",
            "free fire", "blackout", "drop zone",
        ),
        "rate": 1.06,
        "pitch": 0.92,
    },
    {
        "id": "shooter",
        "name": "Shooter",
        "tone": "sharp and quick, like a range coach",
        "keywords": (
            "valorant", "counter-strike", "cs2", "cs:go", "call of duty",
            "overwatch", "rainbow six", "siege", "fps", "crosshair",
            "sensitivity", "aim", "recoil", "tarkov", "halo", "loadout",
        ),
        "rate": 1.15,
        "pitch": 1.05,
    },
    {
        "id": "fighting",
        "name": "Fighting",
        "tone": "punchy and rhythmic, like a frame coach",
        "keywords": (
            "street fighter", "tekken", "mortal kombat", "smash",
            "guilty gear", "combos", "frame data", "neutral",
        ),
        "rate": 1.12,
        "pitch": 1.1,
    },
    {
        "id": "sports",
        "name": "Sports",
        "tone": "driving and bright, like a touchline coach",
        "keywords": (
            "ea fc", "fc 27", "fc 26", "fifa", "efootball", "nba 2k",
            "rocket league", "madden", "formation", "tactics",
        ),
        "rate": 1.08,
        "pitch": 1.0,
    },
    {
        "id": "moba",
        "name": "MOBA",
        "tone": "measured and strategic, like a draft coach",
        "keywords": (
            "league of legends", "dota", "mobile legends", "smite",
            "heroes of the storm", "moba", "lane", "jungle", "counter pick",
        ),
        "rate": 1.02,
        "pitch": 0.96,
    },
    {
        "id": "sandbox",
        "name": "Sandbox",
        "tone": "easy and playful, like a friend showing the edges",
        "keywords": ("minecraft", "roblox", "terraria", "sandbox", "redstone"),
        "rate": 1.0,
        "pitch": 1.02,
    },
    {
        "id": "strategy",
        "name": "Strategy",
        "tone": "even and patient, like a classic coach",
        "keywords": (
            "civilization", "age of empires", "starcraft", "warcraft",
            "total war", "strategy", "build order", "macro", "clash royale",
        ),
        "rate": 0.98,
        "pitch": 0.95,
    },
    {
        "id": "rpg",
        "name": "Role-playing",
        "tone": "slow and steady, like a guide beside the campfire",
        "keywords": (
            "elden ring", "dark souls", "baldur", "witcher", "cyberpunk",
            "final fantasy", "genshin", "rpg", "boss", "quest", "sekiro",
            "bloodborne",
        ),
        "rate": 0.95,
        "pitch": 0.9,
    },
    {
        "id": "default",
        "name": "Coach",
        "tone": "direct and warm, like the coach beside you",
        "keywords": (),
        "rate": 1.04,
        "pitch": 1.0,
    },
]


def genre_of(text: str = "", game: str = "") -> Dict[str, Any]:
    """The genre of a question: its game first, then its words, else the coach."""
    haystack = f"{game or ''} {text or ''}".lower()
    for genre in GENRES[:-1]:
        if any(word in haystack for word in genre["keywords"]):
            return genre
    return GENRES[-1]


def voice_profile(genre_id: str, language: str) -> Dict[str, Any]:
    """The voice one genre speaks in, in the language the answer is written in."""
    genre = next((item for item in GENRES if item["id"] == genre_id), GENRES[-1])
    code = str(language or "en").strip().lower()[:2] or "en"
    return {
        "language": code,
        "locale": VOICE_LOCALES.get(code, "en-US"),
        "style": genre["name"],
        "tone": genre["tone"],
        "rate": genre["rate"],
        "pitch": genre["pitch"],
        "volume": 1.0,
    }


def spoken_text(answer: Optional[Dict[str, Any]] = None, limit: int = 600) -> str:
    """What the coach says aloud: the summary, then the first three steps."""
    answer = answer or {}
    parts: List[str] = []
    summary = str(answer.get("summary") or "").strip()
    if summary:
        parts.append(summary)
    for step in (answer.get("steps") or [])[:3]:
        line = str(step or "").strip()
        if line:
            parts.append(line)
    text = " … ".join(parts).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind("."), cut.rfind("!"), cut.rfind("؟"), cut.rfind("。"), cut.rfind("?!"))
    return (cut[: end + 1] if end > limit // 2 else cut).strip()


def speech_plan(
    answer: Optional[Dict[str, Any]] = None,
    *,
    question: str = "",
    game: str = "",
    language: Optional[str] = None,
) -> Dict[str, Any]:
    """How the coach says one answer: its genre, its voice and the text aloud."""
    answer = answer or {}
    text = spoken_text(answer)
    code = language or answer.get("language") or detect_language(text or question) or "en"
    code = str(code).strip().lower()[:2] or "en"
    genre = genre_of(f"{question} {answer.get('game') or ''}", game)
    return {
        "ok": bool(text),
        "language": code,
        "genre": genre["id"],
        "style": genre["name"],
        "tone": genre["tone"],
        "text": text,
        "voice": voice_profile(genre["id"], code),
    }
