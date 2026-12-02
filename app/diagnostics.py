from __future__ import annotations

import datetime as _datetime
import threading
from collections import deque
from typing import Dict, List

_EVENTS: "deque[Dict[str, str]]" = deque(maxlen=60)
_LOCK = threading.Lock()


def record(stage: str, message: object) -> None:
    """Keep the last failures of each stage so /audit can show them live."""
    with _LOCK:
        _EVENTS.append(
            {
                "at": _datetime.datetime.utcnow().isoformat(timespec="seconds"),
                "stage": str(stage)[:32],
                "message": str(message)[:400],
            }
        )


def recent(limit: int = 12) -> List[Dict[str, str]]:
    with _LOCK:
        return list(_EVENTS)[-max(1, limit):]


def clear() -> None:
    with _LOCK:
        _EVENTS.clear()
