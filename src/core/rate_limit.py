"""Redis-backed request limits with a process-local fallback."""

from __future__ import annotations

import asyncio
import math
import threading
import time
import weakref
from dataclasses import dataclass
from typing import Any

from starlette.requests import Request

from src.core.config import settings

_RATE_LIMIT_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
local ttl = redis.call('TTL', KEYS[1])
if ttl < 0 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
    ttl = tonumber(ARGV[1])
end
return {count, ttl}
"""


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    retry_after: int = 0


class InMemoryRateLimiter:
    def __init__(self, max_entries: int = 10_000) -> None:
        self._entries: dict[str, tuple[int, float]] = {}
        self._lock = threading.Lock()
        self._max_entries = max(1, max_entries)

    async def hit(self, key: str, limit: int, window_seconds: int) -> RateLimitResult:
        if limit <= 0:
            return RateLimitResult(True)
        now = time.monotonic()
        with self._lock:
            for expired_key, (_, reset_at) in list(self._entries.items()):
                if reset_at <= now:
                    del self._entries[expired_key]
            if key not in self._entries and len(self._entries) >= self._max_entries:
                oldest_key = min(self._entries, key=lambda entry: self._entries[entry][1])
                del self._entries[oldest_key]
            count, reset_at = self._entries.get(key, (0, now + window_seconds))
            count += 1
            self._entries[key] = (count, reset_at)
            if count > limit:
                return RateLimitResult(False, max(1, math.ceil(reset_at - now)))
        return RateLimitResult(True)


class RateLimiter:
    def __init__(self) -> None:
        self._memory = InMemoryRateLimiter()
        self._clients: weakref.WeakKeyDictionary[Any, Any] = weakref.WeakKeyDictionary()
        self._client_lock = threading.Lock()

    def _client(self) -> Any:
        from redis.asyncio import from_url

        loop = asyncio.get_running_loop()
        with self._client_lock:
            client = self._clients.get(loop)
            if client is None:
                client = from_url(
                    settings.redis_url,
                    socket_connect_timeout=settings.rate_limit_redis_timeout_s,
                    socket_timeout=settings.rate_limit_redis_timeout_s,
                    decode_responses=True,
                )
                self._clients[loop] = client
            return client

    async def hit(self, key: str, limit: int, window_seconds: int) -> RateLimitResult:
        if limit <= 0:
            return RateLimitResult(True)
        try:
            client = self._client()
            async with asyncio.timeout(settings.rate_limit_redis_timeout_s):
                count, ttl = await client.eval(_RATE_LIMIT_SCRIPT, 1, key, window_seconds)
                count = int(count)
                ttl = int(ttl)
            if count > limit:
                return RateLimitResult(False, max(1, ttl))
            return RateLimitResult(True)
        except Exception:
            return await self._memory.hit(key, limit, window_seconds)


def client_ip(request: Request) -> str:
    """Use the right-most forwarded address because the single trusted proxy appends it."""
    if settings.trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.rsplit(",", 1)[-1].strip()
    client = request.scope.get("client")
    return str(client[0]) if client else "unknown"


request_rate_limiter = RateLimiter()
