from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

import pandas as pd


class Fix(StrEnum):
    SAFE = "safe"  # only one correct answer: done automatically and logged
    SUGGESTED = "suggested"  # probably right: waits for the user
    UNKNOWN = "unknown"  # cannot be worked out: flagged, the value stays


@dataclass(frozen=True)
class Finding:
    """One problem in one column (or in whole rows), with every place where it occurs."""

    check: str
    fix: Fix
    title: str  # plain words for the user; never contains a cell value unless it is the proposal itself
    cells: pd.DataFrame  # index: permanent row number. Columns: "old", and "new" if there is a proposal
    column: str | None = None  # None: about whole rows
    detail: str = ""
    removes_rows: bool = False

    @property
    def key(self) -> str:
        """The same problem keeps the same key from one run to the next."""
        return "|".join((self.check, self.column or "", self.detail))

    def only(self, rows: pd.Index) -> Finding:
        return Finding(self.check, self.fix, self.title, self.cells.loc[rows], self.column, self.detail,
                       self.removes_rows)  # fmt: skip
