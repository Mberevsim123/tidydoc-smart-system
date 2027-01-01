"""One file being cleaned: run, decide, check again, undo.

The uploaded table is never touched. The session works on a copy and can explain every difference.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cached_property

import pandas as pd

from .changes import ChangeGroup, How, reconcile
from .checks import GENERAL_CHECKS, Check, Context
from .findings import Finding, Fix
from .quality import Quality, measure
from .schema import Schema
from .table import Table

MAX_PASSES = 5


class NoSuchThing(Exception):
    """A suggestion, group or cell that is not (or no longer) there."""


@dataclass(frozen=True)
class Review:
    before: Quality | None
    after: Quality | None
    fixed: list[ChangeGroup]
    suggested: list[Finding]
    unknown: list[Finding]


class CleaningSession:
    def __init__(self, table: Table, schema: Schema, checks: Sequence[Check] = GENERAL_CHECKS) -> None:
        self.original = table.frame[[c.id for c in schema.columns]]
        self.schema = schema
        self.groups: list[ChangeGroup] = []
        self._checks = checks
        self._frame = self.original.copy()
        self._removed = pd.Series(False, index=self._frame.index)
        # What the user said no to: (check, column) -> row -> the value it was about.
        self._declined: dict[tuple[str, str | None], pd.Series] = {}
        self._next_id = 1

    @property
    def current(self) -> pd.DataFrame:
        return self._frame[~self._removed]

    # ---- cleaning ------------------------------------------------------------------------------

    def run(self) -> Review:
        """Makes every certain fix, until there is none left, and reports what remains."""
        for _ in range(MAX_PASSES):
            fixed = False
            findings: list[Finding] = []
            for check in self._checks:
                for finding in self._ask(check):
                    findings.append(finding)
                    if finding.fix is Fix.SAFE:
                        self._apply(finding, How.AUTOMATIC)
                        fixed = True
            if not fixed:
                return self._report(findings)  # nothing changed since they were found
        return self.review()

    def review(self) -> Review:
        return self._report(self._all_findings())

    def _all_findings(self) -> Iterable[Finding]:
        return (finding for check in self._checks for finding in self._ask(check))

    def _report(self, findings: Iterable[Finding]) -> Review:
        suggested, unknown = self._sort(findings)
        reconcile(self.original, self.current, self.groups, self.schema)
        return Review(self._before, self.measure(), list(self.groups), suggested, unknown)

    def measure(self) -> Quality | None:
        return measure(self.current, self.schema, self.original, self._removed.index[self._removed])

    @cached_property
    def _before(self) -> Quality | None:
        return measure(self.original, self.schema)

    @staticmethod
    def _sort(findings: Iterable[Finding]) -> tuple[list[Finding], list[Finding]]:
        """Each cell appears once: with a suggestion if there is one, otherwise as unknown."""
        suggested: list[Finding] = []
        unknown: list[Finding] = []
        taken: dict[str | None, pd.Index] = {}
        for finding in findings:
            if finding.fix is Fix.SAFE:
                continue
            seen = taken.get(finding.column, pd.Index([], dtype="int64"))
            fresh = finding.cells.index.difference(seen, sort=False)
            if len(fresh):
                (suggested if finding.fix is Fix.SUGGESTED else unknown).append(finding.only(fresh))
                taken[finding.column] = seen.union(fresh)
        return suggested, unknown

    def _ask(self, check: Check) -> Iterable[Finding]:
        for finding in check.find(Context(self.current, self.original, self.schema)):
            no = self._declined.get((finding.check, finding.column))
            if no is None:
                yield finding
                continue
            cells = finding.cells
            said_no = cells.index.isin(no.index) & (cells["old"] == no.reindex(cells.index)).to_numpy()
            if not said_no.all():
                yield finding.only(cells.index[~said_no])

    # ---- decisions -----------------------------------------------------------------------------

    def accept(self, key: str, rows: Sequence[int] | None = None) -> ChangeGroup:
        return self._apply(self._suggestion(key, rows), How.APPROVED)

    def decline(self, key: str, rows: Sequence[int] | None = None) -> None:
        finding = self._suggestion(key, rows, also_unknown=True)
        self._say_no(finding.check, finding.column, finding.cells["old"])

    def write(self, row: int, column: str, value: str) -> ChangeGroup:
        """The user knows better and types the value."""
        if row not in self.current.index or column not in self._frame.columns:
            raise NoSuchThing("That cell is not in the table.")
        old = self._frame.at[row, column]
        if old == value:
            raise NoSuchThing("That is already the value.")
        cells = pd.DataFrame({"old": [old], "new": [value]}, index=[row], dtype="str")
        return self._record("typed", "Typed by you", How.TYPED, cells, column)

    def undo(self, group_id: int) -> None:
        """Puts the old values back. Later changes to the same cells were built on them, so they go too.

        What was undone is remembered, so that the next run does not simply do it again.
        """
        target = next((g for g in self.groups if g.id == group_id), None)
        if target is None:
            raise NoSuchThing("That group of changes is no longer there.")
        rows = target.cells.index
        if target.removes_rows:
            self._removed.loc[rows] = False
            self._say_no(target.check, None, target.cells["old"])
            self.groups.remove(target)
            return
        self._frame.loc[rows, target.column] = target.cells["old"]
        self._say_no(target.check, target.column, target.cells["old"])
        kept: list[ChangeGroup] = []
        for group in self.groups:
            if group.id > group_id and group.column == target.column:
                left = group.cells[~group.cells.index.isin(rows)]
                if len(left):
                    kept.append(
                        ChangeGroup(group.id, group.check, group.reason, group.how, left, group.column)
                    )
            elif group.id != group_id:
                kept.append(group)
        self.groups = kept

    # ---- helpers -------------------------------------------------------------------------------

    def _suggestion(self, key: str, rows: Sequence[int] | None, also_unknown: bool = False) -> Finding:
        suggested, unknown = self._sort(self._all_findings())
        found = next((f for f in suggested + (unknown if also_unknown else []) if f.key == key), None)
        if found is None:
            raise NoSuchThing("That suggestion is no longer there.")
        if rows is None:
            return found
        if not rows or not set(rows) <= set(found.cells.index):
            raise NoSuchThing("That row is not part of this suggestion.")
        return found.only(pd.Index(rows))

    def _apply(self, finding: Finding, how: How) -> ChangeGroup:
        cells = finding.cells[["old"] if finding.removes_rows else ["old", "new"]]
        return self._record(finding.check, finding.title, how, cells, finding.column)

    def _record(
        self, check: str, reason: str, how: How, cells: pd.DataFrame, column: str | None
    ) -> ChangeGroup:
        group = ChangeGroup(self._next_id, check, reason, how, cells, column)
        self._next_id += 1
        if column is None:
            self._removed.loc[cells.index] = True
        else:
            self._frame.loc[cells.index, column] = cells["new"]
        self.groups.append(group)
        return group

    def _say_no(self, check: str, column: str | None, old: pd.Series) -> None:
        before = self._declined.get((check, column))
        both = old if before is None else pd.concat([before.drop(old.index, errors="ignore"), old])
        self._declined[check, column] = both
