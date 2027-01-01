"""What a letter type is: data only. Each one is a JSON file in ``templates``; a new file is a new type."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

FONTS = ("Times New Roman", "Arial", "Calibri", "Cambria")
Side = Literal["left", "right"]


class _Data(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LetterField(_Data):
    key: Annotated[str, Field(pattern=r"^[a-z_]{2,30}$")]
    label: str
    lines: int = 1
    required: bool = False
    hint: str = ""
    default: str = ""


class TextBlock(_Data):
    kind: Literal["text"]
    field: str
    side: Literal["left", "sender", "close"] = "left"  # the user decides where "sender" and "close" stand
    look: Literal["plain", "subject"] = "plain"
    label: str = ""
    bold: bool = False
    gap: int = 0  # points of space below
    unless_letterhead: bool = False


class BodyBlock(_Data):
    kind: Literal["body"]


class SignatureBlock(_Data):
    """Room to sign by hand. Never a picture of a signature."""

    kind: Literal["signature"]
    side: Literal["left", "sender", "close"] = "close"
    only_with: str = ""


class HeadingBlock(_Data):
    kind: Literal["heading"]
    words: str


class TableBlock(_Data):
    kind: Literal["table"]
    rows: list[tuple[str, str]]  # label, field


Block = Annotated[
    TextBlock | BodyBlock | SignatureBlock | HeadingBlock | TableBlock, Field(discriminator="kind")
]


class Look(_Data):
    font: Literal["Times New Roman", "Arial", "Calibri", "Cambria"] = "Times New Roman"
    size: Annotated[int, Field(ge=9, le=16)] = 12
    spacing: Annotated[float, Field(ge=1, le=2)] = 1.15
    sender_side: Side = "right"
    close_side: Side = "right"
    subject_align: Literal["left", "center"] = "center"
    subject_capitals: bool = True
    paragraphs: Literal["block", "indented"] = "block"


class LetterTemplate(_Data):
    key: str
    order: int
    title: str
    about: str
    letterhead: Literal["none", "optional", "required"] = "optional"
    fields: list[LetterField]
    layout: list[Block]
    look: Look = Look()

    @model_validator(mode="after")
    def consistent(self) -> LetterTemplate:
        known, used = {f.key for f in self.fields}, {"body"}
        for block in self.layout:
            if isinstance(block, TextBlock):
                used.add(block.field)
            elif isinstance(block, TableBlock):
                used |= {field for _, field in block.rows}
        if known != used:
            raise ValueError(f"{self.key}: fields and layout do not match: {sorted(known ^ used)}")
        return self


@lru_cache
def templates() -> dict[str, LetterTemplate]:
    files = (Path(__file__).parent / "templates").glob("*.json")
    found = sorted(
        (LetterTemplate.model_validate_json(f.read_text("utf-8")) for f in files), key=lambda t: t.order
    )
    return {template.key: template for template in found}
