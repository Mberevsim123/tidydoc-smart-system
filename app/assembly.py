"""Builds the parts and fits them together, for the web server and the worker alike."""

from __future__ import annotations

from dataclasses import dataclass

import httpx
from redis import Redis

from .core.cache import Cache, MemoryCache, RedisCache
from .core.config import Settings
from .core.crypto import FileCipher, TextCipher, derive_secret
from .core.database import Database
from .core.keys import load_keys
from .core.rate_limit import MemoryRateLimiter, RateLimiter, RedisRateLimiter
from .core.redis_client import connect
from .data.service import CleaningService
from .documents.cached_reading import CachedInterpreter
from .documents.service import DocumentService
from .engine.pipeline import DocumentFormatter
from .engine.renderer import Renderer
from .jobs.queue import ThreadQueue
from .jobs.redis_queue import RedisQueue
from .jobs.runner import JobRunner
from .jobs.service import JobLimits
from .jobs.storage import FileStorage
from .letters.service import LetterService
from .spec.assisted import AssistedInterpreter
from .spec.interpreter import Interpreter, RuleInterpreter


@dataclass
class Services:
    database: Database
    redis: Redis | None
    limiter: RateLimiter
    jobs: JobRunner
    documents: DocumentService
    cleanings: CleaningService
    letters: LetterService
    rules: RuleInterpreter


def assemble(settings: Settings) -> Services:
    keys = load_keys(settings)  # stops us here if production has no proper key
    redis = connect(settings)  # or no proper Redis
    texts = TextCipher(keys)
    secret = derive_secret(keys, b"names")
    database = Database(settings.database_url, texts)
    files = FileStorage(settings.storage_dir, FileCipher(keys))
    limiter: RateLimiter = RedisRateLimiter(redis, secret) if redis else MemoryRateLimiter()
    cache: Cache = RedisCache(redis, texts) if redis else MemoryCache()
    jobs = JobRunner(
        database, files,
        lambda run: RedisQueue(redis, settings.job_timeout) if redis else ThreadQueue(run, settings.workers),
        active_limit=settings.active_jobs,
    )  # fmt: skip
    rules = RuleInterpreter()
    documents = DocumentService(
        jobs, JobLimits(keep_hours=settings.keep_files_hours, daily=settings.daily_documents),
        DocumentFormatter(Renderer(settings.render_timeout)), _interpreter(settings, rules, cache, secret),
    )  # fmt: skip
    cleanings = CleaningService(
        jobs, JobLimits(keep_hours=settings.keep_files_hours, daily=settings.daily_cleanings)
    )
    letters = LetterService(
        jobs, JobLimits(keep_hours=settings.keep_files_hours, daily=settings.daily_letters),
        Renderer(settings.render_timeout),
    )  # fmt: skip
    return Services(database, redis, limiter, jobs, documents, cleanings, letters, rules)


def _interpreter(settings: Settings, rules: RuleInterpreter, cache: Cache, secret: bytes) -> Interpreter:
    key = settings.ai_api_key.get_secret_value()
    if not (settings.ai_base_url and settings.ai_model and key):
        return rules
    client = httpx.Client(base_url=settings.ai_base_url.rstrip("/") + "/", timeout=20,
                          headers={"Authorization": f"Bearer {key}"})  # fmt: skip
    return CachedInterpreter(rules, AssistedInterpreter(rules, client, settings.ai_model), cache, secret)
