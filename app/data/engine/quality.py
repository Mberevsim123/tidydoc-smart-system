"""The Data quality score: is the data complete, valid, consistent and unique? Not: is every fact true?

With N cells and R rows in the original table:

    completeness = 100 x (1 - missing cells / N)        a cell in an optional column is never missing by being blank
    validity     = 100 x (1 - invalid cells / N)
    consistency  = 100 x (1 - inconsistent cells / N)
    uniqueness   = 100 x (1 - repeated rows / R)
    overall      = 0.35 completeness + 0.30 validity + 0.20 consistency + 0.15 uniqueness

Every cell counts as one thing at most: missing, invalid or inconsistent. Missing weighs the most.

Later scores are compared with the ``original`` table. A value that was there and is gone counts as missing, even in an
optional column, and a row that was removed without an accepted reason counts as missing entirely. Those values also still
take part in every comparison. Deleting something difficult can therefore never raise the score.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Collection
from dataclasses import dataclass

import pandas as pd

from .comparing import comparable
from .kinds import each
from .schema import Schema, kind_of
from .values import is_empty

# Column -> rows that a data profile found wrong, such as a balance that does not add up.
Faults = Callable[[pd.DataFrame], dict[str, set[int]]]
WEIGHTS = {"completeness": 0.35, "validity": 0.30, "consistency": 0.20, "uniqueness": 0.15}


@dataclass(frozen=True)
class Quality:
    completeness: float
    validity: float
    consistency: float
    uniqueness: float
    overall: float
    cells: int
    rows: int
    missing: int
    invalid: int
    inconsistent: int
    repeated: int


@dataclass(frozen=True)
class Defects:
    """One True/False per cell, same shape as the table. Used for the score and to point at the cells."""

    missing: pd.DataFrame
    invalid: pd.DataFrame
    inconsistent: pd.DataFrame
    repeated: pd.Series


def measure(frame: pd.DataFrame, schema: Schema, original: pd.DataFrame | None = None,
            excused: Collection[int] = (), faults: Faults | None = None) -> Quality | None:  # fmt: skip
    """``excused`` lists rows that were removed for an accepted reason, such as an approved duplicate.

    None if there is nothing to measure.
    """
    return score(find_defects(frame, schema, original, excused, faults))


def find_defects(frame: pd.DataFrame, schema: Schema, original: pd.DataFrame | None = None,
                 excused: Collection[int] = (), faults: Faults | None = None) -> Defects:  # fmt: skip
    frame, lost = _with_lost_values(frame, schema, original, excused)
    missing, invalid, inconsistent = {}, {}, {}
    faulty = (
        faults(frame) if faults else {}
    )  # judged with lost values put back, so that deleting hides nothing
    for profile in schema.columns:
        values = frame[profile.id]
        blank = each(values, is_empty).astype(bool)
        gone = lost[profile.id]
        judged = kind_of(profile).judge(values[~blank])
        missing[profile.id] = gone if profile.optional else blank | gone
        wrong = judged.invalid.reindex(values.index, fill_value=False)
        wrong |= ~blank & values.index.isin(list(faulty.get(profile.id, ())))
        invalid[profile.id] = wrong & ~gone
        inconsistent[profile.id] = (
            judged.inconsistent.reindex(values.index, fill_value=False) & ~gone & ~wrong
        )
    shape = {"index": frame.index, "columns": [c.id for c in schema.columns]}
    return Defects(pd.DataFrame(missing, **shape), pd.DataFrame(invalid, **shape),
                   pd.DataFrame(inconsistent, **shape), _repeated(frame, schema))  # fmt: skip


def _with_lost_values(frame: pd.DataFrame, schema: Schema, original: pd.DataFrame | None,
                      excused: Collection[int]) -> tuple[pd.DataFrame, pd.DataFrame]:  # fmt: skip
    ids = [c.id for c in schema.columns]
    if original is None:
        return frame[ids], pd.DataFrame(False, index=frame.index, columns=ids)
    rows = original.index[original.index.isin(frame.index) | ~original.index.isin(list(excused))]
    before = original.loc[rows, ids]
    current = frame.reindex(index=rows, columns=ids).fillna("")
    lost = current.apply(_blank) & ~before.apply(_blank)
    return current.mask(lost, before), lost


def _blank(values: pd.Series) -> pd.Series:
    return each(values, is_empty).astype(bool)


def _repeated(frame: pd.DataFrame, schema: Schema) -> pd.Series:
    """Rows that say the same as an earlier row, or use its unique number again."""
    if frame.empty or not schema.columns:
        return pd.Series(False, index=frame.index)
    tidy = comparable(frame)
    repeated = tidy.duplicated() & (tidy != "").any(axis=1)
    for profile in schema.columns:
        if profile.unique:
            repeated |= tidy[profile.id].duplicated() & (tidy[profile.id] != "")
    return repeated


def score(defects: Defects) -> Quality | None:
    rows, columns = defects.missing.shape
    cells = rows * columns
    if not cells:
        return None
    counts = [int(d.to_numpy().sum()) for d in (defects.missing, defects.invalid, defects.inconsistent)]
    repeated = int(defects.repeated.sum())
    exact = [1 - c / cells for c in counts] + [1 - repeated / rows]
    overall = math.fsum(w * part for w, part in zip(WEIGHTS.values(), exact, strict=True))
    # Counts decide whether it is perfect, not the floating-point sum.
    perfect = not any(counts) and not repeated
    return Quality(*(_shown(part) for part in exact), 100.0 if perfect else min(_shown(overall), 99.9),
                   cells, rows, *counts, repeated)  # fmt: skip


def _shown(part: float) -> float:
    """Rounded down, so that 100 is only ever shown when nothing at all is wrong."""
    return math.floor(round(part * 1000, 6)) / 10
