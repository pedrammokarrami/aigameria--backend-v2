from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, Tuple

log = logging.getLogger(__name__)


class SingleFlight:
    """Coalesce concurrent identical work into one upstream execution.

    Everyone asking while a computation is in flight awaits the same task and
    receives its result, so upstream endpoints are hit once, not N times.
    """

    def __init__(self) -> None:
        self._inflight: Dict[str, asyncio.Task] = {}

    async def do(
        self,
        key: str,
        factory: Callable[[], Awaitable[Any]],
    ) -> Tuple[Any, bool]:
        """Run the factory once per key; return (value, was_leader)."""
        task = self._inflight.get(key)
        leader = False
        if task is None:
            task = asyncio.create_task(factory())
            self._inflight[key] = task
            leader = True

            def _cleanup(finished: asyncio.Task, cache_key: str = key) -> None:
                if self._inflight.get(cache_key) is finished:
                    self._inflight.pop(cache_key, None)
                if finished.cancelled():
                    log.debug("singleflight task cancelled for %s", cache_key)
                else:
                    exc = finished.exception()
                    if exc is not None:
                        log.debug("singleflight task failed for %s: %s", cache_key, exc)

            task.add_done_callback(_cleanup)

        value = await asyncio.shield(task)
        return value, leader

    @property
    def inflight_count(self) -> int:
        return len(self._inflight)
