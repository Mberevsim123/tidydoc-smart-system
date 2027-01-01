from __future__ import annotations

import json
import re

from pydantic import ValidationError
from sqlalchemy.orm import Session

from ..core.errors import AppError, Conflict
from ..engine.renderer import Renderer, RenderError
from ..jobs.runner import JobRunner
from ..jobs.service import JobLimits, JobResult, JobService, Wording
from .engine.composer import LetterComposer, WordsChanged
from .engine.letterhead import BadLetterhead
from .engine.template import LetterTemplate, Look, templates
from .letterheads import LetterheadStore
from .models import LetterJob

MAX_MESSAGE = 50_000
MAX_LINES = 1_500  # each one becomes a paragraph, which costs far more than its characters


class LetterService(JobService[LetterJob]):
    """Lays out letters. The layout itself is made in ``engine``."""

    kind = "letter"
    model = LetterJob
    wording = Wording(
        missing="That letter is no longer available.",
        busy="Please wait until the letter has been laid out.",
        too_many="You already have files being worked on. Please wait for them to finish.",
        failed="This letter could not be laid out. Please check the text and try again.",
        not_ready="This letter is not ready yet.",
    )
    explained = {
        WordsChanged: "We stopped because some of your words would have been lost. Please try again with simpler text.",
        RenderError: "This letter could not be laid out. If you use your own Word letterhead, open it in Word, "
                     "save it again as .docx and upload it once more.",
    }  # fmt: skip

    def __init__(self, runner: JobRunner, limits: JobLimits, renderer: Renderer) -> None:
        super().__init__(runner, limits)
        self.letterheads = LetterheadStore(runner.files)
        self._renderer = renderer
        self._composer = LetterComposer()

    def submit(self, db: Session, user_id: str, key: str, fields: dict[str, str], look: dict,
               letterhead_id: str | None) -> LetterJob:  # fmt: skip
        self.check_quota(db, user_id)
        columns = self._columns(db, user_id, key, fields, look, letterhead_id)
        job = LetterJob(user_id=user_id, **columns)
        return self.accept(db, job, json.dumps(columns["details"], ensure_ascii=False).encode())

    def change(self, db: Session, user_id: str, letter_id: str, revision: int, key: str, fields: dict[str, str],
               look: dict, letterhead_id: str | None) -> LetterJob:  # fmt: skip
        job = self.get(db, user_id, letter_id)
        self.check_idle(job)
        if job.revision != revision:
            raise Conflict(
                "This letter changed meanwhile, perhaps on another device. Reload the page and try again."
            )
        return self.restart(db, job, self._columns(db, user_id, key, fields, look, letterhead_id))

    def original_name(self, job: LetterJob) -> str:
        return "source.json"  # the words as first sent; later corrections are in the database

    def work(self, job: LetterJob) -> JobResult:
        details, head = job.details, None
        if details["letterhead"]:
            with self._runner.database.session() as db:
                head = self.letterheads.load(db, job.user_id, details["letterhead"])
        try:
            made = self._composer.compose(
                templates()[job.template], details["fields"], Look(**details["look"]), head
            )
        except BadLetterhead as error:
            raise AppError(str(error)) from error
        pdf = self._renderer.to_pdf(made.docx)
        report = {"pages": self._renderer.page_count(pdf), "blanks": made.blanks, "close": made.close}
        return JobResult(files={"result.docx": made.docx, "result.pdf": pdf}, values={"report": report},
                         counts={"blanks": len(made.blanks)})  # fmt: skip

    def delete_all_for(self, db: Session, user_id: str) -> None:
        super().delete_all_for(db, user_id)
        self.letterheads.delete_all_for(db, user_id)

    def _columns(self, db: Session, user_id: str, key: str, fields: dict[str, str], look: dict,
                 letterhead_id: str | None) -> dict:  # fmt: skip
        template = templates().get(key)
        if template is None:
            raise AppError("We do not know that kind of letter.")
        _check_fields(template, fields)
        if letterhead_id and template.letterhead != "none":
            self.letterheads.get(db, user_id, letterhead_id)
        elif template.letterhead == "required":
            raise AppError("Please choose or add your letterhead first.")
        else:
            letterhead_id = None
        try:
            chosen = Look.model_validate(template.look.model_dump() | look)
        except ValidationError as error:
            raise AppError("Some of the layout choices are not possible.") from error
        kept = {k: v for k, v in fields.items() if v.strip()}
        return {"template": key, "name": _name(template, kept),
                "details": {"fields": kept, "look": chosen.model_dump(), "letterhead": letterhead_id}}  # fmt: skip


def _check_fields(template: LetterTemplate, fields: dict[str, str]) -> None:
    known = {f.key: f for f in template.fields}
    if fields.keys() - known.keys():
        raise AppError("Some of the information sent does not belong to this kind of letter.")
    if not any(text.strip() for text in fields.values()):
        raise AppError("Please write something first.")
    if len(fields.get("body", "").splitlines()) > MAX_LINES:
        raise AppError(f"Your message has too many lines. It can have up to {MAX_LINES:,}.")
    for key, text in fields.items():
        most = MAX_MESSAGE if key == "body" else 300 * known[key].lines
        if len(text) > most:
            raise AppError(f"“{known[key].label}” is too long. It can have up to {most:,} characters.")


def _name(template: LetterTemplate, fields: dict[str, str]) -> str:
    subject = re.sub(r"[\x00-\x1f\x7f/\\:*?\"<>|]+", " ", fields.get("subject", ""))
    return " - ".join(part for part in (template.title, " ".join(subject.split())[:80]) if part)
