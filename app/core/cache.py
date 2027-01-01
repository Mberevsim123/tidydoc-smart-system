"""Remembers results that are slow to make and safe to lose. Without a cache everything still works, only slower."""

from __future__ import annotations

import contextlib
import threading
import time
from collections import OrderedDict
from typing import Protocol

from redis import Redis
from redis.exceptions import RedisError

from .crypto import SealBroken, TextCipher


class Cache(Protocol):
    def get(self, key: str) -> str | None: ...

    def set(self, key: str, value: str, seconds: int) -> None: ...

    def delete(self, key: str) -> None: ...


class MemoryCache:
    def __init__(self, size: int = 500) -> None:
        self._size = size
        self._entries: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> str | None:
        with self._lock:
            until, value = self._entries.get(key, (0.0, ""))
            return value if until > time.monotonic() else None

    def set(self, key: str, value: str, seconds: int) -> None:
        with self._lock:
            self._entries.pop(key, None)
            self._entries[key] = (time.monotonic() + seconds, value)
            while len(self._entries) > self._size:
                self._entries.popitem(last=False)

    def delete(self, key: str) -> None:
        with self._lock:
            self._entries.pop(key, None)


class RedisCache:
    """Values are encrypted and tied to their key, so Redis never holds anything readable."""

    def __init__(self, redis: Redis, texts: TextCipher) -> None:
        self._redis = redis
        self._texts = texts

    def get(self, key: str) -> str | None:
        try:
            token = self._redis.get(f"cache:{key}")
            return self._texts.open(token.decode(), f"cache:{key}") if token else None
        except (RedisError, SealBroken, UnicodeDecodeError):
            return None

    def set(self, key: str, value: str, seconds: int) -> None:
        with contextlib.suppress(RedisError):
            self._redis.set(f"cache:{key}", self._texts.seal(value, f"cache:{key}"), ex=seconds)

    def delete(self, key: str) -> None:
        with contextlib.suppress(RedisError):
            self._redis.delete(f"cache:{key}")
