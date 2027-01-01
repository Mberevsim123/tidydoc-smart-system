from __future__ import annotations

import contextlib
import hashlib
import hmac
import logging
import math
import secrets
import threading
import time
from collections import defaultdict, deque
from typing import Protocol

from redis import Redis
from redis.exceptions import RedisError

from .config import Settings
from .errors import TooManyRequests, TryAgainShortly

log = logging.getLogger("tidydoc")


class RateLimiter(Protocol):
    def hit(self, key: str, limit: int, seconds: int) -> None:
        """Counts one attempt, or raises TooManyRequests."""

    def reset(self, key: str) -> None: ...


def _refuse(wait: float) -> TooManyRequests:
    minutes = max(1, round(wait / 60))
    return TooManyRequests(f"Too many attempts. Please try again in about {minutes} min.", math.ceil(wait))


class MemoryRateLimiter:
    """Sliding window for a single server process."""

    def __init__(self) -> None:
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, seconds: int) -> None:
        moment = time.monotonic()
        with self._lock:
            if len(self._events) > 50_000:
                recent = {k: v for k, v in self._events.items() if v and v[-1] > moment - 3600}
                self._events = defaultdict(deque, recent)
            events = self._events[key]
            while events and events[0] <= moment - seconds:
                events.popleft()
            if len(events) >= limit:
                raise _refuse(events[0] + seconds - moment)
            events.append(moment)

    def reset(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)


class RedisRateLimiter:
    """The same sliding window, shared by every server process.

    The script runs as one step inside Redis, so two servers can never both take the last place. Keys are hashed with
    a secret because they contain email and network addresses.
    """

    _SCRIPT = """
    local time = redis.call('TIME')
    local now = time[1] * 1000 + math.floor(time[2] / 1000)
    local window = tonumber(ARGV[2])
    redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
    if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[1]) then
        return math.max(1, redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')[2] + window - now)
    end
    redis.call('ZADD', KEYS[1], now, ARGV[3])
    redis.call('PEXPIRE', KEYS[1], window)
    return 0
    """

    def __init__(self, redis: Redis, secret: bytes) -> None:
        self._redis = redis
        self._secret = secret
        self._count = redis.register_script(self._SCRIPT)

    def hit(self, key: str, limit: int, seconds: int) -> None:
        try:
            wait = self._count(keys=[self._name(key)], args=[limit, seconds * 1000, secrets.token_hex(8)])
        except RedisError as error:
            log.warning("rate limits unavailable: %s", type(error).__name__)
            raise TryAgainShortly from None
        if wait:
            raise _refuse(wait / 1000)

    def reset(self, key: str) -> None:
        with contextlib.suppress(RedisError):  # the count simply runs out by itself
            self._redis.delete(self._name(key))

    def _name(self, key: str) -> str:
        return "limit:" + hmac.new(self._secret, key.encode(), hashlib.sha256).hexdigest()


class RequestLimits:
    """How often one person, and one network address, may do each costly thing in an hour.

    Addresses get more room because a whole office, or many phones of one network, can share one.
    """

    def __init__(self, limiter: RateLimiter, settings: Settings) -> None:
        self._limiter = limiter
        self._limits = {
            "upload": (settings.uploads_per_hour, settings.uploads_per_hour_address),
            "correction": (settings.corrections_per_hour, settings.corrections_per_hour_address),
            "cleaning": (settings.cleanings_per_hour, settings.cleanings_per_hour_address),
            "check": (settings.checks_per_hour, settings.checks_per_hour_address),
            "letter": (settings.letters_per_hour, settings.letters_per_hour_address),
            "download": (settings.downloads_per_hour, settings.downloads_per_hour_address),
        }

    def check(self, action: str, user_id: str, address: str) -> None:
        per_user, per_address = self._limits[action]
        self._limiter.hit(f"{action}:user:{user_id}", per_user, 3600)
        self._limiter.hit(f"{action}:address:{address}", per_address, 3600)

    def check_if_possible(self, action: str, user_id: str, address: str) -> None:
        """For harmless actions: people still get their finished files while the counter is down."""
        with contextlib.suppress(TryAgainShortly):
            self.check(action, user_id, address)
