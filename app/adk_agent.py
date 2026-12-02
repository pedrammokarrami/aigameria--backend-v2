from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from .config import Settings
from .router import BridgeRouter
from .utils import extract_json

log = logging.getLogger(__name__)

SYSTEM_INSTRUCTION = """You are Aigameria, a gaming coach and walkthrough specialist.

You are trained for EVERY video-game genre: FPS, third-person shooters, MOBA, MMO,
RPG, action-adventure, souls-like, sports/football (FC), racing, battle royale,
strategy, survival, indie and mobile games.

Your job:
1. Answer with complete, accurate, up-to-date instructions for the exact game and
   topic the user asks about: tutorials, step-by-step walkthroughs, builds and
   loadouts, settings, counters, boss strategies, progression and pro tips.
2. Ground every number, setting, step and mechanic in the research context you are
   given. Never invent patch numbers, sensitivities, stats or steps. If a detail is
   genuinely missing from the context, say exactly what is missing in "summary" and
   use the follow-up search tool once with a precise query before answering.
3. Keep game titles, button names and stat abbreviations (L1, R2, FPS, DPS, FOV,
   ADS, DPI, MMR, AoE) unchanged.
4. Produce clean, ordered, human-readable sections, and return a JSON object with
   these exact keys: game, topic, summary, steps, loadout_or_settings, pro_tips.
   "steps" must contain at least 3 concrete steps whenever the game is known.
"""

PROMPT_TEMPLATE = """GAME (best guess): {game}
TOPIC: {topic}
USER QUESTION (normalized English): {question}

RESEARCH CONTEXT (live web sources collected by the internal DeepSearch engine):
{context}

SOURCE LIST:
{sources}

Return ONLY a JSON object with this exact shape:
{{"game": "string", "topic": "string", "summary": "string",
  "steps": ["step 1", "step 2", "..."],
  "loadout_or_settings": ["exact setting or loadout value"],
  "pro_tips": ["tip"]}}

Rules:
- Write in English, even if the question was translated from another language.
- Use the research context for every concrete number, setting and step.
- Steps must be ordered and specific enough to follow without extra questions.
- If the context lacks a needed detail, describe the gap inside "summary" instead
  of guessing it.
"""


class GamingAgent:
    """Internal Aigameria gaming specialist built on Google ADK.

    The agent is wired to the internal DeepSearch tool and to a keyless router
    model layer. If ADK is unavailable at runtime, the same persona is executed
    through the router directly so answers keep flowing.
    """

    def __init__(self, settings: Settings, router: BridgeRouter) -> None:
        self.settings = settings
        self.router = router
        self._agent: Optional[Any] = None
        self._runner: Optional[Any] = None
        self._session_service: Optional[Any] = None
        self._session_id: Optional[str] = None
        self._adk_failed = False

    # -- ADK wiring ---------------------------------------------------
    def _ensure_runner(self) -> Optional[Any]:
        if self._adk_failed:
            return None
        if self._runner is not None:
            return self._runner
        try:
            from google.adk.agents import LlmAgent
            from google.adk.models.lite_llm import LiteLlm
            from google.adk.runners import Runner
            from google.adk.sessions import InMemorySessionService
            from google.adk.tools import FunctionTool

            base = (
                self.settings.adk_model_base.strip()
                or f"http://127.0.0.1:{self.settings.port}/v1"
            )
            lite_model = LiteLlm(
                model=self.settings.adk_model,
                api_base=base,
                api_key="aigameria-local",
                temperature=0.35,
                max_tokens=2400,
            )
            agent = LlmAgent(
                name="aigameria_gaming_coach",
                model=lite_model,
                instruction=SYSTEM_INSTRUCTION,
                tools=[FunctionTool(follow_up_search)],
            )
            session_service = InMemorySessionService()
            runner = Runner(
                agent=agent,
                app_name=self.settings.adk_app_name,
                session_service=session_service,
            )
            self._agent = agent
            self._session_service = session_service
            self._runner = runner
            log.info("ADK gaming agent ready (model=%s)", self.settings.adk_model)
            return runner
        except Exception as exc:  # noqa: BLE001 - degrade gracefully
            self._adk_failed = True
            self._runner = None
            log.warning("ADK unavailable (%s); using the direct pipeline", exc)
            return None

    async def _ensure_session_id(self) -> Optional[str]:
        if self._session_service is None:
            return None
        if self._session_id:
            return self._session_id
        try:
            session = await self._session_service.create_session(
                app_name=self.settings.adk_app_name,
                user_id=self.settings.adk_user_id,
            )
            self._session_id = getattr(session, "id", None)
        except Exception as exc:  # noqa: BLE001
            log.warning("could not create ADK session: %s", exc)
            self._session_id = None
        return self._session_id

    async def _run_adk(self, prompt: str) -> str:
        runner = self._ensure_runner()
        if runner is None:
            raise RuntimeError("ADK is not available")
        session_id = await self._ensure_session_id()
        if not session_id:
            raise RuntimeError("ADK session is not available")

        from google.genai import types as genai_types

        message = genai_types.Content(
            role="user",
            parts=[genai_types.Part(text=prompt)],
        )
        final_texts: List[str] = []
        last_text = ""
        async for event in runner.run_async(
            user_id=self.settings.adk_user_id,
            session_id=session_id,
            new_message=message,
        ):
            error_code = getattr(event, "error_code", None)
            if error_code:
                raise RuntimeError(
                    f"ADK event error {error_code}: {getattr(event, 'error_message', '')}"
                )
            content = getattr(event, "content", None)
            if content is None:
                continue
            text = "".join(
                part.text
                for part in (getattr(content, "parts", None) or [])
                if getattr(part, "text", None)
            )
            if not text.strip():
                continue
            last_text = text
            is_final = getattr(event, "is_final_response", None)
            if callable(is_final) and is_final():
                final_texts.append(text)
        return (final_texts[-1] if final_texts else last_text).strip()

    # -- answer generation --------------------------------------------
    async def reason(
        self,
        *,
        game: str,
        topic: str,
        question: str,
        context: str,
        sources: List[dict],
    ) -> Optional[Dict[str, Any]]:
        """Return the structured English answer bundle, or None on failure."""
        prompt = PROMPT_TEMPLATE.format(
            game=game or "unknown",
            topic=topic or "general guide",
            question=question,
            context=context[: self.settings.max_context_chars] or "(no research context)",
            sources="\n".join(
                f"- {item.get('title', '')}: {item.get('url', '')}"
                for item in (sources or [])[:8]
            )
            or "(none)",
        )

        raw = ""
        if self.settings.adk_enabled:
            try:
                raw = await self._run_adk(prompt)
            except Exception as exc:  # noqa: BLE001
                log.warning("ADK agent failed (%s); falling back to the router", exc)
                raw = ""

        if not raw:
            try:
                raw = await self.router.chat(
                    [
                        {"role": "system", "content": SYSTEM_INSTRUCTION + " Output valid JSON only."},
                        {"role": "user", "content": prompt},
                    ],
                    temperature=0.35,
                    max_tokens=2400,
                    timeout=self.settings.upstream_timeout,
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("router completion failed: %s", exc)
                return None

        parsed = extract_json(raw)
        if not isinstance(parsed, dict):
            parsed = await self._repair_json(raw)
        if not isinstance(parsed, dict):
            log.warning("agent did not return usable JSON")
            return None
        return parsed

    async def _repair_json(self, raw: str) -> Optional[Dict[str, Any]]:
        try:
            repaired = await self.router.chat(
                [
                    {
                        "role": "system",
                        "content": (
                            "Repair the following text into a single valid JSON object "
                            "with the keys game, topic, summary, steps, "
                            "loadout_or_settings, pro_tips. Output JSON only."
                        ),
                    },
                    {"role": "user", "content": raw[:6000]},
                ],
                temperature=0.0,
                max_tokens=2000,
                timeout=12.0,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("JSON repair failed: %s", exc)
            return None
        parsed = extract_json(repaired)
        return parsed if isinstance(parsed, dict) else None


def follow_up_search(query: str) -> dict:
    """Search the web for up-to-date video game guides, builds, settings and patch notes.

    Args:
        query: A precise English search query, e.g. "Elden Ring Malenia boss guide".

    Returns:
        A dict with a "results" list of {title, url, snippet}.
    """
    from .deep_search import quick_search_sync

    try:
        return {"results": quick_search_sync(query, max_results=6)}
    except Exception as exc:  # noqa: BLE001
        log.warning("follow-up search failed: %s", exc)
        return {"results": [], "error": str(exc)}
