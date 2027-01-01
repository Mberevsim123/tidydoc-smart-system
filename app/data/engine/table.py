"""A table as the cleaner sees it: every value is text, and every row keeps the number it was born with."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

import pandas as pd

MAX_ROWS = 200_000
MAX_COLUMNS = 200
MAX_CELLS = 4_000_000
MAX_CELL = 32_767  # Excel's own limit


class UnreadableTable(Exception):
    """The message is written for the user and never quotes a cell."""


@dataclass(frozen=True)
class SheetInfo:
    name: str
    hidden: bool


@dataclass(frozen=True)
class Column:
    id: str  # "c0", "c1"... never changes, even if the name does
    name: str
    original_name: str


@dataclass(frozen=True)
class SkippedRow:
    number: int  # as the user counts rows in the file, from 1
    reason: str


@dataclass
class ReadingNotes:
    """What the user should know about the file before any cleaning."""

    encoding: str | None = None
    encoding_guessed: bool = False
    has_header: bool = True
    formulas: int = 0
    formulas_without_value: int = 0
    merged_ranges: int = 0
    long_numbers: int = 0  # Excel keeps 15 digits only, so the end of these may already be wrong
    uneven_rows: int = 0
    empty_columns: int = 0


@dataclass
class Table:
    frame: pd.DataFrame  # text only; "" means empty; the index is the permanent row number
    columns: list[Column]
    source_rows: pd.Series  # permanent row number -> row in the user's file
    skipped: list[SkippedRow] = field(default_factory=list)
    notes: ReadingNotes = field(default_factory=ReadingNotes)

    def names(self) -> list[str]:
        return [column.name for column in self.columns]

    def to_json(self) -> dict:
        """So that a large workbook has to be read only once."""
        return {"cells": {c: self.frame[c].tolist() for c in self.frame.columns},
                "columns": [[c.id, c.name, c.original_name] for c in self.columns],
                "source_rows": self.source_rows.tolist(), "skipped": [[s.number, s.reason] for s in self.skipped],
                "notes": asdict(self.notes)}  # fmt: skip

    @classmethod
    def from_json(cls, data: dict) -> Table:
        frame = pd.DataFrame(data["cells"], columns=[c[0] for c in data["columns"]], dtype="str")
        rows = pd.Series(data["source_rows"], index=frame.index, dtype="int64")
        return cls(frame, [Column(*c) for c in data["columns"]], rows, [SkippedRow(*s) for s in data["skipped"]],
                   ReadingNotes(**data["notes"]))  # fmt: skip

    def by_name(self, name: str) -> pd.Series:
        return self.frame[next(c.id for c in self.columns if c.name == name)]
