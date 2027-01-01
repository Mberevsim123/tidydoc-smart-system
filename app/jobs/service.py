"""The life of a job, the same for every feature: accept, queue, hand over, expire, delete."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, ClassVar, Generic, TypeVar

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..core.database import now
from ..core.errors import Conflict, NotFound, TooManyRequests
from .models import BUSY, JobRecord, Status
from .queue import Ticket
from .runner import JobRunner

J = TypeVar("J", bound=JobRecord)


@dataclass(frozen=True)
class JobLimits:
    keep_hours: int
    daily: int
    active: int = 3


@dataclass(frozen=True)
class Wording:
    """What the user reads, in the words of the feature."""

    missing: str
    busy: str
    too_many: str
    failed: str
    not_ready: str = "This is not ready yet."


@dataclass(frozen=True)
class JobResult:
    files: dict[str, bytes] = field(default_factory=dict)
    values: dict[str, Any] = field(default_factory=dict)  # columns of the feature's own table


class JobService(ABC, Generic[J]):
    """A feature extends this with how to accept a request and how to do the work."""

    kind: ClassVar[str]
    model: ClassVar[type[JobRecord]]
    wording: ClassVar[Wording]
    explained: ClassVar[Mapping[type[Exception], str]] = {}

    def __init__(self, runner: JobRunner, limits: JobLimits) -> None:
        self.files = runner.files
        self._runner = runner
        self._limits = limits
        runner.register(self)

    @abstractmethod
    def work(self, job: J) -> JobResult:
        """Runs in the background. Returns what to keep; must not change the job itself."""

    def explain(self, error: Exception) -> str:
        return self.explained.get(type(error), self.wording.failed)

    # ---- accepting -----------------------------------------------------------------------------

    def check_quota(self, db: Session, user_id: str) -> None:
        mine = select(func.count()).select_from(self.model).where(self.model.user_id == user_id)
        if db.scalar(mine.where(self.model.status.in_(BUSY))) >= self._limits.active:
            raise TooManyRequests(self.wording.too_many)
        if db.scalar(mine.where(self.model.created_at > now() - timedelta(days=1))) >= self._limits.daily:
            raise TooManyRequests("You have reached today's limit. Please come back tomorrow.")

    def accept(self, db: Session, job: J, files: dict[str, bytes]) -> J:
        job.expires_at = now() + timedelta(hours=self._limits.keep_hours)
        db.add(job)
        db.flush()
        for name, content in files.items():
            self.files.write(job.id, name, content)
        db.commit()
        self._enqueue(job)
        return job

    def check_idle(self, job: J) -> None:
        if job.status in BUSY:
            raise Conflict(self.wording.busy)

    def restart(self, db: Session, job: J, changes: dict[str, Any]) -> J:
        """Runs a finished job again with some columns changed."""
        self.check_idle(job)
        # Claimed in one statement: of two requests sent at the same moment, only one may win.
        claimed = db.execute(
            update(self.model)
            .where(self.model.id == job.id, self.model.revision == job.revision)
            .values(**changes, status=Status.QUEUED, error=None, revision=job.revision + 1)
        )
        db.commit()
        if claimed.rowcount != 1:
            raise Conflict(self.wording.busy)
        db.refresh(job)
        self._enqueue(job)
        return job

    def _enqueue(self, job: J) -> None:
        self._runner.queue.put(Ticket(self.kind, job.id, job.revision))

    # ---- handing over --------------------------------------------------------------------------

    def get(self, db: Session, user_id: str, job_id: str) -> J:
        """Somebody else's job looks exactly like one that does not exist."""
        job = db.scalar(select(self.model).where(self.model.id == job_id, self.model.user_id == user_id))
        if job is None or job.expires_at <= now():
            raise NotFound(self.wording.missing)
        return job

    def list(self, db: Session, user_id: str) -> list[J]:
        query = select(self.model).where(self.model.user_id == user_id, self.model.expires_at > now())
        return list(db.scalars(query.order_by(self.model.created_at.desc()).limit(50)))

    def result(self, db: Session, user_id: str, job_id: str, file: str) -> tuple[J, bytes]:
        job = self.get(db, user_id, job_id)
        if job.status != Status.READY:
            raise Conflict(self.wording.not_ready)
        return job, self.files.read(job.id, file)

    # ---- removing and recovering ---------------------------------------------------------------

    def delete(self, db: Session, user_id: str, job_id: str) -> None:
        self._remove(db, self.get(db, user_id, job_id))
        db.commit()

    def delete_all_for(self, db: Session, user_id: str) -> None:
        for job in db.scalars(select(self.model).where(self.model.user_id == user_id)):
            self._remove(db, job)
        db.flush()

    def purge_expired(self) -> int:
        with self._runner.database.session() as db:
            expired = db.scalars(select(self.model).where(self.model.expires_at <= now())).all()
            for job in expired:
                self._remove(db, job)
            db.commit()
            return len(expired)

    def resume(self) -> None:
        with self._runner.database.session() as db:
            for job in db.scalars(select(self.model).where(self.model.status.in_(BUSY))):
                self._enqueue(job)

    def _remove(self, db: Session, job: J) -> None:
        self.files.delete(job.id)
        db.delete(job)
