from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Path, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from ..accounts.dependencies import AdminUser, CurrentUser, Db
from ..accounts.models import User
from ..core.errors import AppError, NotFound
from ..engine.renderer import Renderer
from .models import DocumentJob, SavedFormat
from .service import DocumentService
from .validation import MAX_TEXT_CHARS, clean_name

router = APIRouter(prefix="/api", tags=["documents"])

Instructions = Annotated[str, Field(min_length=2, max_length=2000)]
DocumentId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]
MEDIA = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}


class InstructionsIn(BaseModel):
    instructions: Instructions


class ReadingOut(BaseModel):
    understood: list[str]
    not_understood: list[str]


class DocumentOut(ReadingOut):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    instructions: str
    status: str
    revision: int
    error: str | None
    report: dict | None
    created_at: datetime
    expires_at: datetime


class FormatIn(BaseModel):
    name: Annotated[str, Field(min_length=1, max_length=60, pattern=r"\S")]
    instructions: Instructions


class FormatOut(FormatIn):
    model_config = ConfigDict(from_attributes=True)
    id: str


def _service(request: Request) -> DocumentService:
    return request.app.state.documents


@router.post("/instructions/check", response_model=ReadingOut)
def check_instructions(data: InstructionsIn, request: Request) -> object:
    """Shows what will happen before anything is uploaded."""
    request.app.state.limiter.hit(f"check:{request.client.host}", 120, 60)
    # Rules only: this runs while the user types, so it must be instant and free.
    return request.app.state.rules.interpret(data.instructions)


@router.post("/documents", response_model=DocumentOut, status_code=202)
def create_document(
    request: Request, user: CurrentUser, db: Db,
    instructions: Annotated[str, Form(min_length=2, max_length=2000)],
    file: Annotated[UploadFile | None, File()] = None,
    text: Annotated[str | None, Form(max_length=MAX_TEXT_CHARS)] = None,
) -> DocumentJob:  # fmt: skip
    request.app.state.limits.check("upload", user.id, request.client.host)
    if file is not None:
        name, extension = clean_name(file.filename)
        content = file.file.read()
    elif text and text.strip():
        name, extension, content = "Pasted document", ".md", text.encode()
    else:
        raise AppError("Please choose a document or paste some text.")
    return _service(request).submit(db, user.id, name, extension, content, instructions)


@router.get("/documents", response_model=list[DocumentOut])
def list_documents(request: Request, user: CurrentUser, db: Db) -> list[DocumentJob]:
    return _service(request).list(db, user.id)


@router.get("/documents/{document_id}", response_model=DocumentOut)
def get_document(document_id: DocumentId, request: Request, user: CurrentUser, db: Db) -> DocumentJob:
    return _service(request).get(db, user.id, document_id)


@router.post("/documents/{document_id}/refine", response_model=DocumentOut, status_code=202)
def refine_document(document_id: DocumentId, data: InstructionsIn, request: Request, user: CurrentUser,
                    db: Db) -> DocumentJob:  # fmt: skip
    request.app.state.limits.check("correction", user.id, request.client.host)
    return _service(request).refine(db, user.id, document_id, data.instructions)


@router.delete("/documents/{document_id}", status_code=204)
def delete_document(document_id: DocumentId, request: Request, user: CurrentUser, db: Db) -> None:
    _service(request).delete(db, user.id, document_id)


@router.get("/documents/{document_id}/pages/{number}")
def page_image(document_id: DocumentId, number: Annotated[int, Path(ge=1)], request: Request, user: CurrentUser,
               db: Db) -> Response:  # fmt: skip
    job, pdf = _service(request).result(db, user.id, document_id, "result.pdf")
    if number > job.report["pages"]:
        raise NotFound("There is no such page.")
    # The address carries the revision, so a corrected document never shows an old picture.
    return Response(Renderer.page_image(pdf, number - 1), media_type="image/png",
                    headers={"Cache-Control": "private, max-age=3600"})  # fmt: skip


@router.get("/documents/{document_id}/download/{kind}")
def download(document_id: DocumentId, kind: Literal["docx", "pdf"], request: Request, user: CurrentUser,
             db: Db) -> Response:  # fmt: skip
    request.app.state.limits.check_if_possible("download", user.id, request.client.host)
    job, content = _service(request).result(db, user.id, document_id, f"result.{kind}")
    _service(request).note(db, job, "downloaded")
    name = quote(f"{job.name} - formatted.{kind}", safe="")
    return Response(content, media_type=MEDIA[kind],
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{name}"})  # fmt: skip


@router.get("/formats", response_model=list[FormatOut])
def list_formats(user: CurrentUser, db: Db) -> list[SavedFormat]:
    return list(
        db.scalars(select(SavedFormat).where(SavedFormat.user_id == user.id).order_by(SavedFormat.name))
    )


@router.post("/formats", response_model=FormatOut, status_code=201)
def save_format(data: FormatIn, user: CurrentUser, db: Db) -> SavedFormat:
    if db.scalar(select(func.count()).select_from(SavedFormat).where(SavedFormat.user_id == user.id)) >= 50:
        raise AppError("You can keep up to 50 saved formats. Delete one first.")
    saved = SavedFormat(user_id=user.id, name=data.name.strip(), instructions=data.instructions)
    db.add(saved)
    db.commit()
    return saved


@router.delete("/formats/{format_id}", status_code=204)
def delete_format(format_id: DocumentId, user: CurrentUser, db: Db) -> None:
    saved = db.scalar(select(SavedFormat).where(SavedFormat.id == format_id, SavedFormat.user_id == user.id))
    if saved is None:
        raise NotFound("That saved format no longer exists.")
    db.delete(saved)
    db.commit()


@router.get("/admin/summary")
def summary(_: AdminUser, db: Db) -> dict:
    """Totals only. Administrators cannot open users' documents."""
    statuses = db.execute(select(DocumentJob.status, func.count()).group_by(DocumentJob.status)).all()
    return {"users": db.scalar(select(func.count()).select_from(User)), "documents": dict(statuses)}
