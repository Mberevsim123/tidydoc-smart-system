"""Turns a .csv or .xlsx file into a Table without changing, guessing or losing a value.

Every row of the file ends up either in the table or in ``skipped`` with a reason.
"""

from __future__ import annotations

import csv
import io
import re
import warnings
import zipfile
from collections.abc import Iterable, Iterator
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from statistics import median
from typing import Any

import pandas as pd
from charset_normalizer import from_bytes
from openpyxl import load_workbook

from .table import (
    MAX_CELL,
    MAX_CELLS,
    MAX_COLUMNS,
    MAX_ROWS,
    Column,
    ReadingNotes,
    SheetInfo,
    SkippedRow,
    Table,
    UnreadableTable,
)
from .values import is_empty, read_amount, read_date, squeeze

EMPTY_ROW, TITLE_ROW, CSV_HINT = "empty row", "title above the table", "instruction for Excel"
Row = tuple[int, list[str]]  # row number in the file, values
TOO_LONG = f"That file has more than {MAX_ROWS:,} rows. Split it into smaller files and try again."
TOO_WIDE = f"That file has more than {MAX_COLUMNS} columns."
TOO_BIG = "That file holds too much data for one go. Split it into smaller files and try again."
DAMAGED = "That workbook could not be read. Open it in Excel, save it again as .xlsx, and retry."


def list_sheets(content: bytes, extension: str) -> list[SheetInfo]:
    if extension == ".csv":
        return []
    return WorkbookReader(content).sheets()


def read_table(
    content: bytes, extension: str, sheet: str | None = None, has_header: bool | None = None
) -> Table:
    """``has_header`` is for a user who corrects us; normally the header is found automatically."""
    notes = ReadingNotes()
    if extension == ".csv":
        rows, skipped = CsvReader(notes).rows(content)
    else:
        rows, skipped = WorkbookReader(content).rows(sheet, notes), []
    return TableBuilder(notes, skipped, has_header).build(rows)


class CsvReader:
    SAMPLE = 256 * 1024
    # Only encodings that Excel and accounting programs here really write; more choices give worse guesses.
    LIKELY = ["cp1252", "iso8859_1", "mac_roman", "cp437", "cp850"]
    _HINT = re.compile(r"sep=(.)", re.I)

    def __init__(self, notes: ReadingNotes) -> None:
        self._notes = notes

    def rows(self, content: bytes) -> tuple[Iterator[Row], list[SkippedRow]]:
        text = self._decode(content)
        first = text[: text.find("\n")].strip() if "\n" in text else text[:20].strip()
        hint = self._HINT.fullmatch(first)
        skipped = [SkippedRow(1, CSV_HINT)] if hint else []
        delimiter = hint[1] if hint else self._delimiter(text)
        return self._parse(text, delimiter, skip_first=bool(hint)), skipped

    def _decode(self, content: bytes) -> str:
        for mark, name in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
            if content.startswith(mark):
                self._notes.encoding = name
                return content.decode(name, "replace")
        try:
            text = content.decode("utf-8")
            self._notes.encoding = "utf-8"
            return text
        except UnicodeDecodeError:
            best = from_bytes(content[: self.SAMPLE], cp_isolation=self.LIKELY).best()
            self._notes.encoding = best.encoding if best else "cp1252"
            self._notes.encoding_guessed = True
            return content.decode(self._notes.encoding, "replace")

    @staticmethod
    def _delimiter(text: str) -> str:
        """The sign that splits the first lines into the most even columns. (csv.Sniffer can be made to hang.)"""
        sample = text[:64_000].splitlines()[:60]

        def evenness(sign: str) -> tuple[float, int]:
            try:
                widths = [len(r) for r in csv.reader(sample, delimiter=sign) if any(v.strip() for v in r)]
            except csv.Error:
                return 0.0, 0
            usual = max(set(widths), key=widths.count) if widths else 1
            return (widths.count(usual) / len(widths) if usual > 1 else 0.0), usual

        scores = {sign: evenness(sign) for sign in ",;\t|"}
        best = max(scores, key=lambda sign: scores[sign])
        return best if scores[best][0] else ","

    @staticmethod
    def _parse(text: str, delimiter: str, skip_first: bool) -> Iterator[Row]:
        try:
            for number, row in enumerate(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter), 1):
                if not (skip_first and number == 1):
                    yield number, row
        except csv.Error as error:
            raise UnreadableTable(
                "That CSV file is damaged: a quotation mark may never have been closed."
            ) from error


class WorkbookReader:
    _FORMULA = re.compile(rb'<c\b[^>]{0,200}?\br="([A-Z]{1,3}\d{1,7})"[^>]{0,200}>\s{0,9}<f[ >/]')
    _MERGED = re.compile(rb"<mergeCell ")

    def __init__(self, content: bytes) -> None:
        self._content = content
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                # Values only, no outside links, one row at a time.
                self._book = load_workbook(
                    io.BytesIO(content), read_only=True, data_only=True, keep_links=False
                )
        except Exception as error:  # openpyxl raises almost anything for damaged files
            raise UnreadableTable(DAMAGED) from error
        if not self._book.worksheets:
            raise UnreadableTable("That workbook has no sheet with cells.")

    def sheets(self) -> list[SheetInfo]:
        return [SheetInfo(s.title, s.sheet_state != "visible") for s in self._book.worksheets]

    def rows(self, name: str | None, notes: ReadingNotes) -> Iterator[Row]:
        sheet = self._choose(name)
        formulas = self._look_inside(sheet, notes)
        sheet.reset_dimensions()  # what the file says about its own size may be wrong
        try:
            # One column more than allowed, to notice a table that is too wide without reading all of it.
            for number, row in enumerate(sheet.iter_rows(max_col=MAX_COLUMNS + 1), 1):
                yield number, [self._text(cell, notes, formulas) for cell in row]
        except UnreadableTable:
            raise
        except Exception as error:
            raise UnreadableTable(DAMAGED) from error

    def _choose(self, name: str | None) -> Any:
        if name is None:
            return next(
                (s for s in self._book.worksheets if s.sheet_state == "visible"), self._book.worksheets[0]
            )
        found = next((s for s in self._book.worksheets if s.title == name), None)
        if found is None:
            raise UnreadableTable("That sheet is not in the workbook.")
        return found

    def _look_inside(self, sheet: Any, notes: ReadingNotes) -> set[str]:
        """openpyxl hides formulas and merged cells in this mode, so count them in the sheet itself."""
        with zipfile.ZipFile(io.BytesIO(self._content)) as package:
            inside = package.read(sheet._worksheet_path)
        formulas = {match[1].decode() for match in self._FORMULA.finditer(inside)}
        notes.formulas = len(formulas)
        notes.merged_ranges = len(self._MERGED.findall(inside))
        return formulas

    @staticmethod
    def _text(cell: Any, notes: ReadingNotes, formulas: set[str]) -> str:
        value = cell.value
        if value is None:
            if formulas and getattr(cell, "coordinate", None) in formulas:
                notes.formulas_without_value += 1
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, bool):
            return "TRUE" if value else "FALSE"
        if isinstance(value, int | float):
            return WorkbookReader._number(value, cell.number_format or "", notes)
        if isinstance(value, datetime):
            return value.date().isoformat() if value.time() == time() else value.isoformat(" ", "seconds")
        if isinstance(value, date | time):
            return value.isoformat()
        if isinstance(value, timedelta):
            return str(value)
        return str(value)

    @staticmethod
    def _number(value: int | float, shown_as: str, notes: ReadingNotes) -> str:
        text = format(Decimal(repr(value)), "f")
        if "." in text:
            text = text.rstrip("0").rstrip(".")
        if abs(value) >= 1e15:
            notes.long_numbers += 1
        if shown_as and not shown_as.strip("0") and text.isdigit():
            text = text.zfill(
                len(shown_as)
            )  # the format "00000000000" is how Excel users keep a leading zero
        return text


class TableBuilder:
    """Finds the header and gives every row its permanent number."""

    LOOK_AHEAD = 30

    def __init__(
        self, notes: ReadingNotes, skipped: list[SkippedRow], has_header: bool | None = None
    ) -> None:
        self._notes = notes
        self._skipped = skipped
        self._has_header = has_header

    def build(self, rows: Iterable[Row]) -> Table:
        kept = self._collect(rows)
        if not kept:
            raise UnreadableTable("There is no data in that sheet.")
        header_at = self._find_header(kept)
        self._notes.has_header = header_at is not None
        if header_at is None:
            header, body = [], kept
        else:
            header, body = kept[header_at][1], kept[header_at + 1 :]
            self._skipped += [SkippedRow(number, TITLE_ROW) for number, _ in kept[:header_at]]
        width = max(len(values) for _, values in ([(0, header)] + body))
        frame = pd.DataFrame(
            [values + [""] * (width - len(values)) for _, values in body],
            columns=[f"c{i}" for i in range(width)], dtype="str",
        )  # fmt: skip
        if header:
            self._notes.uneven_rows = sum(len(values) > len(header) for _, values in body)
        columns = self._name(header + [""] * (width - len(header)), frame)
        frame = frame[[c.id for c in columns]]
        numbers = pd.Series([number for number, _ in body], index=frame.index, dtype="int64")
        return Table(frame, columns, numbers, sorted(self._skipped, key=lambda s: s.number), self._notes)

    def _collect(self, rows: Iterable[Row]) -> list[Row]:
        kept: list[Row] = []
        empty: list[int] = []
        cells = 0
        for number, values in rows:
            while values and not values[-1].strip():
                values.pop()
            if not values:
                if len(empty) <= MAX_ROWS:
                    empty.append(number)
                continue
            if len(values) > MAX_COLUMNS:
                raise UnreadableTable(TOO_WIDE)
            if max(map(len, values)) > MAX_CELL:
                raise UnreadableTable(f"Row {number} has a cell with more than {MAX_CELL:,} characters.")
            kept.append((number, values))
            cells += len(values)
            if len(kept) > MAX_ROWS + 1:
                raise UnreadableTable(TOO_LONG)
            if cells > MAX_CELLS:
                raise UnreadableTable(TOO_BIG)
        last = kept[-1][0] if kept else 0
        self._skipped += [SkippedRow(number, EMPTY_ROW) for number in empty if number < last]
        return kept

    def _find_header(self, rows: list[Row]) -> int | None:
        """The first row about as wide as the table that names things instead of being data."""
        if self._has_header is False:
            return None
        top = [values for _, values in rows[: self.LOOK_AHEAD]]
        filled = [sum(bool(v.strip()) for v in values) for values in top]
        usual = median(filled)
        for index, values in enumerate(top):
            if filled[index] >= max(1, 0.6 * usual):
                named = self._has_header or all(self._could_be_name(v) for v in values if v.strip())
                return index if named else None
        return None

    @staticmethod
    def _could_be_name(text: str) -> bool:
        words = squeeze(text)
        if re.fullmatch(r"(?:19|20)\d\d", words):  # a column for each year
            return True
        return len(words) <= 120 and not (
            is_empty(words) or "@" in words or read_amount(words) or read_date(words)
            or sum(c.isdigit() for c in words) > max(4, len(words) // 2)
        )  # fmt: skip

    def _name(self, header: list[str], frame: pd.DataFrame) -> list[Column]:
        columns: list[Column] = []
        used: set[str] = set()
        for position, original in enumerate(header):
            id_, name = f"c{position}", squeeze(original)
            if not name:
                if not frame[id_].str.strip().any():
                    self._notes.empty_columns += 1
                    continue
                name = f"Column {position + 1}"
            unique, copy = name, 2
            while unique.casefold() in used:
                unique, copy = f"{name} ({copy})", copy + 1
            used.add(unique.casefold())
            columns.append(Column(id_, unique, original))
        return columns
