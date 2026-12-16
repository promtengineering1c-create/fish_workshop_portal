"""
Адаптер временной блокировки входа после серии неверных паролей на базе Redis (ADR-007).
Атомарно считает ошибки через Lua-скрипт и работает в режиме fail-open при сбое Redis.
"""

from __future__ import annotations

import logging
from typing import Any

from redis import Redis
from redis.exceptions import RedisError

from core.interfaces import ILoginLockout

logger = logging.getLogger(__name__)

_RECORD_FAILURE_LUA = """
local count_key = KEYS[1]
local block_key = KEYS[2]
local max_attempts = tonumber(ARGV[1])
local lockout_sec = tonumber(ARGV[2])
local window_sec = tonumber(ARGV[3])

local existing_ttl = redis.call('TTL', block_key)
if existing_ttl > 0 then
    return existing_ttl
end

local current = redis.call('INCR', count_key)
if current == 1 then
    redis.call('EXPIRE', count_key, window_sec)
end

if current >= max_attempts then
    redis.call('SET', block_key, '1', 'EX', lockout_sec)
    redis.call('DEL', count_key)
    return lockout_sec
end

return 0
"""


class RedisLoginLockout(ILoginLockout):
    """Реализация ILoginLockout на Redis с атомарным Lua-скриптом и fail-open при сбое."""

    def __init__(
        self,
        *,
        redis_url: str | None = None,
        max_failed_attempts: int = 5,
        lockout_seconds: int = 300,
        attempt_window_seconds: int = 900,
        socket_connect_timeout: float = 1.0,
        socket_timeout: float = 1.0,
        key_prefix: str = "ll:",
        client: Any | None = None,
    ) -> None:
        if max_failed_attempts <= 0:
            raise ValueError("max_failed_attempts must be > 0")
        if lockout_seconds <= 0:
            raise ValueError("lockout_seconds must be > 0")
        if attempt_window_seconds <= 0:
            raise ValueError("attempt_window_seconds must be > 0")
        if client is None and not redis_url:
            raise ValueError("Either redis_url or client must be provided")

        self._max_failed_attempts = max_failed_attempts
        self._lockout_seconds = lockout_seconds
        self._attempt_window_seconds = attempt_window_seconds
        self._key_prefix = key_prefix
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
        self._record_script = self._client.register_script(_RECORD_FAILURE_LUA)

    def _validate_key(self, key: str) -> str:
        if not key or not key.strip():
            raise ValueError("Lockout key must be a non-empty string")
        return key.strip()

    def _count_key(self, key: str) -> str:
        return f"{self._key_prefix}cnt:{key}"

    def _block_key(self, key: str) -> str:
        return f"{self._key_prefix}blk:{key}"

    def get_retry_after(self, key: str) -> int:
        clean_key = self._validate_key(key)
        block_key = self._block_key(clean_key)
        try:
            ttl = self._client.ttl(block_key)
            return int(ttl) if isinstance(ttl, int) and ttl > 0 else 0
        except RedisError:
            logger.exception("Redis login lockout get_retry_after error for key=%s", block_key)
            return 0

    def record_failure(self, key: str) -> int:
        clean_key = self._validate_key(key)
        count_key = self._count_key(clean_key)
        block_key = self._block_key(clean_key)
        try:
            result = self._record_script(
                keys=[count_key, block_key],
                args=[
                    self._max_failed_attempts,
                    self._lockout_seconds,
                    self._attempt_window_seconds,
                ],
            )
            return max(0, int(result))
        except RedisError:
            logger.exception("Redis login lockout record_failure error for key=%s", block_key)
            return 0

    def reset(self, key: str) -> None:
        clean_key = self._validate_key(key)
        count_key = self._count_key(clean_key)
        block_key = self._block_key(clean_key)
        try:
            self._client.delete(count_key, block_key)
        except RedisError:
            logger.exception("Redis login lockout reset error for key=%s", block_key)