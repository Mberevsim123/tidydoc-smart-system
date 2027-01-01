from __future__ import annotations

from dataclasses import asdict

from sqlalchemy.orm import Session

from ..core.errors import AppError
from ..engine.integrity import TextChangedError
from ..engine.pipeline import DocumentFormatter, DocumentTooLong
from ..engine.renderer import RenderError
from ..jobs.runner import JobRunner
from ..jobs.service import JobLimits, JobResult, JobService, Wording
from ..spec.interpreter import Interpreter
from ..spec.models import FormatSpec, Interpretation
from .models import DocumentJob
from .validation import check_upload


class DocumentService(JobService[DocumentJob]):
    """Formats documents. The life of each job is looked after by JobService."""

    kind = "document"
    model = DocumentJob
    wording = Wording(
        missing="That document is no longer available.",
        busy="Please wait until the current formatting has finished.",
        too_many="You already have documents being formatted. Please wait for them to finish.",
        failed="Something in this document could not be processed. Open it in Word, save it again as .docx, and retry.",
        not_ready="This document is not ready yet.",
    )
    explained = {
        DocumentTooLong: "This document is too long to format in one go. Split it into parts and try again.",
        TextChangedError: "We stopped because formatting would have changed some of your words. Nothing was lost; "
                          "please send us this document so we can fix it.",
        RenderError: "This document could not be laid out. Open it in Word, save it again as .docx, and retry.",
    }  # fmt: skip

    def __init__(self, runner: JobRunner, limits: JobLimits, formatter: DocumentFormatter,
                 interpreter: Interpreter) -> None:  # fmt: skip
        super().__init__(runner, limits)
        self._formatter = formatter
        self.interpreter = interpreter

    def submit(self, db: Session, user_id: str, name: str, extension: str, content: bytes,
               instructions: str) -> DocumentJob:  # fmt: skip
        self.check_quota(db, user_id)
        content = check_upload(content, extension)
        reading = self._interpret(instructions)
        job = DocumentJob(user_id=user_id, name=name, extension=extension, instructions=instructions,
                          **self._reading(reading))  # fmt: skip
        return self.accept(db, job, content)

    def refine(self, db: Session, user_id: str, document_id: str, instructions: str) -> DocumentJob:
        """Applies a correction on top of the current settings, starting again from the original file."""
        job = self.get(db, user_id, document_id)
        self.check_idle(job)
        reading = self._interpret(instructions, FormatSpec.model_validate(job.spec))
        history = f"{job.instructions}\n{instructions}"[-8000:]
        return self.restart(db, job, {"instructions": history, **self._reading(reading)})

    def original_name(self, job: DocumentJob) -> str:
        return f"source{job.extension}"

    def work(self, job: DocumentJob) -> JobResult:
        source = self.read(job, self.original_name(job))
        made = self._formatter.format(source, job.extension, FormatSpec.model_validate(job.spec))
        return JobResult(files={"result.docx": made.docx, "result.pdf": made.pdf},
                         values={"report": asdict(made.report)})  # fmt: skip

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
