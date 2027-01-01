from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass

import pandas as pd

from ..findings import Finding, Fix
from ..kinds import Kind, each
from ..schema import ColumnProfile, Schema
from ..values import is_empty


@dataclass(frozen=True)
class Context:
    """What a check may look at. ``frame`` is the table as it is now, ``original`` as it was uploaded."""

    frame: pd.DataFrame
    original: pd.DataFrame
    schema: Schema

    def filled(self, profile: ColumnProfile) -> pd.Series:
        return self._filled(self.frame[profile.id])

    def filled_originally(self, profile: ColumnProfile) -> pd.Series:
        return self._filled(self.original[profile.id])

    def of_kind(self, *kinds: Kind) -> list[ColumnProfile]:
        return [c for c in self.schema.columns if c.kind in kinds]

    def named(self, name: re.Pattern[str], *kinds: Kind) -> list[ColumnProfile]:
        """Of any kind if none is given."""
        return [c for c in (self.of_kind(*kinds) if kinds else self.schema.columns) if name.search(c.plain)]

    def one(self, name: re.Pattern[str], *kinds: Kind) -> ColumnProfile | None:
        return next(iter(self.named(name, *kinds)), None)

    @staticmethod
    def _filled(values: pd.Series) -> pd.Series:
        return values[~each(values, is_empty).astype(bool)]


class Check(ABC):
    """Finds one sort of problem. To add a check: extend this and add it to GENERAL_CHECKS or to a profile."""

    name: str
    counts_as_invalid = False  # True: what it flags lowers the score

    @abstractmethod
    def find(self, context: Context) -> Iterator[Finding]: ...

    def change(self, fix: Fix, title: str, old: pd.Series, new: pd.Series, profile: ColumnProfile,
               detail: str = "") -> Iterator[Finding]:  # fmt: skip
        """Proposes ``new`` for those rows where it differs. Yields nothing if there is none."""
        old = old.loc[new.index]
        different = new[new != old]
        if len(different):
            cells = pd.DataFrame({"old": old.loc[different.index], "new": different})
            yield Finding(self.name, fix, title, cells, profile.id, detail)

    def flag(self, title: str, old: pd.Series, column: str | None, detail: str = "") -> Iterator[Finding]:
        if len(old):
            yield Finding(self.name, Fix.UNKNOWN, title, pd.DataFrame({"old": old}), column, detail)

    def remove(self, fix: Fix, title: str, like: pd.Series, detail: str = "") -> Iterator[Finding]:
        """Proposes to take rows out. ``like`` gives the row that each one repeats, or -1."""
        if len(like):
            cells = pd.DataFrame({"old": "", "like": like.astype("int64")}, index=like.index)
            yield Finding(self.name, fix, title, cells, None, detail, removes_rows=True)
