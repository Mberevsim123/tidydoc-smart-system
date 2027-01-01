"""Runs jobs in the background and looks after them across all features.

The database is the record of truth. A ticket only says "have a look at this job": it may arrive twice, late or never.
``attention_at`` is when somebody should look again: a worker keeps moving it forward while it is alive.
"""

from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from ..core import audit
from ..core.database import Database, now
from ..core.logs import describe
from .models import BUSY, JobRecord, Status
from .queue import JobQueue, Ticket
from .storage import FileStorage

if TYPE_CHECKING:
    from .service import JobService

log = logging.getLogger("tidydoc.jobs")
LEASE = timedelta(seconds=60)  # a worker silent for this long is considered dead
MAX_ATTEMPTS = 3
GAVE_UP = "This was more than the server could handle. Please try again with a smaller file."


class JobRunner:
    """Knows every feature by its kind, and nothing about what the features do."""

    def __init__(self, database: Database, files: FileStorage,
                 make_queue: Callable[[Callable[[Ticket], None]], JobQueue], active_limit: int = 3) -> None:  # fmt: skip
        self.database = database
        self.files = files
        self.active_limit = active_limit
        self.queue = make_queue(self.run)
        self._services: dict[str, JobService] = {}

    def register(self, service: JobService) -> None:
        if service.kind in self._services:
            raise ValueError(f"two features are called {service.kind!r}")
        self._services[service.kind] = service

    # ---- one job -------------------------------------------------------------------------------

    def run(self, ticket: Ticket) -> None:
        service = self._services[ticket.kind]
        with self.database.session() as db:
            job = self._claim(db, service.model, ticket)
            if job is None:  # somebody else has it, or it changed, finished or was deleted
                return
            attempt = job.attempts
            if attempt > MAX_ATTEMPTS:
                log.error("%s job %s gave up after %s attempts", ticket.kind, job.id, MAX_ATTEMPTS)
                self._finish(db, service, job, attempt, {"status": Status.FAILED, "error": GAVE_UP})
                return
            try:
                with self._sign_of_life(service.model, job.id, attempt):
                    result = service.work(job)
                    service.check_original(job)
                if not self._is_mine(db, service.model, job.id, attempt):
                    return
                for name, content in result.files.items():
                    self.files.write(service.ref(job, name), content)
                outcome = {**result.values, "status": Status.READY}
                counts = result.counts
            except Exception as error:  # a worker must never die silently
                db.rollback()
                log.error("%s job %s failed: %s", ticket.kind, job.id, describe(error))
                outcome = {"status": Status.FAILED, "error": service.explain(error)}
                counts = {}
            self._finish(db, service, job, attempt, outcome, counts)

    @staticmethod
    def _claim(db: Session, model: type[JobRecord], ticket: Ticket) -> JobRecord | None:
        """One statement, so that of two workers holding the same ticket only one can win."""
        abandoned = and_(model.status == Status.WORKING,
                         or_(model.attention_at.is_(None), model.attention_at <= now()))  # fmt: skip
        claimed = db.execute(
            update(model)
            .where(model.id == ticket.job_id, model.revision == ticket.revision,
                   or_(model.status == Status.QUEUED, abandoned))
            .values(status=Status.WORKING, attempts=model.attempts + 1, attention_at=now() + LEASE)
        )  # fmt: skip
        job = db.get(model, ticket.job_id, populate_existing=True) if claimed.rowcount == 1 else None
        db.commit()
        return job

    @contextlib.contextmanager
    def _sign_of_life(self, model: type[JobRecord], job_id: str, attempt: int) -> Iterator[None]:
        done = threading.Event()

        def beat() -> None:
            while not done.wait(LEASE.total_seconds() / 4):
                try:
                    with self.database.session() as db:
                        db.execute(update(model).where(model.id == job_id, model.attempts == attempt)
                                   .values(attention_at=now() + LEASE))  # fmt: skip
                        db.commit()
                except Exception as error:
                    log.warning("job %s could not report: %s", job_id, describe(error))

        thread = threading.Thread(target=beat, name=f"sign-of-life-{job_id[:8]}", daemon=True)
        thread.start()
        try:
            yield
        finally:
            done.set()
            thread.join()

    def _is_mine(self, db: Session, model: type[JobRecord], job_id: str, attempt: int) -> bool:
        """False if the owner deleted the job, or another worker took over because we seemed dead."""
        current = db.scalar(select(model.attempts).where(model.id == job_id))
        db.commit()
        if current is None:
            self.files.delete(job_id)
        return current == attempt

    def _finish(self, db: Session, service: JobService, job: JobRecord, attempt: int, values: dict[str, Any],
                counts: dict[str, int] | None = None) -> None:  # fmt: skip
        model = service.model
        done = db.execute(update(model).where(model.id == job.id, model.attempts == attempt)
                          .values(**values, attention_at=None))  # fmt: skip
        if done.rowcount == 1:
            audit.record(db, job.user_id, values["status"], service.kind, job.id, counts)
        db.commit()
        self._is_mine(
            db, model, job.id, attempt
        )  # deleted at the last moment: remove what we have just written

    # ---- all features at once ------------------------------------------------------------------

    def active_for(self, db: Session, user_id: str) -> int:
        """Jobs of one person that are waiting or running, whatever the feature."""
        return sum(
            db.scalar(select(func.count()).select_from(service.model)
                      .where(service.model.user_id == user_id, service.model.status.in_(BUSY)))
            for service in self._services.values()
        )  # fmt: skip

    def resume(self) -> None:
        """When the server starts. Tickets kept in memory died with the last process, so all are written again."""
        for service in self._services.values():
            service.resume()

    def recover(self) -> int:
        """Every few seconds: announces jobs again whose ticket was lost or whose worker died."""
        return sum(service.announce_again() for service in self._services.values())

    def purge_expired(self) -> int:
        return sum(service.purge_expired() for service in self._services.values())

    def delete_all_for(self, db: Session, user_id: str) -> None:
        for service in self._services.values():
            service.delete_all_for(db, user_id)

    def close(self) -> None:
        self.queue.close()
