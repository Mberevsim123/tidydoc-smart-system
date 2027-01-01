"""Turns a review into what the screens show. Secret numbers are masked here, before anything is stored for a screen."""

from __future__ import annotations

from dataclasses import asdict

import pandas as pd

from .engine.findings import Finding
from .engine.privacy import is_secret, shown
from .engine.profiles import PROFILES
from .engine.quality import Quality
from .engine.session import CleaningSession, Review
from .engine.table import Table
from .engine.training import is_personal
from .engine.values import is_empty

SAMPLES = 3
LONGEST = 200


class Presenter:
    def __init__(self, table: Table, session: CleaningSession, review: Review, profile: str) -> None:
        self._table, self._session, self._review, self._profile = table, session, review, profile
        self._columns = {c.id: c for c in session.schema.columns}
        self._file_row = table.source_rows.to_dict()
        self._labels = self._label_rows()

    def summary(self) -> dict:
        review, session = self._review, self._session
        return {
            "before": self._quality(review.before), "after": self._quality(review.after),
            "rows": len(session.original), "rows_now": len(session.current), "rows_left_out": len(self._table.skipped),
            "notes": asdict(self._table.notes), "profile": self._profile,
            "profiles": [[p.key, p.title] for p in PROFILES.values()],
            "columns": [{"id": c.id, "name": c.name, "kind": c.kind, "optional": c.optional, "locked": c.locked,
                         "secret": is_secret(c), "personal": is_personal(c)} for c in session.schema.columns],
            "fixed": [self._group(str(g.id), g.reason, g.column, g.cells, g.removes_rows) | {"how": g.how}
                      for g in review.fixed],
            "suggested": [self._finding(f) for f in review.suggested],
            "unknown": [self._finding(f) for f in review.unknown],
        }  # fmt: skip

    def items(self) -> dict:
        """list -> key -> parallel lists, one entry for each place."""
        review = self._review
        return {
            "fixed": {
                str(g.id): self._places(g.column, g.cells, labels=g.removes_rows) for g in review.fixed
            },
            "suggested": {f.key: self._places(f.column, f.cells) for f in review.suggested},
            "unknown": {f.key: self._places(f.column, f.cells) for f in review.unknown},
        }

    def _finding(self, finding: Finding) -> dict:
        return self._group(finding.key, finding.title, finding.column, finding.cells, finding.removes_rows)

    def _group(
        self, key: str, title: str, column: str | None, cells: pd.DataFrame, removes_rows: bool
    ) -> dict:
        first = self._places(column, cells.head(SAMPLES))
        return {"key": key, "title": title, "column": column, "name": self._columns[column].name if column else None,
                "count": len(cells), "removes_rows": removes_rows, "samples": first}  # fmt: skip

    def _places(self, column: str | None, cells: pd.DataFrame, labels: bool = True) -> dict:
        rows = cells.index.tolist()
        out = {"rows": rows, "file_rows": [self._file_row[row] for row in rows]}
        if column:
            out |= {
                side: self._show(column, cells[side].tolist()) for side in ("old", "new") if side in cells
            }
        if labels:
            out["label"] = [self._labels.get(row, "") for row in rows]
        if "like" in cells:
            like = cells["like"].tolist()
            out["like_row"] = [self._file_row.get(row) for row in like]
            out["like"] = [self._labels.get(row, "") for row in like]
        return out

    def _show(self, column: str, values: list[str]) -> list[str]:
        return [shown(value, self._columns[column])[:LONGEST] for value in values]

    def _label_rows(self) -> dict[int, str]:
        """The first filled cells of each row in question, so that the user recognises it."""
        findings = (*self._review.suggested, *self._review.unknown)
        groups = [f.cells for f in findings] + [g.cells for g in self._review.fixed if g.removes_rows]
        wanted: set[int] = set()
        for cells in groups:
            wanted.update(cells.index)
            if "like" in cells:
                wanted.update(cells["like"])
        rows = self._session.original.index.intersection(sorted(wanted))
        columns = list(self._columns)[:8]
        labels = {}
        for row, *values in self._session.original.loc[rows, columns].itertuples(name=None):
            filled = [(c, v) for c, v in zip(columns, values, strict=True) if not is_empty(v)][:4]
            labels[row] = " · ".join(shown(value, self._columns[c])[:60] for c, value in filled)
        return labels

    @staticmethod
    def _quality(quality: Quality | None) -> dict | None:
        names = ("overall", "completeness", "validity", "consistency", "uniqueness")
        return {name: getattr(quality, name) for name in names} if quality else None
