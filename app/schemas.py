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


class TranslateRequest(BaseModel):
    """One subtitle line read by Game Sub, from the OCR source to the target."""

    text: str = Field(..., min_length=1, max_length=2000)
    target: str = Field(..., min_length=2, max_length=12)
    source: Optional[str] = Field(default=None, max_length=12)


class TranslateResponse(BaseModel):
    ok: bool = True
    text: str = ""
    engine: str = "aigameria"
    source: str = "en"
    target: str = "fa"


class TranslateStringsRequest(BaseModel):
    """Game Sub's interface words, in the order the English table holds them."""

    strings: List[str] = Field(..., min_length=1, max_length=400)
    target: str = Field(..., min_length=2, max_length=12)
    source: Optional[str] = Field(default=None, max_length=12)


class TranslateStringsResponse(BaseModel):
    ok: bool = True
    translations: List[str] = Field(default_factory=list)
    engine: str = "aigameria"
    target: str = "fa"


class FreeTokensRequest(BaseModel):
    """The Free Tokens Repository: one routed run across the providers."""

    prompt: Optional[str] = Field(default=None, max_length=6000)
    language: Optional[str] = Field(default=None, max_length=12)
    provider: Optional[str] = Field(default=None, max_length=24)  # auto | deepseek | nvidia
    model: Optional[str] = Field(default=None, max_length=120)
    task: Optional[str] = Field(default=None, max_length=24)  # chat | reasoning | visible
    max_tokens: Optional[int] = Field(default=None, ge=16, le=8192)
    timeout: Optional[float] = Field(default=None, ge=0.1, le=300)
    failover: Optional[bool] = None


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
