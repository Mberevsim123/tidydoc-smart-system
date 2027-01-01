import re
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Path, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from ..accounts.dependencies import CurrentUser, Db
from ..core.errors import AppError, NotFound
from ..core.names import split_filename
from ..engine.renderer import Renderer
from .engine.arranger import arrange
from .engine.template import FONTS, TextBlock, templates
from .models import LetterJob, SavedLetterhead
from .service import MAX_MESSAGE, LetterService

router = APIRouter(prefix="/api", tags=["letters"])

Id = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]
MEDIA = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}


class PastedIn(BaseModel):
    template: Annotated[str, Field(max_length=30)]
    text: Annotated[str, Field(max_length=MAX_MESSAGE)]


class LetterIn(BaseModel):
    template: Annotated[str, Field(max_length=30)]
    fields: Annotated[dict[str, str], Field(max_length=30)]
    look: dict[str, str | int | float | bool] = {}
    letterhead: Annotated[str | None, Field(pattern=r"^[0-9a-f]{32}$")] = None


class LetterChange(LetterIn):
    revision: int


class LetterSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    template: str
    status: str
    revision: int
    error: str | None
    report: dict | None
    created_at: datetime
    expires_at: datetime


class LetterOut(LetterSummary):
    details: dict


class LetterheadOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    source: str
    contact: dict


def _service(request: Request) -> LetterService:
    return request.app.state.letters


@router.get("/letters/templates")
def list_templates() -> dict:
    def choices(template) -> list[str]:  # noqa: ANN001
        sides = {block.side for block in template.layout if isinstance(block, TextBlock)}
        return [f"{side}_side" for side in ("sender", "close") if side in sides]

    return {
        "fonts": FONTS,
        "templates": [
            t.model_dump(exclude={"layout", "order"}) | {"sides": choices(t)} for t in templates().values()
        ],
    }


@router.post("/letters/arrange")
def arrange_text(data: PastedIn, request: Request) -> dict[str, str]:
    """Sorts pasted text into the form. Nothing is stored."""
    request.app.state.limiter.hit(f"arrange:{request.client.host}", 60, 60)
    template = templates().get(data.template)
    if template is None:
        raise AppError("We do not know that kind of letter.")
    return arrange(data.text, template)


@router.post("/letters", response_model=LetterOut, status_code=202)
def create_letter(data: LetterIn, request: Request, user: CurrentUser, db: Db) -> LetterJob:
    request.app.state.limits.check("letter", user.id, request.client.host)
    return _service(request).submit(db, user.id, data.template, data.fields, data.look, data.letterhead)


@router.get("/letters", response_model=list[LetterSummary])
def list_letters(request: Request, user: CurrentUser, db: Db) -> list[LetterJob]:
    return _service(request).list(db, user.id)


@router.get("/letters/{letter_id}", response_model=LetterOut)
def get_letter(letter_id: Id, request: Request, user: CurrentUser, db: Db) -> LetterJob:
    return _service(request).get(db, user.id, letter_id)


@router.put("/letters/{letter_id}", response_model=LetterOut, status_code=202)
def change_letter(
    letter_id: Id, data: LetterChange, request: Request, user: CurrentUser, db: Db
) -> LetterJob:
    request.app.state.limits.check("letter", user.id, request.client.host)
    return _service(request).change(
        db, user.id, letter_id, data.revision, data.template, data.fields, data.look, data.letterhead
    )


@router.delete("/letters/{letter_id}", status_code=204)
def delete_letter(letter_id: Id, request: Request, user: CurrentUser, db: Db) -> None:
    _service(request).delete(db, user.id, letter_id)


@router.get("/letters/{letter_id}/pages/{number}")
def page_image(letter_id: Id, number: Annotated[int, Path(ge=1)], request: Request, user: CurrentUser,
               db: Db) -> Response:  # fmt: skip
    job, pdf = _service(request).result(db, user.id, letter_id, "result.pdf")
    if number > job.report["pages"]:
        raise NotFound("There is no such page.")
    return Response(Renderer.page_image(pdf, number - 1), media_type="image/png",
                    headers={"Cache-Control": "private, max-age=3600"})  # fmt: skip


@router.get("/letters/{letter_id}/download/{kind}")
def download(
    letter_id: Id, kind: Literal["docx", "pdf"], request: Request, user: CurrentUser, db: Db
) -> Response:
    request.app.state.limits.check_if_possible("download", user.id, request.client.host)
    job, content = _service(request).result(db, user.id, letter_id, f"result.{kind}")
    _service(request).note(db, job, "downloaded")
    name = quote(f"{job.name}.{kind}", safe="")
    return Response(content, media_type=MEDIA[kind],
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{name}"})  # fmt: skip


@router.get("/letterheads", response_model=list[LetterheadOut])
def list_letterheads(request: Request, user: CurrentUser, db: Db) -> list[SavedLetterhead]:
    return _service(request).letterheads.list(db, user.id)


Line = Annotated[str, Form(max_length=120)]


@router.post("/letterheads", response_model=LetterheadOut, status_code=201)
def add_letterhead(
    request: Request, user: CurrentUser, db: Db, name: Line = "",
    address: Annotated[str, Form(max_length=400)] = "", phone: Line = "", email: Line = "",
    colour: Annotated[str, Form(pattern=r"^#?[0-9A-Fa-f]{6}$")] = "0C3B2E",
    confirmed: Annotated[bool, Form()] = False,
    logo: Annotated[UploadFile | None, File()] = None, word_file: Annotated[UploadFile | None, File()] = None,
) -> SavedLetterhead:  # fmt: skip
    request.app.state.limits.check("upload", user.id, request.client.host)
    name = _one_line(name)
    if word_file is not None:
        stem, extension = split_filename(word_file.filename)
        if extension != ".docx":
            raise AppError("Please upload your letterhead as a Word document (.docx).")
        name = name or stem[:120]
    elif not name:
        raise AppError("Please enter the name of your organisation.")
    contact = {"name": name, "address": "\n".join(filter(None, map(_one_line, address.splitlines()))),
               "phone": _one_line(phone), "email": _one_line(email), "colour": colour.lstrip("#").upper()}  # fmt: skip
    return _service(request).letterheads.add(
        db,
        user.id,
        contact,
        logo.file.read() if logo else None,
        word_file.file.read() if word_file else None,
        confirmed,
    )


@router.delete("/letterheads/{letterhead_id}", status_code=204)
def delete_letterhead(letterhead_id: Id, request: Request, user: CurrentUser, db: Db) -> None:
    _service(request).letterheads.delete(db, user.id, letterhead_id)


def _one_line(text: str) -> str:
    return " ".join(re.sub(r"[\x00-\x1f\x7f\ud800-\udfff\ufffe\uffff]", " ", text).split())
