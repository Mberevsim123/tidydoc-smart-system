"""One file being cleaned: run, decide, check again, undo.

The uploaded table is never touched. The session works on a copy and can explain every difference.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import Literal

import pandas as pd

from .changes import ChangeGroup, How, keeps_value, reconcile
from .checks import GENERAL_CHECKS, Check, Context
from .findings import Finding, Fix
from .quality import Quality, measure
from .schema import Schema
from .table import Table

MAX_PASSES = 5


class Locked(Exception):
    """Bank data may not be edited here. The message is for the user."""


class NoSuchThing(Exception):
    """A suggestion, group or cell that is not (or no longer) there."""


@dataclass(frozen=True)
class Decision:
    """One thing the user decided. Without ``rows`` it is about everything left in that group."""

    action: Literal["accept", "decline", "write", "undo"]
    key: str = ""
    rows: tuple[int, ...] | None = None
    column: str = ""
    value: str = ""
    group: int = 0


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
        excused = self._removed.index[self._removed]
        return measure(self.current, self.schema, self.original, excused, self._faults)

    @cached_property
    def _before(self) -> Quality | None:
        return measure(self.original, self.schema, faults=self._faults)

    def _faults(self, frame: pd.DataFrame) -> dict[str, set[int]]:
        found: dict[str, set[int]] = {}
        for check in self._checks:
            if check.counts_as_invalid:
                for finding in check.find(Context(frame, self.original, self.schema)):
                    found.setdefault(finding.column, set()).update(finding.cells.index)
        return found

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
        for raw in check.find(Context(self.current, self.original, self.schema)):
            finding = self._within_locks(raw)
            if finding is None:
                continue
            no = self._declined.get((finding.check, finding.column))
            if no is None:
                yield finding
                continue
            cells = finding.cells
            said_no = cells.index.isin(no.index) & (cells["old"] == no.reindex(cells.index)).to_numpy()
            if not said_no.all():
                yield finding.only(cells.index[~said_no])

    def _within_locks(self, finding: Finding) -> Finding | None:
        """Holds for every check, so that no check has to remember it."""
        if finding.removes_rows and self.schema.rows_locked:
            return Finding(
                finding.check, Fix.UNKNOWN, finding.title, finding.cells[["old"]], None, finding.detail
            )
        if finding.column is None or finding.fix is Fix.UNKNOWN:
            return finding
        column = self.schema.column(finding.column)
        if not column.locked:
            return finding
        if finding.fix is Fix.SUGGESTED:
            return None  # whatever is wrong there is still flagged
        same = keeps_value(finding.cells, column)
        return finding.only(finding.cells.index[same]) if same.any() else None

    # ---- decisions -----------------------------------------------------------------------------

    def decide(self, decisions: Sequence[Decision]) -> int:
        """Applies many decisions, looking for the problems only once. Returns how many no longer fitted.

        What was said about single rows counts before what was said about their whole group.
        """
        missed = 0
        for decision in sorted((d for d in decisions if d.action == "undo"), key=lambda d: -d.group):
            try:
                self.undo(decision.group)
            except NoSuchThing:
                missed += 1
        rest = [d for d in decisions if d.action != "undo"]
        if not rest:
            return missed
        suggested, unknown = self._sort(self._all_findings())
        found = {f.key: f for f in (*suggested, *unknown)}
        typed: dict[str, dict[int, str]] = {}
        for decision in (d for d in rest if d.action == "write"):
            row = decision.rows[0] if decision.rows else -1
            try:
                self._check_writable(row, decision.column, decision.value)
                typed.setdefault(decision.column, {})[row] = decision.value
            except (NoSuchThing, Locked):
                missed += 1
        chosen: dict[str, dict[int, str]] = {}  # key -> row -> accept or decline
        for decision in sorted((d for d in rest if d.action != "write"), key=lambda d: d.rows is None):
            finding = found.get(decision.key)
            if finding is None or (decision.action == "accept" and finding.fix is not Fix.SUGGESTED):
                missed += 1
                continue
            rows = (
                finding.cells.index
                if decision.rows is None
                else finding.cells.index.intersection(decision.rows)
            )
            missed += not len(rows)
            answers = chosen.setdefault(decision.key, {})
            for row in rows:
                if row not in typed.get(finding.column, {}):
                    answers.setdefault(row, decision.action)
        for column, values in typed.items():
            rows = pd.Index(list(values))
            cells = pd.DataFrame(
                {"old": self._frame.loc[rows, column], "new": list(values.values())}, index=rows, dtype="str"
            )
            self._record("typed", "Typed by you", How.TYPED, cells, column)
        for key, answers in chosen.items():
            finding = found[key]
            yes = pd.Index([row for row, answer in answers.items() if answer == "accept"])
            no = pd.Index([row for row, answer in answers.items() if answer == "decline"])
            if len(no):
                self._say_no(finding.check, finding.column, finding.cells.loc[no, "old"])
            if len(yes):
                self._apply(finding.only(yes), How.APPROVED)
        return missed

    def accept(self, key: str, rows: Sequence[int] | None = None) -> ChangeGroup:
        return self._apply(self._suggestion(key, rows), How.APPROVED)

    def decline(self, key: str, rows: Sequence[int] | None = None) -> None:
        finding = self._suggestion(key, rows, also_unknown=True)
        self._say_no(finding.check, finding.column, finding.cells["old"])

    def write(self, row: int, column: str, value: str) -> ChangeGroup:
        """The user knows better and types the value."""
        self._check_writable(row, column, value)
        cells = pd.DataFrame({"old": [self._frame.at[row, column]], "new": [value]}, index=[row], dtype="str")
        return self._record("typed", "Typed by you", How.TYPED, cells, column)

    def _check_writable(self, row: int, column: str, value: str) -> None:
        if row not in self.current.index or column not in self._frame.columns:
            raise NoSuchThing("That cell is not in the table.")
        if self.schema.column(column).locked:
            raise Locked("Values in bank data cannot be changed here. Correct them at the source.")
        if self._frame.at[row, column] == value:
            raise NoSuchThing("That is already the value.")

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

    # ---- keeping it for later ------------------------------------------------------------------

    def to_json(self) -> dict:
        """Everything that was done and refused. Together with the original table it gives this session back."""
        groups = [{"id": g.id, "check": g.check, "reason": g.reason, "how": g.how, "column": g.column,
                   "rows": g.cells.index.tolist(), **{c: g.cells[c].tolist() for c in g.cells.columns}}
                  for g in self.groups]  # fmt: skip
        declined = [
            [check, column, old.index.tolist(), old.tolist()]
            for (check, column), old in self._declined.items()
        ]
        return {"groups": groups, "declined": declined, "next_id": self._next_id}

    def restore(self, saved: dict) -> None:
        for item in saved["groups"]:
            cells = pd.DataFrame(
                {c: item[c] for c in ("old", "new") if c in item}, index=item["rows"], dtype="str"
            )
            self._next_id = item["id"]
            self._record(item["check"], item["reason"], How(item["how"]), cells, item["column"])
        for check, column, rows, old in saved["declined"]:
            self._declined[check, column] = pd.Series(old, index=rows, dtype="str")
        self._next_id = saved["next_id"]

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
