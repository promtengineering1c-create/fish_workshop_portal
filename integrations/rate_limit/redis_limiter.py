"""
Адаптер скользящего окна Rate Limiting на базе Redis ZSET + атомарного Lua-скрипта (ADR-007).
Безопасен при конкурентных запросах из нескольких потоков/воркеров Gunicorn и реплик web.
"""

from __future__ import annotations

from collections.abc import Callable
import logging
import secrets
import time
from typing import Any

from redis import Redis
from redis.exceptions import RedisError

from core.interfaces import IRateLimiter

logger = logging.getLogger(__name__)

_SLIDING_WINDOW_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

local cutoff = now_ms - window_ms
redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff)

local current = redis.call('ZCARD', key)
if current >= limit then
    return 0
end

redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, window_ms)
return 1
"""


def _default_now_ms() -> int:
    return time.time_ns() // 1_000_000


class RedisRateLimiter(IRateLimiter):
    """Реализация IRateLimiter на Redis ZSET с управляемой деградацией (fail-open / fail-closed)."""

    def __init__(
        self,
        *,
        redis_url: str | None = None,
        default_limit: int = 60,
        socket_connect_timeout: float = 1.0,
        socket_timeout: float = 1.0,
        key_prefix: str = "rl:",
        client: Any | None = None,
        now_ms_fn: Callable[[], int] = _default_now_ms,
    ) -> None:
        if default_limit <= 0:
            raise ValueError("default_limit must be > 0")
        if client is None and not redis_url:
            raise ValueError("Either redis_url or client must be provided")

        self._default_limit = default_limit
        self._key_prefix = key_prefix
        self._now_ms_fn = now_ms_fn
        self._client = (
            client
            if client is not None
            else Redis.from_url(
                redis_url,
                socket_connect_timeout=socket_connect_timeout,
                socket_timeout=socket_timeout,
                decode_responses=False,
            )
        )
        self._script = self._client.register_script(_SLIDING_WINDOW_LUA)

    def allow(
        self,
        key: str,
        *,
        limit: int | None = None,
        window_seconds: int = 60,
        fail_closed: bool = False,
    ) -> bool:
        if not key or not key.strip():
            raise ValueError("Rate limit key must be a non-empty string")

        effective_limit = self._default_limit if limit is None else limit
        if effective_limit <= 0:
            raise ValueError("limit must be > 0")
        if window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")

        now_ms = self._now_ms_fn()
        window_ms = window_seconds * 1000
        member = f"{now_ms}:{secrets.token_hex(4)}"
        full_key = f"{self._key_prefix}{key}"

        try:
            allowed = self._script(
                keys=[full_key],
                args=[now_ms, window_ms, effective_limit, member],
            )
            return bool(int(allowed))
        except RedisError:
            logger.exception(
                "Redis rate limiter error for key=%s (fail_closed=%s)",
                full_key,
                fail_closed,
            )
            return not fail_closed