from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field


class AskRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=2000)
    game: Optional[str] = Field(default=None, max_length=120)
    topic: Optional[str] = Field(default=None, max_length=120)
    language: Optional[str] = Field(default=None, max_length=12)
    include_sources: bool = True
    use_cache: bool = True


class Source(BaseModel):
    title: str = ""
    url: str = ""


class GameAnswer(BaseModel):
    game: str = ""
    topic: str = ""
    summary: str = ""
    steps: List[str] = Field(default_factory=list)
    loadout_or_settings: List[str] = Field(default_factory=list)
    pro_tips: List[str] = Field(default_factory=list)
    sources: List[Source] = Field(default_factory=list)
    language: str = "en"


class VoiceProfile(BaseModel):
    language: str = "en"
    locale: str = "en-US"
    style: str = "Coach"
    tone: str = ""
    rate: float = 1.0
    pitch: float = 1.0
    volume: float = 1.0


class SpeechPlan(BaseModel):
    ok: bool = False
    language: str = "en"
    genre: str = "default"
    style: str = "Coach"
    tone: str = ""
    text: str = ""
    voice: VoiceProfile = Field(default_factory=VoiceProfile)


class SpeechRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)
    language: Optional[str] = Field(default=None, max_length=12)
    game: Optional[str] = Field(default=None, max_length=120)
    question: Optional[str] = Field(default=None, max_length=400)


class SayRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)
    language: Optional[str] = Field(default=None, max_length=12)
    game: Optional[str] = Field(default=None, max_length=120)
    genre: Optional[str] = Field(default=None, max_length=40)
    voice: Optional[str] = Field(default=None, max_length=120)


class AskResponse(BaseModel):
    ok: bool = True
    cached: bool = False
    cache_tier: str = "miss"  # memory | redis | redis-shared | singleflight | miss
    elapsed_ms: int = 0
    answer_language: str = "en"
    query_english: str = ""
    markdown: str = ""
    structured: GameAnswer
    speech: Optional[SpeechPlan] = None
