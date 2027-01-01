"""Where waiting work stands in line. A ticket holds ids only, never a file or anything a user typed."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Ticket:
    kind: str
    job_id: str
    revision: int


class JobQueue(Protocol):
    durable: bool  # do waiting tickets survive a restart of the server?

    def put(self, ticket: Ticket) -> None: ...

    def close(self) -> None: ...


class ThreadQueue:
    """Runs jobs inside the server process. Enough for one process."""

    durable = False

    def __init__(self, run: Callable[[Ticket], None], workers: int) -> None:
        self._run = run
        self._pool = ThreadPoolExecutor(workers, thread_name_prefix="jobs")

    def put(self, ticket: Ticket) -> None:
        self._pool.submit(self._run, ticket)

    def close(self) -> None:
        self._pool.shutdown(wait=True, cancel_futures=True)
