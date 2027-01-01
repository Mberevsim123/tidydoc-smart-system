"""One place that decides how we may talk to Redis."""

from __future__ import annotations

from urllib.parse import urlsplit

from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from .config import Settings, SettingsProblem

MIN_PASSWORD = 16


def check_redis_settings(settings: Settings) -> None:
    """Production needs Redis, a real password, and encryption as soon as the traffic leaves this machine."""
    if not settings.production:
        return
    url = urlsplit(settings.redis_url.get_secret_value())
    if url.scheme not in ("redis", "rediss") or not url.hostname:
        raise SettingsProblem(
            "TIDYDOC_REDIS_URL is required in production, such as redis://:password@redis:6379/0"
        )
    if len(url.password or "") < MIN_PASSWORD:
        raise SettingsProblem(
            f"The Redis password in TIDYDOC_REDIS_URL needs at least {MIN_PASSWORD} characters."
        )
    # A name without dots is a neighbour on a private container network.
    near = url.hostname in ("localhost", "127.0.0.1", "::1") or not set(url.hostname) & {".", ":"}
    if url.scheme == "redis" and not near:
        raise SettingsProblem("Redis on another machine must be reached with rediss:// (encrypted).")


def connect(settings: Settings, patient: bool = False) -> Redis | None:
    """None when no Redis is set up. Requests give up quickly; a worker (``patient``) may wait for work."""
    check_redis_settings(settings)
    url = settings.redis_url.get_secret_value()
    if not url:
        return None
    if patient:
        return Redis.from_url(url)
    return Redis.from_url(url, socket_connect_timeout=1, socket_timeout=2, retry=Retry(NoBackoff(), 1))
