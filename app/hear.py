from __future__ import annotations

import asyncio
import io
import logging
import os
import threading
from typing import Any, Dict, Optional

# The hearing: the lighter path for the voice. faster-whisper runs on the CPU
# (int8) on this service's own server, no outside voice service and no key, and
# reads whichever language was spoken. The model is loaded once and kept.
# `AIGAMERIA_STT_MODEL` names another size (tiny, base, small, medium, turbo).
DEFAULT_MODEL = "small"

# The hearing has a deadline: a page that waits for words is told that none are
# coming instead of being left at an empty message box. The server gives up
# before the page does, so its own reason is what reaches the person.
HEAR_TIMEOUT_S = 30.0

# What each model needs in the machine's memory, in megabytes (int8 on the
# CPU), and the size to hear with when the one asked for does not fit. A model
# that is loaded on a server with no room left takes the whole machine down
# with it, so the memory is read before one is loaded.
MODEL_MB = {"tiny": 260, "base": 400, "small": 800, "medium": 2200, "turbo": 2000}
SMALLER = {"turbo": "small", "medium": "small", "small": "base", "base": "tiny"}

# What "no language named" is called on the wire: the browser asks for `auto`
# and Whisper picks the language from the speech itself, so one button answers
# every language without a setting.
AUTO_LANGUAGES = {"", "auto", "any", "none", "*"}

log = logging.getLogger(__name__)

_models: Dict[str, Any] = {}
_load_lock = threading.Lock()


def _load(size: str):
    model = _models.get(size)
    if model is not None:
        return model
    # One load at a time: two recordings arriving on a cold server share the
    # model that is being read for them instead of loading a second copy.
    with _load_lock:
        model = _models.get(size)
        if model is None:
            from faster_whisper import WhisperModel

            model = WhisperModel(size, device="cpu", compute_type="int8")
            _models[size] = model
            log.info("the hearing model %s is loaded", size)
    return model


def _size(model_size: Optional[str] = None) -> str:
    return model_size or os.getenv("AIGAMERIA_STT_MODEL") or DEFAULT_MODEL


def _available_mb() -> int:
    """The memory the machine can still hand out, in megabytes, or 0 unknown."""
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except Exception:  # noqa: BLE001
        return 0
    return 0


def _fits(size: str) -> bool:
    available = _available_mb()
    if not available:
        return True  # not Linux, or no reading: the size asked for is used
    return available >= MODEL_MB.get(size, 600)


def _fitted(size: str) -> str:
    """The size this machine has room for: the one asked for, or the next smaller."""
    if size in _models:
        return size
    current = size
    while current in SMALLER and not _fits(current):
        current = SMALLER[current]
    return current


async def warm(model_size: Optional[str] = None) -> bool:
    """Load the hearing model before the first recording asks for it.

    The load runs in a worker thread, so the service keeps answering every page
    while a cold model is read: the first thing said on a fresh server is never
    the thing that pays for loading it. A model that cannot be loaded here is
    left for the first recording to report.
    """
    try:
        size = _fitted(_size(model_size))
        if not _fits(size):
            log.info("the hearing model waits: %s MB of memory free", _available_mb())
            return False
        await asyncio.to_thread(_load, size)
        return True
    except Exception as error:  # noqa: BLE001
        log.warning("the hearing model could not be loaded ahead of time: %s", error)
        return False


def _language_code(language: Optional[str]) -> Optional[str]:
    """The two-letter language Whisper is asked to hear, or None for any."""
    code = str(language or "").strip().lower().replace("_", "-").split("-")[0]
    if code in AUTO_LANGUAGES:
        return None
    return code if len(code) == 2 and code.isalpha() else None


def _run(model, audio: bytes, language: Optional[str]) -> tuple[str, str]:
    options = {
        # A beam and voice-activity gate make short recordings accurate and keep
        # silence from being turned into invented words; no context is carried
        # between pieces, because each piece is heard on its own.
        "beam_size": 5,
        "vad_filter": True,
        "condition_on_previous_text": False,
        "without_timestamps": True,
    }
    code = _language_code(language)
    try:
        segments, info = model.transcribe(io.BytesIO(audio), language=code, **options)
    except ValueError:
        # A language code the model does not know falls back to hearing every
        # language rather than failing the recording.
        if not code:
            raise
        segments, info = model.transcribe(io.BytesIO(audio), language=None, **options)
    text = "".join(segment.text or "" for segment in segments).strip()
    return text, str(getattr(info, "language", "") or "")


async def hear(
    audio: bytes,
    *,
    language: Optional[str] = None,
    model_size: Optional[str] = None,
    timeout: float = HEAR_TIMEOUT_S,
) -> Dict[str, Any]:
    """The words of a recording, in the language that was said."""
    if not audio:
        return {"ok": False, "text": "", "language": language or "", "reason": "nothing was sent"}
    asked = _size(model_size)
    size = _fitted(asked)
    if size != asked:
        log.warning(
            "the hearing model %s does not fit in %s MB of free memory; hearing with %s",
            asked,
            _available_mb(),
            size,
        )
    # One budget covers the load and the reading together, so a slow model and
    # a long recording can never add up to a page left waiting.
    deadline = asyncio.get_running_loop().time() + max(1.0, float(timeout))
    # The model is loaded and the recording is read in worker threads: neither
    # ever holds the service's event loop, so every other page keeps answering
    # while a cold model is being read.
    try:
        model = await asyncio.wait_for(
            asyncio.to_thread(_load, size), timeout=max(0.1, deadline - asyncio.get_running_loop().time())
        )
    except asyncio.TimeoutError:
        log.warning("the hearing model was still loading after %s s", round(timeout, 1))
        return {
            "ok": False,
            "text": "",
            "language": language or "",
            "reason": "the hearing model is still loading",
        }
    except Exception as error:  # noqa: BLE001
        log.warning("the hearing model could not be loaded: %s", error)
        return {
            "ok": False,
            "text": "",
            "language": language or "",
            "reason": f"the hearing model is not ready: {error}",
        }
    left = deadline - asyncio.get_running_loop().time()
    if left <= 0:
        return {
            "ok": False,
            "text": "",
            "language": language or "",
            "reason": "the hearing took too long",
        }
    try:
        text, detected = await asyncio.wait_for(
            asyncio.to_thread(_run, model, audio, language), timeout=left
        )
    except asyncio.TimeoutError:
        log.warning("the hearing did not finish within its %s s", round(timeout, 1))
        return {
            "ok": False,
            "text": "",
            "language": language or "",
            "reason": "the hearing took too long",
        }
    except Exception as error:  # noqa: BLE001
        log.warning("the recording could not be heard: %s", error)
        return {"ok": False, "text": "", "language": language or "", "reason": str(error)}
    if not text:
        return {
            "ok": False,
            "text": "",
            "language": language or detected,
            "reason": "nothing was said",
        }
    return {"ok": True, "text": text, "language": detected or _language_code(language) or ""}
