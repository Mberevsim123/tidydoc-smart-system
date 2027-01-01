"""The life of a job, the same for every feature: accept, queue, hand over, expire, delete."""

from __future__ import annotations

import hashlib
import logging
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, ClassVar, Generic, TypeVar

from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.orm import Session

from ..core import audit
from ..core.database import now
from ..core.errors import AppError, Conflict, NotFound, Refused, TooManyRequests
from .models import BUSY, JobRecord, Status
from .queue import Ticket
from .runner import JobRunner
from .storage import FileRef

security = logging.getLogger("tidydoc.security")
TICKET_PATIENCE = timedelta(minutes=5)  # a job still waiting after this gets a new ticket
J = TypeVar("J", bound=JobRecord)


@dataclass(frozen=True)
class JobLimits:
    keep_hours: int
    daily: int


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
    counts: dict[str, int] = field(default_factory=dict)  # for the audit trail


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

    @abstractmethod
    def original_name(self, job: J) -> str:
        """The stored name of the file the user gave us."""

    def explain(self, error: Exception) -> str:
        if isinstance(error, AppError):  # already written for the user
            return error.message
        return self.explained.get(type(error), self.wording.failed)

    # ---- accepting -----------------------------------------------------------------------------

    def check_quota(self, db: Session, user_id: str) -> None:
        mine = select(func.count()).select_from(self.model).where(self.model.user_id == user_id)
        if self._runner.active_for(db, user_id) >= self._runner.active_limit:
            raise TooManyRequests(self.wording.too_many)
        if db.scalar(mine.where(self.model.created_at > now() - timedelta(days=1))) >= self._limits.daily:
            raise TooManyRequests("You have reached today's limit. Please come back tomorrow.", 3600)

    def accept(self, db: Session, job: J, original: bytes) -> J:
        job.expires_at = now() + timedelta(hours=self._limits.keep_hours)
        job.attention_at = now() + TICKET_PATIENCE
        job.fingerprint = hashlib.sha256(original).hexdigest()
        db.add(job)
        db.flush()
        self.files.write(self.ref(job, self.original_name(job)), original)
        audit.record(db, job.user_id, "uploaded", self.kind, job.id)
        db.commit()
        self._enqueue(job)
        return job

    def note(self, db: Session, job: J, action: str) -> None:
        audit.record(db, job.user_id, action, self.kind, job.id)
        db.commit()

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
            .values(
                **changes,
                status=Status.QUEUED,
                error=None,
                revision=job.revision + 1,
                attempts=0,
                attention_at=now() + TICKET_PATIENCE,
            )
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
        return job, self.read(job, file)

    # ---- files ---------------------------------------------------------------------------------

    @staticmethod
    def ref(job: J, name: str) -> FileRef:
        return FileRef(job.user_id, job.id, name, job.sealed)

    def read(self, job: J, name: str) -> bytes:
        return self.files.read(self.ref(job, name))

    def check_original(self, job: J) -> None:
        """Proves that the user's own file is still exactly what they gave us."""
        if job.fingerprint is None:  # accepted before fingerprints existed
            return
        digest = hashlib.sha256()
        for chunk in self.files.chunks(self.ref(job, self.original_name(job))):
            digest.update(chunk)
        if digest.hexdigest() != job.fingerprint:
            security.warning("original changed: kind=%s job=%s", self.kind, job.id)
            raise Refused

    # ---- removing and recovering ---------------------------------------------------------------

    def delete(self, db: Session, user_id: str, job_id: str) -> None:
        mine = (self.model.id == job_id, self.model.user_id == user_id, self.model.expires_at > now())
        if not self._remove_where(db, *mine):
            raise NotFound(self.wording.missing)
        audit.record(db, user_id, "deleted", self.kind, job_id)
        db.commit()

    def delete_all_for(self, db: Session, user_id: str) -> None:
        self._remove_where(db, self.model.user_id == user_id)

    def purge_expired(self) -> int:
        with self._runner.database.session() as db:
            removed = self._remove_where(db, self.model.expires_at <= now())
            db.commit()
            return removed

    def resume(self) -> None:
        self.announce_again(everything=not self._runner.queue.durable)

    def announce_again(self, everything: bool = False) -> int:
        """New tickets for jobs that nobody seems to be looking after. Workers ignore tickets they do not need."""
        model, announced = self.model, 0
        with self._runner.database.session() as db:
            stuck = select(model.id, model.revision, model.attention_at).where(model.status.in_(BUSY))
            if not everything:
                stuck = stuck.where(or_(model.attention_at.is_(None), model.attention_at <= now()))
            for job_id, revision, seen in db.execute(stuck).all():
                # Only if nothing moved meanwhile, so that two servers do not both announce the same job.
                taken = db.execute(
                    update(model)
                    .where(model.id == job_id, model.revision == revision, model.attention_at == seen)
                    .values(status=Status.QUEUED, attention_at=now() + TICKET_PATIENCE)
                )
                db.commit()
                if taken.rowcount == 1:
                    self._runner.queue.put(Ticket(self.kind, job_id, revision))
                    announced += 1
        return announced

    def _remove_where(self, db: Session, *conditions: ColumnElement[bool]) -> int:
        """Looks at ids only, so that one unreadable row can never stop other people's data from being deleted."""
        ids = db.scalars(select(self.model.id).where(*conditions)).all()
        for job_id in ids:
            self.files.delete(job_id)
            db.execute(delete(self.model).where(self.model.id == job_id))
        return len(ids)
