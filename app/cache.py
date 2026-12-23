from __future__ import annotations

import copy
import hashlib
import json
import logging
import time
from collections import OrderedDict
from typing import Any, Optional

try:  # redis is optional at runtime: the service degrades to memory-only
    import redis.asyncio as redis_asyncio
except Exception:  # pragma: no cover - import guard
    redis_asyncio = None  # type: ignore[assignment]

from .config import Settings
from .utils import normalize_text

log = logging.getLogger(__name__)


def redact_url(url: str) -> str:
    """Hide any credentials in a connection URL before it is logged."""
    text = str(url or "")
    scheme, sep, rest = text.partition("://")
    if not sep:
        return text
    userinfo, at, host = rest.partition("@")
    if not at:
        return text
    if ":" in userinfo:
        user, _, _ = userinfo.partition(":")
        return f"{scheme}://{user}:***@{host}"
    return f"{scheme}://***@{host}"


def digest(*parts: str) -> str:
    """Stable short hash of normalized parts, used for cache keys."""
    hasher = hashlib.sha256()
    for part in parts:
        hasher.update(normalize_text(part or "").encode("utf-8"))
        hasher.update(b"\x1f")
    return hasher.hexdigest()[:40]


class MemoryLRU:
    """Short-lived in-process LRU for sub-50ms repeat responses."""

    def __init__(self, size: int = 512, ttl: int = 120) -> None:
        self._size = max(8, int(size))
        self._ttl = max(1, int(ttl))
        self._data: "OrderedDict[str, tuple[float, Any]]" = OrderedDict()

    def get(self, key: str) -> Optional[Any]:
        item = self._data.get(key)
        if item is None:
            return None
        expires_at, value = item
        if expires_at < time.time():
            self._data.pop(key, None)
            return None
        self._data.move_to_end(key)
        return copy.deepcopy(value)

    def set(self, key: str, value: Any) -> None:
        self._data[key] = (time.time() + self._ttl, copy.deepcopy(value))
        self._data.move_to_end(key)
        while len(self._data) > self._size:
            self._data.popitem(last=False)

    def clear(self) -> None:
        self._data.clear()

    def __len__(self) -> int:
        return len(self._data)


class ResponseCache:
    """Two-tier answer cache: in-memory LRU in front of an isolated Redis DB.

    Every Redis key is namespaced with the configured prefix so this service
    can share a Redis instance with other services without collisions.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.memory = MemoryLRU(settings.memory_cache_size, settings.memory_cache_ttl)
        self._redis: Optional[Any] = None
        self._redis_ok = False
        # Fixed-window counters (the Token Vault's per-minute rate limit),
        # kept in memory when Redis is unavailable.
        self._counters: dict[str, list[Any]] = {}

    # -- lifecycle -----------------------------------------------------
    async def connect(self) -> bool:
        if redis_asyncio is None:
            log.warning("redis library is not installed; memory-only cache")
            return False
        try:
            client = redis_asyncio.from_url(
                self.settings.redis_url,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=3,
                socket_timeout=3,
                health_check_interval=30,
            )
            await client.ping()
            self._redis = client
            self._redis_ok = True
            log.info(
                "redis cache connected (%s, prefix=%s)",
                redact_url(self.settings.redis_url),
                self.settings.redis_prefix,
            )
            return True
        except Exception as exc:  # pragma: no cover - depends on environment
            log.warning("redis unavailable (%s); falling back to memory cache", exc)
            self._redis = None
            self._redis_ok = False
            return False

    async def close(self) -> None:
        if self._redis is not None:
            try:
                await self._redis.aclose()
            except Exception:  # pragma: no cover
                pass
        self._redis = None
        self._redis_ok = False

    async def ping(self) -> bool:
        if self._redis is None:
            return False
        try:
            return bool(await self._redis.ping())
        except Exception:  # pragma: no cover
            return False

    @property
    def redis_ok(self) -> bool:
        return self._redis_ok

    # -- keyed access --------------------------------------------------
    def key(self, *parts: str) -> str:
        return self.settings.redis_prefix + ":".join(parts)

    async def get_json(self, key: str) -> Optional[Any]:
        if self._redis is None:
            return None
        try:
            raw = await self._redis.get(key)
        except Exception as exc:  # pragma: no cover
            log.debug("redis get failed for %s: %s", key, exc)
            return None
        if not raw:
            return None
        try:
            return json.loads(raw)
        except Exception:
            return None

    async def set_json(self, key: str, value: Any, ttl: Optional[int] = None) -> None:
        """Store a JSON value; ttl=0 keeps the key without expiry (the ledger).

        A positive ttl expires the key; ttl=None uses the shared answer ttl.
        With redis `volatile-lru`, the ledger and health keys (no expiry) are
        never evicted by memory pressure, only the expiring cache entries are.
        """
        if self._redis is None:
            return
        try:
            payload = json.dumps(value, ensure_ascii=False)
        except Exception as exc:  # pragma: no cover
            log.debug("could not serialize cache value for %s: %s", key, exc)
            return
        try:
            if ttl is not None and int(ttl) <= 0:
                await self._redis.set(key, payload)
            else:
                await self._redis.set(
                    key, payload, ex=int(ttl or self.settings.shared_cache_ttl)
                )
        except Exception as exc:  # pragma: no cover
            log.debug("redis set failed for %s: %s", key, exc)

    async def delete(self, key: str) -> None:
        if self._redis is None:
            return
        try:
            await self._redis.delete(key)
        except Exception:  # pragma: no cover
            pass

    async def incr(self, key: str, ttl: int = 60) -> int:
        """Add one to a fixed-window counter and return its new value.

        Redis INCR/EXPIRE when the Redis tier is up so the count is shared
        across workers; an in-process counter with the same expiry otherwise,
        so a rate limit still holds in memory-only mode.
        """
        window = max(1, int(ttl))
        if self._redis is not None:
            try:
                value = int(await self._redis.incr(key))
                if value == 1:
                    await self._redis.expire(key, window)
                return value
            except Exception as exc:  # pragma: no cover - depends on Redis
                log.debug("redis incr failed for %s: %s", key, exc)
        now = time.time()
        item = self._counters.get(key)
        if item is None or float(item[0]) <= now:
            self._counters[key] = [now + window, 1]
            value = 1
        else:
            item[1] = int(item[1]) + 1
            value = int(item[1])
        if len(self._counters) > 2048:
            for name in [n for n, v in self._counters.items() if float(v[0]) <= now][:1024]:
                self._counters.pop(name, None)
        return value

    async def ttl(self, key: str) -> int:
        """Seconds until a key expires: -1 no expiry, -2 missing, -3 unavailable."""
        if self._redis is None:
            return -3
        try:
            return int(await self._redis.ttl(key))
        except Exception:  # pragma: no cover
            return -3
