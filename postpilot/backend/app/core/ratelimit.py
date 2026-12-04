"""Fixed-window rate limiter: Redis when available, in-process memory otherwise (dev/tests)."""

from __future__ import annotations

import contextlib
import threading
import time
from dataclasses import dataclass

import redis

from app.core.logging import get_logger

log = get_logger(__name__)


@dataclass(frozen=True)
class RateResult:
    allowed: bool
    remaining: int
    retry_after_s: int


class RateLimiter:
    def __init__(self, client: redis.Redis | None = None) -> None:
        self._client = client
        self._lock = threading.Lock()
        self._mem: dict[str, tuple[int, float]] = {}

    def hit(self, key: str, limit: int, window_s: int) -> RateResult:
        if self._client is not None:
            try:
                return self._hit_redis(key, limit, window_s)
            except redis.RedisError as exc:
                log.warning("ratelimit.redis_unavailable", error=str(exc))
        return self._hit_memory(key, limit, window_s)

    def reset(self, key: str) -> None:
        with self._lock:
            self._mem.pop(key, None)
        if self._client is not None:
            with contextlib.suppress(redis.RedisError):
                self._client.delete(f"rl:{key}")

    def _hit_redis(self, key: str, limit: int, window_s: int) -> RateResult:
        assert self._client is not None
        rkey = f"rl:{key}"
        pipe = self._client.pipeline()
        pipe.incr(rkey)
        pipe.expire(rkey, window_s, nx=True)
        pipe.ttl(rkey)
        count, _, ttl = pipe.execute()
        count = int(count)
        ttl = int(ttl) if int(ttl) > 0 else window_s
        return RateResult(count <= limit, max(0, limit - count), 0 if count <= limit else ttl)

    def _hit_memory(self, key: str, limit: int, window_s: int) -> RateResult:
        now = time.monotonic()
        with self._lock:
            count, start = self._mem.get(key, (0, now))
            if now - start >= window_s:
                count, start = 0, now
            count += 1
            self._mem[key] = (count, start)
        retry = int(window_s - (now - start)) + 1
        return RateResult(count <= limit, max(0, limit - count), 0 if count <= limit else retry)
