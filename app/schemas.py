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


class AskResponse(BaseModel):
    ok: bool = True
    cached: bool = False
    cache_tier: str = "miss"  # memory | redis | redis-shared | singleflight | miss
    elapsed_ms: int = 0
    answer_language: str = "en"
    query_english: str = ""
    markdown: str = ""
    structured: GameAnswer
