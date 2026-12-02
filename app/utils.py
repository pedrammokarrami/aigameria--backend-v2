from __future__ import annotations

import json
import re
import unicodedata
from typing import Any, Optional

_WS_RE = re.compile(r"[ \t\u00a0]+")


def collapse(text: str) -> str:
    """Collapse runs of whitespace into single spaces."""
    return _WS_RE.sub(" ", (text or "")).strip()


def clean_block(text: str) -> str:
    """Collapse each line of a block of text and drop empty lines."""
    lines = [collapse(line) for line in (text or "").splitlines()]
    return "\n".join(line for line in lines if line)


def normalize_text(text: str) -> str:
    """Lower-cased, accent-free, whitespace-collapsed form for cache keys."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return collapse(stripped).lower()


def strip_code_fence(text: str) -> str:
    """Remove a surrounding ```json ... ``` fence if present."""
    out = (text or "").strip()
    if not out.startswith("```"):
        return out
    out = out[3:]
    if "\n" in out:
        first, rest = out.split("\n", 1)
        if first.strip().lower() in {"json", "javascript", "js", ""}:
            out = rest
    if out.rstrip().endswith("```"):
        out = out.rstrip()[:-3]
    return out.strip()


def extract_json(text: str) -> Optional[Any]:
    """Best-effort JSON extraction from a model reply."""
    raw = strip_code_fence(text)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        pass

    start: Optional[int] = None
    depth = 0
    in_string = False
    escaped = False
    for index, char in enumerate(raw):
        if start is None:
            if char in "[{":
                start = index
                depth = 1
            continue
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
            if depth == 0:
                candidate = raw[start : index + 1]
                try:
                    return json.loads(candidate)
                except Exception:
                    start = None
                    depth = 0
    return None


def as_string_list(value: Any, limit: int = 24) -> list[str]:
    """Coerce a model field into a clean list of non-empty strings."""
    if value is None:
        return []
    if isinstance(value, str):
        parts = re.split(r"\n+|(?<=[.!?])\s+(?=[A-Z0-9])", value)
    elif isinstance(value, (list, tuple, set)):
        parts = []
        for item in value:
            if isinstance(item, str):
                parts.extend(re.split(r"\n+", item))
            elif isinstance(item, dict):
                parts.append(": ".join(str(v) for v in item.values() if str(v).strip()))
            else:
                parts.append(str(item))
    else:
        parts = [str(value)]
    cleaned: list[str] = []
    for part in parts:
        line = collapse(part).lstrip("-*•").strip()
        if line and line not in cleaned:
            cleaned.append(line)
        if len(cleaned) >= limit:
            break
    return cleaned
