from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, Dict, List

import httpx
from fastapi import Body, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse

from . import __version__
from .adk_agent import GamingAgent
from .audit import audit_codebase
from .audit_page import AUDIT_HTML
from .cache import ResponseCache
from .config import get_settings
from .deep_search import DeepSearch
from .diagnostics import recent as recent_diagnostics
from .pipeline import AigameriaPipeline
from .router import BridgeRouter
from .schemas import AskRequest, AskResponse, SayRequest, SpeechRequest
from .singleflight import SingleFlight
from .speech import genre_of, speech_plan
from .hear import hear
from .say import say

log = logging.getLogger(__name__)

SERVICE_STARTED_AT = time.time()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    client = httpx.AsyncClient(
        timeout=httpx.Timeout(settings.upstream_timeout, connect=10.0),
        limits=httpx.Limits(max_connections=60, max_keepalive_connections=15),
        follow_redirects=True,
        headers={"Accept-Language": "en-US,en;q=0.9"},
    )
    cache = ResponseCache(settings)
    await cache.connect()

    router = BridgeRouter(settings, client)
    search = DeepSearch(settings, client)
    agent = GamingAgent(settings, router)
    pipeline = AigameriaPipeline(
        settings=settings,
        router=router,
        search=search,
        agent=agent,
        cache=cache,
        singleflight=SingleFlight(),
    )

    app.state.settings = settings
    app.state.services = SimpleNamespace(
        settings=settings,
        client=client,
        cache=cache,
        router=router,
        search=search,
        agent=agent,
        pipeline=pipeline,
    )
    log.info(
        "%s %s listening on %s:%s (bridges=%s, redis=%s)",
        settings.service_name,
        __version__,
        settings.host,
        settings.port,
        [bridge.name for bridge in router.bridges],
        "up" if cache.redis_ok else "memory-only",
    )

    try:
        yield
    finally:
        await cache.close()
        await client.aclose()
        log.info("aigameria backend shut down cleanly")


app = FastAPI(
    title="Aigameria ADK Backend",
    version=__version__,
    description=(
        "Keyless gaming coach and walkthrough microservice: internal DeepSearch, "
        "Google ADK gaming agent, multi-tier cache and router bridge pool."
    ),
    lifespan=lifespan,
)

_settings_for_cors = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=_settings_for_cors.cors_origin_list,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


def _services() -> SimpleNamespace:
    return app.state.services


@app.get("/")
async def root() -> Dict[str, Any]:
    services = _services()
    return {
        "service": services.settings.service_name,
        "version": __version__,
        "docs": "/docs",
        "ask": "/api/v1/ask",
        "health": "/health",
        "note": "Keyless gaming coach backend; no API keys required.",
    }


@app.get("/health")
async def health() -> Dict[str, Any]:
    services = _services()
    redis_ok = await services.cache.ping()
    return {
        "status": "ok",
        "service": services.settings.service_name,
        "version": __version__,
        "uptime_s": int(time.time() - SERVICE_STARTED_AT),
        "redis": "ok" if redis_ok else "unavailable",
        "adk_enabled": services.settings.adk_enabled,
        "bridges": services.router.health(),
        "inflight": services.pipeline.singleflight.inflight_count,
        "diagnostics": recent_diagnostics(5),
    }


@app.get("/api/v1/diagnostics")
async def diagnostics() -> Dict[str, Any]:
    """Recent stage failures (translation, search, fetch) for live debugging."""
    return {"events": recent_diagnostics(20)}


@app.post("/api/v1/speak")
async def speak(req: SpeechRequest) -> Dict[str, Any]:
    """How the coach says one text aloud: its genre, its voice and the words."""
    return speech_plan(
        {"summary": req.text, "steps": []},
        question=req.question or req.text,
        game=req.game or "",
        language=req.language,
    )


@app.post("/api/v1/voice")
async def voice(request: Request) -> Dict[str, Any]:
    """The words of a recording: the browser sends the audio, the coach hears it."""
    body = await request.body()
    if not body:
        raise HTTPException(status_code=400, detail="Send the recording as the body.")
    language = request.query_params.get("lang") or None
    result = await hear(body, language=language)
    if not result["ok"]:
        raise HTTPException(
            status_code=422,
            detail=result["reason"] or "Nothing was said in that recording.",
        )
    return {"ok": True, "text": result["text"], "language": result["language"]}


@app.post("/api/v1/say")
async def say_audio(req: SayRequest) -> Response:
    """The coach's voice: audio/mpeg, in the voice and the pace of the game's genre."""
    picked = genre_of(req.text, req.game or "")
    genre = req.genre or picked["id"]
    result = await say(
        req.text,
        language=req.language or "fa",
        genre=genre,
        voice=req.voice,
    )
    if not result["ok"]:
        raise HTTPException(status_code=503, detail=result["reason"])
    return Response(
        content=result["audio"],
        media_type=result.get("mime") or "audio/mpeg",
        headers={
            "x-aigameria-genre": genre,
            "x-aigameria-voice": result["voice"],
            "x-aigameria-rate": result["rate"],
            "x-aigameria-pitch": result["pitch"],
            "cache-control": "no-store",
        },
    )


@app.post("/api/v1/ask", response_model=AskResponse)
async def ask(req: AskRequest) -> AskResponse:
    services = _services()
    try:
        return await asyncio.wait_for(
            services.pipeline.ask(req),
            timeout=services.settings.request_timeout,
        )
    except asyncio.TimeoutError as exc:
        raise HTTPException(
            status_code=504,
            detail="The answer took too long; ask again with a shorter question.",
        ) from exc
    except Exception as exc:  # noqa: BLE001
        log.exception("ask failed")
        raise HTTPException(status_code=502, detail=f"upstream error: {exc}") from exc


def _clean_messages(raw: Any) -> List[Dict[str, str]]:
    messages: List[Dict[str, str]] = []
    if not isinstance(raw, list):
        return messages
    for item in raw:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "user").lower()
        if role not in {"system", "user", "assistant"}:
            role = "user"
        content = item.get("content")
        if isinstance(content, list):
            content = "".join(
                str(part.get("text", ""))
                for part in content
                if isinstance(part, dict)
            )
        text = str(content or "").strip()
        if not text:
            continue
        messages.append({"role": role, "content": text})
    return messages


@app.post("/v1/chat/completions")
async def chat_completions(payload: Dict[str, Any] = Body(...)) -> Dict[str, Any]:
    """Local OpenAI-compatible endpoint used by the ADK LiteLlm model layer."""
    services = _services()
    messages = _clean_messages(payload.get("messages"))
    if not messages:
        raise HTTPException(status_code=400, detail="messages is required")
    try:
        text = await services.router.chat(
            messages,
            temperature=float(payload.get("temperature") or 0.4),
            max_tokens=int(payload.get("max_tokens") or 2000),
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    prompt_chars = sum(len(message["content"]) for message in messages)
    return {
        "id": f"chatcmpl-aigameria-{uuid.uuid4().hex[:16]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": str(payload.get("model") or "aigameria-router"),
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": max(1, prompt_chars // 4),
            "completion_tokens": max(1, len(text) // 4),
            "total_tokens": max(1, (prompt_chars + len(text)) // 4),
        },
    }


@app.get("/api/v1/audit/code")
async def audit_code() -> Dict[str, Any]:
    """Prove there is no paid key/SDK in the codebase or example config."""
    return audit_codebase()


@app.get("/audit", response_class=HTMLResponse)
async def audit_page() -> str:
    """Browser-run strict 6-criteria audit (results table in the page)."""
    return AUDIT_HTML


@app.get("/v1/models")
async def models() -> Dict[str, Any]:
    return {
        "object": "list",
        "data": [
            {"id": "aigameria-router", "object": "model", "owned_by": "aigameria"},
            {"id": "aigameria-gaming-coach", "object": "model", "owned_by": "aigameria"},
        ],
    }


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    _settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=_settings.host,
        port=_settings.port,
        log_level=_settings.log_level.lower(),
    )
