from __future__ import annotations

import asyncio
import io
import os
from typing import Any, Dict, Optional

# The hearing: the lighter path for the voice. faster-whisper runs on the CPU
# (int8) and reads the answer's language; the model is loaded once and kept.
# `AIGAMERIA_STT_MODEL` names another size (tiny, base, small, medium).
DEFAULT_MODEL = "small"

_models: Dict[str, Any] = {}


def _load(size: str):
    model = _models.get(size)
    if model is None:
        from faster_whisper import WhisperModel

        model = WhisperModel(size, device="cpu", compute_type="int8")
        _models[size] = model
    return model


def _run(model, audio: bytes, language: Optional[str]) -> tuple[str, str]:
    segments, info = model.transcribe(io.BytesIO(audio), language=language or None)
    text = "".join(segment.text or "" for segment in segments).strip()
    return text, str(getattr(info, "language", "") or "")


async def hear(
    audio: bytes,
    *,
    language: Optional[str] = None,
    model_size: Optional[str] = None,
) -> Dict[str, Any]:
    """The words of a recording, in the language that was said."""
    if not audio:
        return {"ok": False, "text": "", "language": language or "", "reason": "nothing was sent"}
    size = model_size or os.getenv("AIGAMERIA_STT_MODEL") or DEFAULT_MODEL
    try:
        model = _load(size)
    except Exception as error:  # noqa: BLE001
        return {
            "ok": False,
            "text": "",
            "language": language or "",
            "reason": f"the hearing model is not ready: {error}",
        }
    try:
        text, detected = await asyncio.to_thread(_run, model, audio, language)
    except Exception as error:  # noqa: BLE001
        return {"ok": False, "text": "", "language": language or "", "reason": str(error)}
    if not text:
        return {
            "ok": False,
            "text": "",
            "language": language or detected,
            "reason": "nothing was said",
        }
    return {"ok": True, "text": text, "language": language or detected or ""}
