from __future__ import annotations

import io
import json
import zipfile
from dataclasses import asdict

from sqlalchemy.orm import Session

from ..core import audit
from ..core.errors import AppError, Conflict, NotFound
from ..jobs.models import Status
from ..jobs.runner import JobRunner
from ..jobs.service import JobLimits, JobResult, JobService, Wording
from .engine.privacy import CardDataRefused, refuse_card_secrets
from .engine.profiles import PROFILES, suggest_profile
from .engine.reader import list_sheets, read_table
from .engine.schema import Schema, detect_schema
from .engine.session import CleaningSession, Decision
from .engine.table import Table, UnreadableTable
from .engine.training import describe, prepare
from .engine.writer import Report, write_csv
from .models import CleaningJob
from .presenting import Presenter
from .validation import check_data_upload

TABLE, STATE, ITEMS, TRAINING = "table.json", "state.json", "items.json", "training.zip"
DOWNLOADS = {
    "xlsx": "clean.xlsx",
    "csv": "clean.csv",
    "changes": "changes.csv",
    "open": "open.csv",
    "training": TRAINING,
}
PAGE = 20


class CleaningService(JobService[CleaningJob]):
    """Cleans tables. The thinking is done in ``engine``; this stores, restores and hands over."""

    kind = "cleaning"
    model = CleaningJob
    wording = Wording(
        missing="That file is no longer available.",
        busy="Please wait until the current check has finished.",
        too_many="You already have files being worked on. Please wait for them to finish.",
        failed="Something in this file could not be processed. Open it in Excel, save it again as .xlsx, and retry.",
        not_ready="This file is not ready yet.",
    )

    def __init__(self, runner: JobRunner, limits: JobLimits) -> None:
        super().__init__(runner, limits)

    def explain(self, error: Exception) -> str:
        return str(error)[:300] if isinstance(error, UnreadableTable) else super().explain(error)

    def original_name(self, job: CleaningJob) -> str:
        return f"source{job.extension}"

    # ---- requests: quick, no table is read here ------------------------------------------------

    def submit(self, db: Session, user_id: str, name: str, extension: str, content: bytes) -> CleaningJob:
        self.check_quota(db, user_id)
        check_data_upload(content, extension)
        job = CleaningJob(user_id=user_id, name=name, extension=extension, settings={}, decisions=[])
        return self.accept(db, job, content)

    def check_again(
        self, db: Session, user_id: str, job_id: str, revision: int, decisions: list[Decision]
    ) -> CleaningJob:
        job = self._editable(db, user_id, job_id, revision)
        if any(c["locked"] for d in decisions if d.action == "write"
               for c in (job.summary or {}).get("columns", []) if c["id"] == d.column):  # fmt: skip
            raise AppError("Values in bank data cannot be changed here. Correct them at the source.")
        counts = {
            action: sum(d.action == action for d in decisions)
            for action in ("accept", "decline", "write", "undo")
        }
        audit.record(db, user_id, "decided", self.kind, job.id, counts)
        return self.restart(
            db, job, {"task": "clean", "training": None, "decisions": [asdict(d) for d in decisions]}
        )

    def change_settings(
        self, db: Session, user_id: str, job_id: str, revision: int, changes: dict
    ) -> CleaningJob:
        """Another sheet, header or kind of data starts afresh; optional columns only change the score."""
        job = self._editable(db, user_id, job_id, revision)
        if changes.get("profile") not in (None, *PROFILES):
            raise AppError("We do not know that kind of data.")
        before = job.settings
        settings = before | changes
        if any(
            settings.get(k) != before.get(k) for k in ("sheet", "has_header")
        ):  # other columns, so other answers
            settings = {k: v for k, v in settings.items() if k in ("sheet", "has_header")}
        elif settings.get("profile") != before.get("profile"):
            settings.pop("optional", None)
        return self.restart(
            db, job, {"task": "clean", "training": None, "decisions": [], "settings": settings}
        )

    def prepare_training(self, db: Session, user_id: str, job_id: str, revision: int, leave_out: list[str],
                         target: str | None) -> CleaningJob:  # fmt: skip
        job = self._editable(db, user_id, job_id, revision)
        columns = {c["id"] for c in (job.summary or {}).get("columns", [])}
        if job.status != Status.READY or not columns:
            raise Conflict(self.wording.not_ready)
        if not columns - set(leave_out):
            raise AppError("Keep at least one column.")
        if target in leave_out:
            raise AppError("The column to predict cannot be left out.")
        choice = [{"leave_out": leave_out, "target": target}]
        return self.restart(db, job, {"task": "training", "training": None, "decisions": choice})

    def items(self, db: Session, user_id: str, job_id: str, where: str, key: str, offset: int) -> dict:
        job, content = self.result(db, user_id, job_id, ITEMS)
        group = json.loads(content)[where].get(key)
        if group is None:
            raise NotFound("That group is no longer there.")
        page = {name: values[offset : offset + PAGE] for name, values in group.items()}
        entries = [dict(zip(page, entry, strict=True)) for entry in zip(*page.values(), strict=True)]
        return {"revision": job.revision, "total": len(group["rows"]), "items": entries}

    def download(self, db: Session, user_id: str, job_id: str, what: str) -> tuple[CleaningJob, bytes]:
        job = self.get(db, user_id, job_id)
        if what == "training" and job.status == Status.READY and not job.training:
            raise NotFound("Prepare the training data first.")
        if job.status == Status.READY and "after" not in (job.summary or {}):
            raise Conflict(self.wording.not_ready)  # a sheet has to be chosen first
        job, content = self.result(db, user_id, job_id, DOWNLOADS[what])
        self.note(db, job, "downloaded")
        return job, content

    def _editable(self, db: Session, user_id: str, job_id: str, revision: int) -> CleaningJob:
        job = self.get(db, user_id, job_id)
        self.check_idle(job)
        if job.revision != revision:
            raise Conflict(
                "This file changed meanwhile, perhaps on another device. Reload the page and try again."
            )
        if not self.files.names(job.id):  # refused for what it contained
            raise Conflict("We did not keep that file. Please upload it again.")
        return job

    # ---- work: in the background -----------------------------------------------------------------

    def work(self, job: CleaningJob) -> JobResult:
        try:
            table, sheets, new = self._table(job)
        except CardDataRefused:
            self.files.delete(job.id)
            raise
        if table is None:
            return JobResult(values={"summary": {"sheets": sheets, "choose_sheet": True}})
        detected = detect_schema(table)
        suggested = suggest_profile(detected).key
        profile = PROFILES[job.settings.get("profile") or suggested]
        schema = self._with_optional(profile.fit(detected), job.settings.get("optional"))
        session = CleaningSession(table, schema, profile.checks)
        state = self._state(job, profile.key)
        if state:
            session.restore(state["session"])
        if job.task == "training":
            return self._training(job, session)
        missed = 0
        if state is None or state["revision"] != job.revision:  # otherwise a crash came after this was saved
            missed = session.decide([Decision(**d | {"rows": tuple(d["rows"]) if d["rows"] else None})
                                     for d in job.decisions])  # fmt: skip
        review = session.run()
        overall = review.after.overall if review.after else 0.0
        best = max(overall, state["best"] if state else 0.0)
        presenter, report = Presenter(table, session, review, profile.key), Report(table, session, review)
        summary = presenter.summary() | {"sheets": sheets, "sheet": job.settings.get("sheet"), "suggested_profile": suggested,
                                         "missed": missed, "best": best}  # fmt: skip
        saved = {
            "for": self._basis(job, profile.key),
            "revision": job.revision,
            "best": best,
            "session": session.to_json(),
        }
        files = new | {
            STATE: _dump(saved), ITEMS: _dump(presenter.items()), DOWNLOADS["xlsx"]: report.workbook(),
            DOWNLOADS["csv"]: write_csv(report.data()), DOWNLOADS["changes"]: write_csv(report.changes()),
            DOWNLOADS["open"]: write_csv(report.open_problems()),
        }  # fmt: skip
        counts = {name: sum(g["count"] for g in summary[name]) for name in ("fixed", "suggested", "unknown")}
        return JobResult(files=files, values={"summary": summary, "decisions": []}, counts=counts)

    def _table(self, job: CleaningJob) -> tuple[Table | None, list[str], dict[str, bytes]]:
        """(the table, the sheets to choose from, a copy to store). No table while a sheet has to be chosen."""
        wanted = [job.settings.get("sheet"), job.settings.get("has_header")]
        kept = self._load(job, TABLE)
        if kept and kept["for"] == wanted:
            return Table.from_json(kept["table"]), kept["sheets"], {}
        content = self.read(job, self.original_name(job))
        found = list_sheets(content, job.extension)
        visible = [s.name for s in found if not s.hidden] or [s.name for s in found]
        if kept is None:
            self._refuse_secrets(content, job.extension, [s.name for s in found] or [None])
        if len(visible) > 1 and wanted[0] is None:
            return None, visible, {}
        table = read_table(content, job.extension, *wanted)
        refuse_card_secrets(table)
        return table, visible, {TABLE: _dump({"for": wanted, "sheets": visible, "table": table.to_json()})}

    @staticmethod
    def _refuse_secrets(content: bytes, extension: str, sheets: list) -> None:
        """Every sheet, also hidden ones: the whole file is stored, not only the sheet that gets cleaned."""
        if len(sheets) < 2:
            return  # the only sheet is checked when it is read
        for sheet in sheets:
            try:
                table = read_table(content, extension, sheet)
            except UnreadableTable:  # an empty sheet, for example
                continue
            refuse_card_secrets(table)

    def _training(self, job: CleaningJob, session: CleaningSession) -> JobResult:
        choice = job.decisions[0]
        made = prepare(session.current, session.schema, set(choice["leave_out"]), choice["target"])
        package = io.BytesIO()
        with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(
                "data.csv", write_csv([made.header, *made.frame.itertuples(index=False, name=None)])
            )
            archive.writestr("report.txt", describe(made.report))
        return JobResult(
            files={TRAINING: package.getvalue()}, values={"training": made.report, "decisions": []}
        )

    def _state(self, job: CleaningJob, profile: str) -> dict | None:
        state = self._load(job, STATE)
        return state if state and state["for"] == self._basis(job, profile) else None

    @staticmethod
    def _basis(job: CleaningJob, profile: str) -> list:
        return [job.settings.get("sheet"), job.settings.get("has_header"), profile]

    def _load(self, job: CleaningJob, name: str) -> dict | None:
        return json.loads(self.read(job, name)) if name in self.files.names(job.id) else None

    @staticmethod
    def _with_optional(schema: Schema, chosen: list[str] | None) -> Schema:
        """Once the user has chosen, their list counts and not the suggestion."""
        return schema if chosen is None else schema.with_optional_ids(chosen)


def _dump(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "surrogatepass")
