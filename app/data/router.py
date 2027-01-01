from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, File, Path, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..accounts.dependencies import CurrentUser, Db
from ..core.errors import AppError
from ..core.names import split_filename
from .engine.session import Decision
from .models import CleaningJob
from .service import CleaningService

router = APIRouter(prefix="/api/cleanings", tags=["cleanings"])

JobId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]
ColumnId = Annotated[str, Field(pattern=r"^c\d{1,3}$")]
Key = Annotated[str, Field(max_length=300)]
Revision = Annotated[int, Field(ge=1)]
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
FILES = {
    "xlsx": ("clean.xlsx", XLSX), "csv": ("clean.csv", "text/csv; charset=utf-8"),
    "changes": ("changes.csv", "text/csv; charset=utf-8"), "open": ("still open.csv", "text/csv; charset=utf-8"),
    "training": ("for AI training.zip", "application/zip"),
}  # fmt: skip


class DecisionIn(BaseModel):
    action: Literal["accept", "decline", "write", "undo"]
    key: Key = ""
    rows: Annotated[list[Annotated[int, Field(ge=0)]], Field(min_length=1, max_length=5000)] | None = None
    column: ColumnId | Literal[""] = ""
    value: Annotated[str, Field(max_length=2000)] = ""
    group: Annotated[int, Field(ge=0)] = 0

    @model_validator(mode="after")
    def complete(self) -> "DecisionIn":
        needs = {"write": self.column and self.rows and len(self.rows) == 1, "undo": self.group}
        if not needs.get(self.action, self.key):
            raise ValueError("incomplete decision")
        return self


class CheckIn(BaseModel):
    revision: Revision
    decisions: Annotated[list[DecisionIn], Field(max_length=5000)] = []


class SettingsIn(BaseModel):
    revision: Revision
    sheet: Annotated[str, Field(min_length=1, max_length=100)] | None = None
    has_header: bool | None = None
    profile: Annotated[str, Field(max_length=30)] | None = None
    optional: Annotated[list[ColumnId], Field(max_length=200)] | None = None


class TrainingIn(BaseModel):
    revision: Revision
    leave_out: Annotated[list[ColumnId], Field(max_length=200)] = []
    target: ColumnId | None = None


class CleaningBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    status: str
    created_at: datetime


class CleaningOut(CleaningBrief):
    revision: int
    task: str
    error: str | None
    summary: dict | None
    training: dict | None
    expires_at: datetime


def _service(request: Request) -> CleaningService:
    return request.app.state.cleanings


def _limit(request: Request, action: str, user_id: str) -> None:
    request.app.state.limits.check(action, user_id, request.client.host)


@router.post("", response_model=CleaningOut, status_code=202)
def create_cleaning(
    request: Request, user: CurrentUser, db: Db, file: Annotated[UploadFile, File()]
) -> CleaningJob:
    _limit(request, "upload", user.id)
    _limit(request, "cleaning", user.id)
    name, extension = split_filename(file.filename)
    if extension not in (".xlsx", ".csv"):
        old = (
            " Open it in Excel and save it as .xlsx first." if extension in (".xls", ".ods", ".xlsm") else ""
        )
        raise AppError(f"Please upload an Excel workbook (.xlsx) or a .csv file.{old}")
    return _service(request).submit(db, user.id, name, extension, file.file.read())


@router.get("", response_model=list[CleaningBrief])
def list_cleanings(request: Request, user: CurrentUser, db: Db) -> list[CleaningJob]:
    return _service(request).list(db, user.id)


@router.get("/{job_id}", response_model=CleaningOut)
def get_cleaning(job_id: JobId, request: Request, user: CurrentUser, db: Db) -> CleaningJob:
    return _service(request).get(db, user.id, job_id)


@router.get("/{job_id}/items")
def list_items(
    job_id: JobId, request: Request, user: CurrentUser, db: Db,
    where: Annotated[Literal["fixed", "suggested", "unknown"], Query(alias="list")],
    key: Annotated[str, Query(max_length=300)], offset: Annotated[int, Query(ge=0, le=10_000_000)] = 0,
) -> dict:  # fmt: skip
    return _service(request).items(db, user.id, job_id, where, key, offset)


@router.post("/{job_id}/check", response_model=CleaningOut, status_code=202)
def check_again(job_id: JobId, data: CheckIn, request: Request, user: CurrentUser, db: Db) -> CleaningJob:
    _limit(request, "check", user.id)
    decisions = [Decision(d.action, d.key, tuple(d.rows) if d.rows else None, d.column, d.value, d.group)
                 for d in data.decisions]  # fmt: skip
    return _service(request).check_again(db, user.id, job_id, data.revision, decisions)


@router.post("/{job_id}/settings", response_model=CleaningOut, status_code=202)
def change_settings(
    job_id: JobId, data: SettingsIn, request: Request, user: CurrentUser, db: Db
) -> CleaningJob:
    _limit(request, "cleaning", user.id)
    changes = data.model_dump(exclude_unset=True, exclude={"revision"})
    return _service(request).change_settings(db, user.id, job_id, data.revision, changes)


@router.post("/{job_id}/training", response_model=CleaningOut, status_code=202)
def prepare_training(
    job_id: JobId, data: TrainingIn, request: Request, user: CurrentUser, db: Db
) -> CleaningJob:
    _limit(request, "cleaning", user.id)
    return _service(request).prepare_training(db, user.id, job_id, data.revision, data.leave_out, data.target)


@router.get("/{job_id}/download/{what}")
def download(job_id: JobId, what: Literal["xlsx", "csv", "changes", "open", "training"], request: Request,
             user: CurrentUser, db: Db) -> Response:  # fmt: skip
    request.app.state.limits.check_if_possible("download", user.id, request.client.host)
    job, content = _service(request).download(db, user.id, job_id, what)
    ending, media = FILES[what]
    name = quote(f"{job.name} - {ending}", safe="")
    return Response(
        content, media_type=media, headers={"Content-Disposition": f"attachment; filename*=UTF-8''{name}"}
    )


@router.delete("/{job_id}", status_code=204)
def delete_cleaning(job_id: JobId, request: Request, user: CurrentUser, db: Db) -> None:
    _service(request).delete(db, user.id, job_id)
