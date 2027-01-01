from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..core.config import Settings
from ..core.database import Database, now
from ..core.errors import AppError, Conflict, NotFound, TooManyRequests
from ..engine.integrity import TextChangedError
from ..engine.pipeline import DocumentFormatter, DocumentTooLong
from ..engine.renderer import RenderError
from ..spec.interpreter import Interpreter
from ..spec.models import FormatSpec, Interpretation
from .models import DocumentJob, Status
from .storage import FileStorage
from .validation import check_upload

log = logging.getLogger("tidydoc.documents")
MAX_ACTIVE = 3
EXPLAINED = {
    DocumentTooLong: "This document is too long to format in one go. Split it into parts and try again.",
    TextChangedError: "We stopped because formatting would have changed some of your words. Nothing was lost; please "
                      "send us this document so we can fix it.",
    RenderError: "This document could not be laid out. Open it in Word, save it again as .docx, and retry.",
}  # fmt: skip


class DocumentService:
    """Owns the life of a document: accept, format in the background, hand over, delete."""

    def __init__(self, settings: Settings, database: Database, storage: FileStorage, formatter: DocumentFormatter,
                 interpreter: Interpreter) -> None:  # fmt: skip
        self._settings = settings
        self._database = database
        self._storage = storage
        self._formatter = formatter
        self.interpreter = interpreter
        self._pool = ThreadPoolExecutor(settings.workers, thread_name_prefix="formatter")

    # ---- requests ------------------------------------------------------------------------------

    def submit(self, db: Session, user_id: str, name: str, extension: str, content: bytes,
               instructions: str) -> DocumentJob:  # fmt: skip
        self._check_quota(db, user_id)
        content = check_upload(content, extension)
        reading = self._interpret(instructions)
        job = DocumentJob(
            user_id=user_id, name=name, extension=extension, instructions=instructions,
            expires_at=now() + timedelta(hours=self._settings.keep_files_hours), **self._reading(reading),
        )  # fmt: skip
        db.add(job)
        db.flush()
        self._storage.write(job.id, f"source{extension}", content)
        db.commit()
        self._pool.submit(self._run, job.id, job.revision)
        return job

    def refine(self, db: Session, user_id: str, document_id: str, instructions: str) -> DocumentJob:
        """Applies a correction on top of the current settings, starting again from the original file."""
        job = self.get(db, user_id, document_id)
        if job.status in (Status.QUEUED, Status.WORKING):
            raise Conflict("Please wait until the current formatting has finished.")
        reading = self._interpret(instructions, FormatSpec.model_validate(job.spec))
        # Claimed in one statement: of two corrections sent at the same moment, only one may win.
        claimed = db.execute(
            update(DocumentJob)
            .where(DocumentJob.id == job.id, DocumentJob.revision == job.revision)
            .values(instructions=f"{job.instructions}\n{instructions}"[-8000:], status=Status.QUEUED, error=None,
                    revision=job.revision + 1, **self._reading(reading))
        )  # fmt: skip
        db.commit()
        if claimed.rowcount != 1:
            raise Conflict("Please wait until the current formatting has finished.")
        db.refresh(job)
        self._pool.submit(self._run, job.id, job.revision)
        return job

    def get(self, db: Session, user_id: str, document_id: str) -> DocumentJob:
        """Somebody else's document looks exactly like one that does not exist."""
        job = db.scalar(
            select(DocumentJob).where(DocumentJob.id == document_id, DocumentJob.user_id == user_id)
        )
        if job is None or job.expires_at <= now():
            raise NotFound("That document is no longer available.")
        return job

    def list(self, db: Session, user_id: str) -> list[DocumentJob]:
        query = select(DocumentJob).where(DocumentJob.user_id == user_id, DocumentJob.expires_at > now())
        return list(db.scalars(query.order_by(DocumentJob.created_at.desc()).limit(50)))

    def result(self, db: Session, user_id: str, document_id: str, kind: str) -> tuple[DocumentJob, bytes]:
        job = self.get(db, user_id, document_id)
        if job.status != Status.READY:
            raise Conflict("This document is not ready yet.")
        return job, self._storage.read(job.id, f"result.{kind}")

    def delete(self, db: Session, user_id: str, document_id: str) -> None:
        job = self.get(db, user_id, document_id)
        self._remove(db, job)
        db.commit()

    def delete_all_for(self, db: Session, user_id: str) -> None:
        for job in db.scalars(select(DocumentJob).where(DocumentJob.user_id == user_id)):
            self._remove(db, job)
        db.flush()

    def _remove(self, db: Session, job: DocumentJob) -> None:
        self._storage.delete(job.id)
        db.delete(job)

    def _interpret(self, instructions: str, base: FormatSpec | None = None) -> Interpretation:
        reading = self.interpreter.interpret(instructions, base)
        if not reading.understood:
            raise AppError("We could not find a formatting instruction in that. Try something like: "
                           "“Times New Roman 12, double spacing, headings bold”.")  # fmt: skip
        return reading

    @staticmethod
    def _reading(reading: Interpretation) -> dict:
        return {"spec": reading.spec.model_dump(mode="json"), "understood": reading.understood,
                "not_understood": reading.not_understood}  # fmt: skip

    def _check_quota(self, db: Session, user_id: str) -> None:
        mine = select(func.count()).select_from(DocumentJob).where(DocumentJob.user_id == user_id)
        if db.scalar(mine.where(DocumentJob.status.in_((Status.QUEUED, Status.WORKING)))) >= MAX_ACTIVE:
            raise TooManyRequests(
                "You already have documents being formatted. Please wait for them to finish."
            )
        if (
            db.scalar(mine.where(DocumentJob.created_at > now() - timedelta(days=1)))
            >= self._settings.daily_documents
        ):
            raise TooManyRequests("You have reached today's limit. Please come back tomorrow.")

    # ---- background work -----------------------------------------------------------------------

    def _run(self, document_id: str, revision: int) -> None:
        with self._database.session() as db:
            job = db.get(DocumentJob, document_id)
            if job is None or job.revision != revision:
                return
            job.status = Status.WORKING
            db.commit()
            try:
                source = self._storage.read(job.id, f"source{job.extension}")
                result = self._formatter.format(source, job.extension, FormatSpec.model_validate(job.spec))
                db.refresh(job)
                self._storage.write(job.id, "result.docx", result.docx)
                self._storage.write(job.id, "result.pdf", result.pdf)
                job.report, job.status = asdict(result.report), Status.READY
                db.commit()
            except Exception as error:  # a worker must never die silently
                db.rollback()
                # Log the kind of failure, never the document's text.
                log.error("document %s failed: %s", document_id, type(error).__name__, exc_info=(
                    None if isinstance(error, TextChangedError) else error))  # fmt: skip
                job = db.get(DocumentJob, document_id, populate_existing=True)
                if job is None:  # deleted by its owner while we worked
                    self._storage.delete(document_id)
                    return
                job.status = Status.FAILED
                job.error = EXPLAINED.get(type(error), "Something in this document could not be processed. Open it in "
                                          "Word, save it again as .docx, and retry.")  # fmt: skip
                db.commit()

    def resume(self) -> None:
        """Restarts work that was interrupted when the server last stopped."""
        with self._database.session() as db:
            for job in db.scalars(
                select(DocumentJob).where(DocumentJob.status.in_((Status.QUEUED, Status.WORKING)))
            ):
                self._pool.submit(self._run, job.id, job.revision)

    def purge_expired(self) -> int:
        with self._database.session() as db:
            expired = list(db.scalars(select(DocumentJob).where(DocumentJob.expires_at <= now())))
            for job in expired:
                self._remove(db, job)
            db.commit()
            return len(expired)

    def close(self) -> None:
        self._pool.shutdown(wait=True, cancel_futures=True)
