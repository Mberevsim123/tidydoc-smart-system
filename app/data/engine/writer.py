"""Writes results so that a spreadsheet shows them exactly and never runs them."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font

from .changes import How
from .kinds import Kind
from .schema import Schema
from .session import CleaningSession, Review
from .table import Table
from .values import read_amount

_RUNS = ("=", "+", "-", "@", "\t", "\r", "＝", "＋", "－", "＠")
_PHONE = re.compile(r"\+\d[\d ()-]{5,24}", re.ASCII)
_PLAIN_NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?", re.ASCII)
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2}:\d{2})?", re.ASCII)
HOW = {How.AUTOMATIC: "Automatic", How.APPROVED: "Approved by you", How.TYPED: "Typed by you"}
Row = Sequence[Any]


def defuse(text: str) -> str:
    """For CSV: a cell that a spreadsheet would run gets an apostrophe. Real numbers and +234 phones do not."""
    if not text.startswith(_RUNS) or _PHONE.fullmatch(text) or read_amount(text) is not None:
        return text
    return f"'{text}"


def write_csv(rows: Iterable[Row]) -> bytes:
    """With a byte order mark, without which Excel breaks ₦ and é. Everything is quoted, so no cell can split."""
    target = io.StringIO(newline="")
    writer = csv.writer(target, quoting=csv.QUOTE_ALL)
    writer.writerows([defuse(str(value)) for value in row] for row in rows)
    return target.getvalue().encode("utf-8-sig", "replace")


def write_workbook(sheets: dict[str, tuple[Iterable[Row], Callable[[int, str], Any] | None]]) -> bytes:
    """``sheets``: title -> (rows, how to turn the text of a column into a number or date)."""
    book = Workbook(write_only=True)
    for title, (rows, convert) in sheets.items():
        sheet = book.create_sheet(title)
        sheet.freeze_panes = "A2"
        for number, row in enumerate(rows):
            if number == 0:
                sheet.append([_cell(sheet, str(value), Font(bold=True)) for value in row])
            else:
                sheet.append([_value(sheet, position, value, convert) for position, value in enumerate(row)])
    target = io.BytesIO()
    book.save(target)
    return target.getvalue()


def _value(sheet: Any, position: int, value: Any, convert: Callable[[int, str], Any] | None) -> Any:
    if value == "" or not isinstance(value, str):
        return None if value == "" else value
    better = convert(position, value) if convert else value
    return better if not isinstance(better, str) else _cell(sheet, better)


def _cell(sheet: Any, text: str, font: Font | None = None) -> Any:
    clean = ILLEGAL_CHARACTERS_RE.sub("\ufffd", text)  # Excel cannot store them at all
    if font is None and not clean.startswith("="):
        return clean
    cell = WriteOnlyCell(sheet, value=clean)
    cell.data_type = "s"  # text, whatever it starts with
    if font:
        cell.font = font
    return cell


def typed(schema: Schema) -> Callable[[int, str], Any]:
    """Real numbers and dates for Excel, but only where nothing is lost. Phones and codes stay text."""
    kinds = [column.kind for column in schema.columns]

    def convert(position: int, text: str) -> Any:
        kind = kinds[position]
        if kind in (Kind.MONEY, Kind.NUMBER):
            if _PLAIN_NUMBER.fullmatch(text) and sum(c.isdigit() for c in text) <= 15:
                return Decimal(text)
        elif kind is Kind.DATE and _ISO.fullmatch(text):
            try:
                when = datetime.fromisoformat(text)
            except ValueError:
                return text
            if when.year >= 1901:
                return when if " " in text else when.date()
        return text

    return convert


class Report:
    """The rows of every sheet and file that the user can download."""

    def __init__(self, table: Table, session: CleaningSession, review: Review) -> None:
        self._table, self._session, self._review = table, session, review
        self._names = {c.id: c.name for c in session.schema.columns}
        self._file_row = table.source_rows.to_dict()

    def data(self) -> Iterator[Row]:
        yield list(self._names.values())
        yield from self._session.current.itertuples(index=False, name=None)

    def changes(self) -> Iterator[Row]:
        yield ["Row in your file", "Column", "Old value", "New value", "Reason", "How"]
        for column in self._table.columns:
            if column.name != column.original_name:
                yield ["", column.name, column.original_name, column.name, "Column name was missing, repeated or untidy",
                       HOW[How.AUTOMATIC]]  # fmt: skip
        for skipped in self._table.skipped:
            yield [skipped.number, "", "", "", f"Row left out: {skipped.reason}", HOW[How.AUTOMATIC]]
        for group in self._review.fixed:
            if group.removes_rows:
                for row in group.cells.index:
                    yield [self._file_row[row], "", "", "", f"Row removed: {group.reason}", HOW[group.how]]
                continue
            name = self._names[group.column]
            for row, old, new in group.cells[["old", "new"]].itertuples(name=None):
                yield [self._file_row[row], name, old, new, group.reason, HOW[group.how]]

    def open_problems(self) -> Iterator[Row]:
        yield ["Row in your file", "Column", "Value", "Problem", "Suggestion"]
        for finding in (*self._review.suggested, *self._review.unknown):
            name = self._names.get(finding.column, "")
            new = finding.cells["new"] if "new" in finding.cells else [""] * len(finding.cells)
            for row, old, better in zip(finding.cells.index, finding.cells["old"], new, strict=True):
                idea = "Remove this row" if finding.removes_rows else better
                yield [self._file_row[row], name, old, finding.title, idea]

    def workbook(self) -> bytes:
        return write_workbook({
            "Clean data": (self.data(), typed(self._session.schema)),
            "Changes": (self.changes(), None),
            "Still open": (self.open_problems(), None),
        })  # fmt: skip
