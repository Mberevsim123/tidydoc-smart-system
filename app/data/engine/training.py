"""Prepares clean data for training a model. It tidies names and types, and reports the rest.

It never fills gaps, scales numbers or turns words into codes: those are decisions for the person who trains.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

import pandas as pd

from .comparing import comparable
from .kinds import KINDS, Kind, each
from .privacy import is_secret
from .schema import ColumnProfile, Schema, hint
from .values import is_empty, read_amount, read_date

_PERSONAL = hint("names?", "surname", "address", "dob", "birth", "birthday", "phones?", "mobile", "e-?mails?", "passport",
                 "next of kin", "religion", "tribe", "genotype", "blood group")  # fmt: skip
TYPES = {Kind.MONEY: "number", Kind.NUMBER: "number", Kind.DATE: "date", Kind.CATEGORY: "category", Kind.STATE: "category",
         Kind.IDENTIFIER: "code"}  # fmt: skip
MOST_CLASSES = 50


def is_personal(column: ColumnProfile) -> bool:
    return (
        column.kind in (Kind.PHONE, Kind.EMAIL) or is_secret(column) or bool(_PERSONAL.search(column.plain))
    )


@dataclass(frozen=True)
class TrainingSet:
    header: list[str]
    frame: pd.DataFrame
    report: dict  # no cell values, except the names of the classes


def prepare(
    frame: pd.DataFrame, schema: Schema, leave_out: set[str], target: str | None = None
) -> TrainingSet:
    """``leave_out`` and ``target`` are column ids."""
    kept = [c for c in schema.columns if c.id not in leave_out]
    header = _names(kept)
    ready, described = {}, []
    for column, name in zip(kept, header, strict=True):
        values, odd, unit = _consistent(frame[column.id], column)
        ready[column.id] = values
        filled = values[values != ""]
        described.append({
            "name": name, "was": column.name, "type": TYPES.get(column.kind, "text"), "missing": int((values == "").sum()),
            "constant": filled.nunique() <= 1, "odd": odd, "unit": unit, "personal": is_personal(column),
        })  # fmt: skip
    out = pd.DataFrame(ready, index=frame.index, columns=[c.id for c in kept], dtype="str")
    report = {"rows": len(out), "columns": described, "left_out": [c.name for c in schema.columns if c.id in leave_out],
              "duplicates": int(comparable(out).duplicated().sum()) if kept else 0}  # fmt: skip
    if target in out:
        report["target"] = _balance(out[target], header[[c.id for c in kept].index(target)])
    return TrainingSet(header, out, report)


def _names(columns: list[ColumnProfile]) -> list[str]:
    names: list[str] = []
    for position, column in enumerate(columns, 1):
        plain = unicodedata.normalize("NFKD", column.plain.replace("₦", " naira ").replace("%", " percent "))
        name = re.sub(r"[^a-z0-9]+", "_", plain.encode("ascii", "ignore").decode().lower()).strip("_")[:60]
        name = name or f"column_{position}"
        name = f"c_{name}" if name[0].isdigit() else name
        unique, copy = name, 2
        while unique in names:
            unique, copy = f"{name}_{copy}", copy + 1
        names.append(unique)
    return names


def _consistent(values: pd.Series, column: ColumnProfile) -> tuple[pd.Series, int, str | None]:
    """(values in one form, how many do not fit, the currency). What does not fit stays as it is and is counted."""
    filled = values[~each(values, is_empty).astype(bool)]
    out = values.where(values.index.isin(filled.index), "")
    unit = None
    if column.kind in (Kind.MONEY, Kind.NUMBER):
        amounts = each(filled, read_amount)
        signs = {a.sign for a in amounts.dropna().unique()} - {None, "CR/DR"}
        naira = {"₦", "NGN", "N", "naira"}
        unit = "NGN" if signs and signs <= naira else next(iter(signs)) if len(signs) == 1 else None
        if len(signs) > 1 and not signs <= naira:
            return out, len(filled), "mixed currencies"  # dropping the signs would mix dollars with naira
        new = each(filled, lambda v: format(a.value, "f") if (a := read_amount(v)) else None)
    elif column.kind is Kind.DATE:
        order = KINDS[Kind.DATE].order(filled)

        def iso(text: str) -> str | None:
            reading = read_date(text)
            if reading is None or not reading.possible or (reading.ambiguous and order is None):
                return None
            return reading.iso(month_first=order == "month")

        new = each(filled, iso)
    else:
        return out, int((~KINDS.get(column.kind, KINDS[Kind.TEXT]).valid(filled)).sum()), None
    good = new.dropna().astype("str")
    out.loc[good.index] = good
    return out, len(filled) - len(good), unit


def _balance(values: pd.Series, name: str) -> dict:
    counts = values[values != ""].value_counts()
    classes = [[str(label)[:80], int(count)] for label, count in counts.head(MOST_CLASSES).items()]
    smallest = float(counts.min() / counts.sum()) if len(counts) else 0.0
    return {"name": name, "classes": classes if len(counts) <= MOST_CLASSES else [], "different": len(counts),
            "missing": int((values == "").sum()), "unbalanced": 1 < len(counts) <= MOST_CLASSES and smallest < 0.1}  # fmt: skip


def describe(report: dict) -> str:
    """The report as plain text, to travel with the data."""
    lines = ["Data prepared with TidyDoc for AI training", "", f"Rows: {report['rows']:,}",
             f"Repeated rows: {report['duplicates']:,}", "", "Columns"]  # fmt: skip
    for c in report["columns"]:
        notes = [f"{c['missing']:,} missing"]
        notes += [f"in {c['unit']}"] if c["unit"] else []
        notes += [f"{c['odd']:,} values do not fit this type and were left as they are"] if c["odd"] else []
        notes += ["always the same value, so a model learns nothing from it"] if c["constant"] else []
        notes += ["personal data"] if c["personal"] else []
        lines.append(f"- {c['name']} ({c['type']}): {'; '.join(notes)}")
    if report["left_out"]:
        lines += ["", "Left out by you: " + ", ".join(report["left_out"])]
    if target := report.get("target"):
        lines += [
            "",
            f"Target: {target['name']}, {target['different']:,} different values, {target['missing']:,} missing",
        ]
        lines += [f"- {label}: {count:,}" for label, count in target["classes"]]
        lines += ["The smallest class has less than 10% of the rows."] if target["unbalanced"] else []
    lines += ["", "Not done, because these are your decisions: missing values were not filled, numbers were not scaled, and",
              "words were not turned into codes. Cells that a spreadsheet would run as a formula begin with an apostrophe.",
              "Quality measures whether data is complete, valid, consistent and unique, not whether it is true.", ""]  # fmt: skip
    return "\n".join(lines)
