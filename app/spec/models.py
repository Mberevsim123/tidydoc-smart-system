"""The format specification: the single contract between *what the user asked for*
and *what the engine does*. It holds data only, so it is easy to store, test and reuse."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class Align(StrEnum):
    LEFT = "left"
    CENTER = "center"
    RIGHT = "right"
    JUSTIFY = "justify"


class LetterCase(StrEnum):
    KEEP = "keep"
    UPPER = "upper"


class Paper(StrEnum):
    A4 = "A4"
    LETTER = "Letter"
    LEGAL = "Legal"


class Borders(StrEnum):
    KEEP = "keep"
    FULL = "full"
    NONE = "none"


# Letters, digits, spaces and hyphens only: the name is written into document XML.
FontName = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9 \-]{0,48}$")]
FontSize = Annotated[float, Field(ge=6, le=72)]
Centimetres = Annotated[float, Field(ge=0, le=10)]
HexColor = Annotated[str, Field(pattern=r"^[0-9A-F]{6}$")]


class SpecModel(BaseModel):
    """Strict base: unknown or out-of-range settings are rejected, whoever produced them."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class BodySpec(SpecModel):
    font: FontName = "Times New Roman"
    size: FontSize = 12
    color: HexColor = "000000"
    align: Align = Align.LEFT
    line_spacing: Annotated[float, Field(ge=1, le=3)] = 1.15
    space_after: Annotated[float, Field(ge=0, le=72)] = 6
    first_line_indent: Centimetres = 0


class HeadingSpec(SpecModel):
    font: FontName | None = None  # None means "same as the body"
    size: FontSize = 14
    color: HexColor | None = None
    align: Align = Align.LEFT
    bold: bool = True
    italic: bool = False
    underline: bool = False
    case: LetterCase = LetterCase.KEEP


class PageSpec(SpecModel):
    paper: Paper = Paper.A4
    landscape: bool | None = None  # None keeps each section as the author had it
    top: Centimetres = 2.54
    bottom: Centimetres = 2.54
    left: Centimetres = 2.54
    right: Centimetres = 2.54


class NumberingSpec(SpecModel):
    enabled: bool = False
    in_header: bool = False
    align: Align = Align.CENTER
    roman_prelims: bool = False
    hide_on_first: bool | None = None  # None: hide it when there is a cover page


class TableSpec(SpecModel):
    borders: Borders = Borders.KEEP
    size: FontSize | None = None
    bold_header: bool = False


class FormatSpec(SpecModel):
    body: BodySpec = Field(default_factory=BodySpec)
    h1: HeadingSpec = Field(default_factory=lambda: HeadingSpec(size=16))
    h2: HeadingSpec = Field(default_factory=lambda: HeadingSpec(size=14))
    h3: HeadingSpec = Field(default_factory=lambda: HeadingSpec(size=12))
    page: PageSpec = Field(default_factory=PageSpec)
    numbering: NumberingSpec = Field(default_factory=NumberingSpec)
    tables: TableSpec = Field(default_factory=TableSpec)
    chapter_new_page: bool | None = None  # None: only when the document has chapters
    # None: rebuild the list if the document already has one, otherwise leave it out.
    contents: bool | None = None
    list_of_tables: bool | None = None
    list_of_figures: bool | None = None
    hanging_references: bool = True

    def heading(self, level: int) -> HeadingSpec:
        return (self.h1, self.h2, self.h3)[min(level, 3) - 1]


class Interpretation(BaseModel):
    """Outcome of reading an instruction, including the parts that were NOT understood."""

    spec: FormatSpec
    understood: list[str] = []
    not_understood: list[str] = []
