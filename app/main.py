from __future__ import annotations

import asyncio
import hmac
import logging
import time
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import httpx
from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse

from . import __version__
from .adk_agent import GamingAgent
from .audit import audit_codebase
from .audit_page import AUDIT_HTML
from .cache import ResponseCache
from .config import Settings, get_settings
from .deep_search import DeepSearch
from .diagnostics import recent as recent_diagnostics
from .free_tokens import FreeTokenReservoir
from .free_tokens_page import FREE_TOKENS_HTML
from .pipeline import AigameriaPipeline
from .router import BridgeRouter
from .token_vault import TokenVault, new_request_id, public_envelope
from .token_vault_api import build_token_vault_router
from .schemas import (
    AskRequest,
    AskResponse,
    FreeTokensRequest,
    SayRequest,
    SpeechRequest,
    TranslateRequest,
    TranslateResponse,
    TranslateStringsRequest,
    TranslateStringsResponse,
)
from .singleflight import SingleFlight
from .speech import genre_of, speech_plan
from .translator import detect_language, translate_line, translate_strings
from .hear import hear, warm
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
    free_tokens = FreeTokenReservoir(settings, client, cache)
    free_tokens.start_background()
    token_vault = TokenVault(settings, cache, free_tokens)

    app.state.settings = settings
    app.state.services = SimpleNamespace(
        settings=settings,
        client=client,
        cache=cache,
        router=router,
        search=search,
        agent=agent,
        pipeline=pipeline,
        free_tokens=free_tokens,
        token_vault=token_vault,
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

    # The hearing model is loaded in the background from the moment the service
    # starts, so the first recording is not the one paying for a cold model.
    hearing = asyncio.create_task(warm())

    try:
        yield
    finally:
        hearing.cancel()
        await free_tokens.stop_background()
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


def _admin_problem(
    token: Optional[str], settings: Optional[Settings] = None
) -> Optional[tuple[int, str]]:
    """Why an admin request is refused, or None when it may run.

    With AIGAMERIA_ADMIN_TOKEN set the X-Admin-Token header must match it.
    With no token configured the admin API fails closed (401): only an
    explicit development opt-in (environment development and
    AIGAMERIA_ADMIN_ALLOW_OPEN=true) leaves it open without a token.
    """
    if settings is None:
        settings = get_settings()
    secret = (settings.admin_token or "").strip()
    if secret:
        given = (token or "").strip()
        if not given:
            return 401, "admin token required"
        if not hmac.compare_digest(given, secret):
            return 403, "admin token rejected"
        return None
    environment = (settings.environment or "production").strip().lower()
    if environment in ("development", "dev") and bool(settings.admin_allow_open):
        return None
    return 401, "admin token is not configured"


def require_admin(
    request: Request,
    x_admin_token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
) -> None:
    """FastAPI dependency: every admin endpoint goes through this one gate."""
    settings = getattr(request.app.state, "settings", None) or get_settings()
    problem = _admin_problem(x_admin_token, settings)
    if problem is not None:
        status, detail = problem
        raise HTTPException(status_code=status, detail=detail)


def _token_vault() -> TokenVault:
    return _services().token_vault


# The Universal Free Token Vault: public API + separate admin API.
app.include_router(build_token_vault_router(_token_vault, require_admin))


@app.middleware("http")
async def vault_request_size_limit(request: Request, call_next):
    """Reject an oversized Token Vault request before its body is parsed."""
    if request.url.path.startswith("/api/v1/token-vault/"):
        limit = max(1, int(get_settings().vault_max_request_bytes))
        header = request.headers.get("content-length")
        if header and header.strip().isdigit() and int(header.strip()) > limit:
            body = public_envelope(
                new_request_id(), "error", None, None, "request_too_large"
            )
            return JSONResponse(status_code=413, content=body)
    return await call_next(request)


@app.get("/")
async def root() -> Dict[str, Any]:
    services = _services()
    return {
        "service": services.settings.service_name,
        "version": __version__,
        "docs": "/docs",
        "ask": "/api/v1/ask",
        "translate": "/api/v1/translate",
        "translate_strings": "/api/v1/translate/strings",
        "say": "/api/v1/say",
        "free_tokens": "/free-tokens",
        "free_tokens_api": "/api/v1/free-tokens",
        "token_vault": "/api/v1/token-vault",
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
        "free_tokens": await services.free_tokens.health_summary(),
        "bridges": services.router.health(),
        "inflight": services.pipeline.singleflight.inflight_count,
    }


@app.get("/health/nvidia")
async def health_nvidia(_admin: None = Depends(require_admin)) -> Dict[str, Any]:
    """Production readiness of NVIDIA source #2 (admin data: X-Admin-Token)."""
    return await _services().free_tokens.nvidia_health()


@app.get("/api/v1/diagnostics")
async def diagnostics(_admin: None = Depends(require_admin)) -> Dict[str, Any]:
    """Recent stage failures (translation, search, fetch): admin only."""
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


@app.post("/api/v1/translate", response_model=TranslateResponse)
async def translate(req: TranslateRequest) -> TranslateResponse:
    """One Game Sub line translated into the target language, with its engine.

    The source is what the OCR engine read (or what the line itself detects as),
    never assumed to be English; the line is translated by this backend's own
    keyless chain, so no public translation site is ever called by the page.
    """
    services = _services()
    source = (req.source or detect_language(req.text) or "en").strip().lower()[:12]
    target = req.target.strip().lower()[:12]
    try:
        result = await asyncio.wait_for(
            translate_line(req.text, target, services.router, source=source),
            timeout=services.settings.request_timeout,
        )
    except asyncio.TimeoutError as exc:
        raise HTTPException(
            status_code=504,
            detail="The line took too long to translate; try again.",
        ) from exc
    if not result.get("ok"):
        raise HTTPException(
            status_code=502,
            detail="The Aigameria backend could not translate that line.",
        )
    return TranslateResponse(
        ok=True,
        text=str(result["text"]),
        engine=str(result["engine"]),
        source=source,
        target=target,
    )


@app.post("/api/v1/translate/strings", response_model=TranslateStringsResponse)
async def translate_interface(req: TranslateStringsRequest) -> TranslateStringsResponse:
    """The application's own words in the interface language chosen at step 1.

    Game Sub offers every language at its first question; a language whose
    interface words are not written in the page is translated here from the
    English table and kept on the device. A failure is said plainly, and the
    ready screen states the interface stays in English.
    """
    services = _services()
    target = req.target.strip().lower()[:12]
    try:
        translations = await asyncio.wait_for(
            translate_strings(req.strings, target, services.router),
            timeout=max(services.settings.request_timeout, 60.0),
        )
    except asyncio.TimeoutError as exc:
        raise HTTPException(
            status_code=504,
            detail="The interface words took too long to translate; try again.",
        ) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=502,
            detail="The Aigameria backend could not translate the interface words.",
        ) from exc
    if len(translations) != len(req.strings):
        raise HTTPException(
            status_code=502,
            detail="The Aigameria backend returned a different number of words.",
        )
    return TranslateStringsResponse(
        ok=True,
        translations=translations,
        target=target,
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


@app.get("/api/v1/free-tokens")
async def free_tokens_state(
    _admin: None = Depends(require_admin),
) -> Dict[str, Any]:
    """مخزن توکن‌های رایگان: per-provider exact usage and real health."""
    return await _services().free_tokens.snapshot()


@app.get("/api/v1/free-tokens/models")
async def free_tokens_models(
    _admin: None = Depends(require_admin),
) -> Dict[str, Any]:
    """The NVIDIA registry (active + diagnostic) with each model's health."""
    snapshot = await _services().free_tokens.snapshot()
    nvidia = snapshot["nvidia"]
    return {
        "ok": True,
        "active": nvidia["active_models"],
        "diagnostic": nvidia["diagnostic_models"],
        "active_count": nvidia["active_count"],
        "diagnostic_count": nvidia["diagnostic_count"],
        "baseline": nvidia["baseline"],
        "discovery": nvidia["discovery"],
        "revalidation": nvidia["revalidation"],
    }


@app.post("/api/v1/free-tokens/run")
async def free_tokens_run(
    req: FreeTokensRequest,
    x_provider_key: Optional[str] = Header(default=None, alias="X-Provider-Key"),
    _admin: None = Depends(require_admin),
) -> Dict[str, Any]:
    """Route one request to a healthy model and record its exact usage.

    A caller may pass their own provider key in the ephemeral X-Provider-Key
    header for this one request; it is never logged, stored or returned. The
    admin gate (X-Admin-Token) always runs first.
    """
    return await _services().free_tokens.run(
        prompt=req.prompt,
        language=req.language,
        provider=req.provider,
        model=req.model,
        task=req.task,
        max_tokens=req.max_tokens,
        failover=req.failover,
        timeout=req.timeout,
        key=x_provider_key,
    )


@app.post("/api/v1/free-tokens/check")
async def free_tokens_check(
    x_provider_key: Optional[str] = Header(default=None, alias="X-Provider-Key"),
    _admin: None = Depends(require_admin),
) -> Dict[str, Any]:
    """Live availability check now: GET /models for every configured provider."""
    return await _services().free_tokens.check_live(key=x_provider_key)


@app.post("/api/v1/free-tokens/revalidate")
async def free_tokens_revalidate(
    _admin: None = Depends(require_admin),
) -> Dict[str, Any]:
    """Run one bounded revalidation tick (discovery + at most N due probes)."""
    return await _services().free_tokens.revalidate()


@app.post("/api/v1/free-tokens/verify")
async def free_tokens_verify(
    x_provider_key: Optional[str] = Header(default=None, alias="X-Provider-Key"),
    _admin: None = Depends(require_admin),
) -> Dict[str, Any]:
    """Real HTTP acceptance check of NVIDIA: one live call per active model.

    The X-Provider-Key header may carry the key for this one check; it is
    never logged, stored or returned. The admin gate (X-Admin-Token) always
    runs first.
    """
    return await _services().free_tokens.verify_nvidia(key=x_provider_key)


@app.get("/api/v1/free-tokens/email")
async def free_tokens_email(
    to: Optional[str] = None,
    _admin: None = Depends(require_admin),
) -> Dict[str, Any]:
    """A ready email draft holding the exact per-provider totals (nothing sent)."""
    return await _services().free_tokens.email_report(to=to)


@app.get("/free-tokens", response_class=HTMLResponse)
async def free_tokens_page() -> str:
    """The «مخزن توکن‌های رایگان» page."""
    return FREE_TOKENS_HTML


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
