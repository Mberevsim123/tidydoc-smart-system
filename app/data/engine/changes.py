"""The change log, and the proof that it tells the whole truth."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

import pandas as pd

from .kinds import Kind, each
from .schema import ColumnProfile, Schema
from .values import is_empty, read_amount, squeeze


class How(StrEnum):
    AUTOMATIC = "automatic"
    APPROVED = "approved"  # the user accepted a suggestion
    TYPED = "typed"  # the user wrote the value


@dataclass(frozen=True)
class ChangeGroup:
    """Changes made together, which can be undone together."""

    id: int
    check: str
    reason: str
    how: How
    cells: pd.DataFrame  # index: permanent row number; "old" and "new", or only "old" for removed rows
    column: str | None = None  # None: these rows were removed

    @property
    def removes_rows(self) -> bool:
        return self.column is None


class DoesNotBalance(Exception):
    """The result cannot be explained by the change log. It must not be delivered. Names no values."""


def reconcile(
    original: pd.DataFrame, current: pd.DataFrame, groups: list[ChangeGroup], schema: Schema
) -> None:
    """Replays the log on the original and compares the outcome with the result, cell by cell."""
    replayed = original.copy()
    removed: set[int] = set()
    for group in groups:
        rows = set(group.cells.index)
        if not rows <= set(original.index):
            raise DoesNotBalance("the log names a row that does not exist")
        if group.removes_rows:
            if rows & removed:
                raise DoesNotBalance("a row was removed twice")
            removed |= rows
            continue
        if not (replayed.loc[group.cells.index, group.column] == group.cells["old"]).all():
            raise DoesNotBalance("an old value in the log is not what was there")
        replayed.loc[group.cells.index, group.column] = group.cells["new"]
    if len(original) != len(current) + len(removed) or set(original.index) != set(current.index) | removed:
        raise DoesNotBalance("rows are missing or were added")
    if list(original.columns) != list(current.columns):
        raise DoesNotBalance("columns are missing or were added")
    if not replayed.loc[current.index].equals(current):
        raise DoesNotBalance("a cell changed without an entry in the log")
    _check_amounts(groups, schema)
    _check_locks(groups, schema)


def _check_amounts(groups: list[ChangeGroup], schema: Schema) -> None:
    """A total may only change through something that the user approved."""
    money = {c.id for c in schema.columns if c.kind in (Kind.MONEY, Kind.NUMBER)}
    has_money = any(c.kind == Kind.MONEY for c in schema.columns)
    for group in groups:
        if group.how != How.AUTOMATIC:
            continue
        if group.removes_rows and has_money:
            raise DoesNotBalance("a row with an amount was removed without approval")
        if group.column in money and _value(group.cells["old"]) != _value(group.cells["new"]):
            raise DoesNotBalance("an amount changed without approval")


def _check_locks(groups: list[ChangeGroup], schema: Schema) -> None:
    """Bank data: not even an approval can change a value or remove a row."""
    for group in groups:
        if group.removes_rows:
            if schema.rows_locked:
                raise DoesNotBalance("a locked row was removed")
        elif (column := schema.column(group.column)).locked and not keeps_value(group.cells, column).all():
            raise DoesNotBalance("a locked value changed")


def keeps_value(cells: pd.DataFrame, column: ColumnProfile) -> pd.Series:
    """True where old and new say the same. Only numbers may look different: an account 0123 is not 123."""
    is_number = column.kind in (Kind.MONEY, Kind.NUMBER)

    def meaning(text: str) -> tuple[str, object]:
        if is_empty(text):
            return ("empty", None)
        amount = read_amount(text) if is_number else None
        return ("amount", amount.value) if amount else ("text", squeeze(text))

    same = [meaning(old) == meaning(new) for old, new in zip(cells["old"], cells["new"], strict=True)]
    return pd.Series(same, index=cells.index, dtype=bool)


def _value(values: pd.Series) -> list[Decimal | None]:
    return [None if amount is None else amount.value for amount in each(values, read_amount).astype(object).where(
        lambda s: s.notna(), None)]  # fmt: skip
