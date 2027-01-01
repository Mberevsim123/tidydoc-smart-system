"""Runs jobs in the background and looks after them across all features."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from ..core.database import Database
from ..core.logs import describe
from .models import Status
from .queue import JobQueue, Ticket
from .storage import FileStorage

if TYPE_CHECKING:
    from .service import JobService

log = logging.getLogger("tidydoc.jobs")


class JobRunner:
    """Knows every feature by its kind, and nothing about what the features do."""

    def __init__(self, database: Database, files: FileStorage,
                 make_queue: Callable[[Callable[[Ticket], None]], JobQueue]) -> None:  # fmt: skip
        self.database = database
        self.files = files
        self.queue = make_queue(self.run)
        self._services: dict[str, JobService] = {}

    def register(self, service: JobService) -> None:
        if service.kind in self._services:
            raise ValueError(f"two features are called {service.kind!r}")
        self._services[service.kind] = service

    def run(self, ticket: Ticket) -> None:
        service = self._services[ticket.kind]
        with self.database.session() as db:
            job = db.get(service.model, ticket.job_id)
            if job is None or job.revision != ticket.revision:
                return
            job.status = Status.WORKING
            db.commit()
            try:
                result = service.work(job)
                service.check_original(job)
                db.refresh(job)  # fails if the owner deleted the job meanwhile
                for name, content in result.files.items():
                    self.files.write(service.ref(job, name), content)
                for column, value in result.values.items():
                    setattr(job, column, value)
                job.status = Status.READY
                db.commit()
            except Exception as error:  # a worker must never die silently
                db.rollback()
                self._fail(db, service, ticket, error)

    def _fail(self, db: Session, service: JobService, ticket: Ticket, error: Exception) -> None:
        job = db.get(service.model, ticket.job_id, populate_existing=True)
        if job is None:  # deleted by its owner while we worked
            self.files.delete(ticket.job_id)
            return
        log.error("%s job %s failed: %s", ticket.kind, ticket.job_id, describe(error))
        job.status = Status.FAILED
        job.error = service.explain(error)
        db.commit()

    # ---- all features at once ------------------------------------------------------------------

    def resume(self) -> None:
        """Restarts work that was interrupted when the server last stopped."""
        for service in self._services.values():
            service.resume()

    def purge_expired(self) -> int:
        return sum(service.purge_expired() for service in self._services.values())

    def delete_all_for(self, db: Session, user_id: str) -> None:
        for service in self._services.values():
            service.delete_all_for(db, user_id)

    def close(self) -> None:
        self.queue.close()
