"""Checks that look at one value, or one column, at a time."""

from __future__ import annotations

import re
from collections.abc import Iterator

import numpy as np
import pandas as pd

from ..findings import Finding, Fix
from ..kinds import KINDS, Kind, each
from ..schema import kind_of
from ..values import EXCEL_ERRORS, is_empty, read_amount, repair_encoding, squeeze
from .base import Check, Context


class Spaces(Check):
    name = "spaces"

    def find(self, context: Context) -> Iterator[Finding]:
        for profile in context.schema.columns:
            values = context.frame[profile.id]
            yield from self.change(Fix.SAFE, "Extra spaces and invisible characters removed", values,
                                   each(values, squeeze).astype("str"), profile)  # fmt: skip


class EmptyWords(Check):
    """N/A, nil, -. Certain in most places; but "none" can be an answer, and "-" in a money column can mean zero."""

    name = "empty_words"
    _MAY_BE_AN_ANSWER = {"none", "nil", "?"}
    _MAY_BE_ZERO = {"nil", "-", "--", "---"}

    def find(self, context: Context) -> Iterator[Finding]:
        for profile in context.schema.columns:
            values = context.frame[profile.id]
            words = values[(values != "") & each(values, is_empty).astype(bool)]
            doubtful = (self._MAY_BE_ZERO if profile.kind in (Kind.MONEY, Kind.NUMBER)
                        else self._MAY_BE_AN_ANSWER if profile.kind in (Kind.TEXT, Kind.CATEGORY) else set())  # fmt: skip
            unsure = each(words, lambda v, d=doubtful: v.strip().lower() in d).astype(bool)
            for fix, some in ((Fix.SAFE, words[~unsure]), (Fix.SUGGESTED, words[unsure])):
                yield from self.change(fix, "Word that means “empty” cleared", some, pd.Series("", index=some.index, dtype="str"), profile,
                                       fix.value)  # fmt: skip


class BrokenLetters(Check):
    """ "JosÃ©" was saved in one alphabet and opened in another."""

    name = "broken_letters"

    def find(self, context: Context) -> Iterator[Finding]:
        for profile in context.schema.columns:
            values = context.filled(profile)
            better = each(values, repair_encoding)
            yield from self.change(Fix.SUGGESTED, "Broken letters repaired", values,
                                   better[better.notna()].astype("str"), profile)  # fmt: skip


class SameStyle(Check):
    """The same value, written like its neighbours. Each kind of column knows how."""

    name = "same_style"

    def find(self, context: Context) -> Iterator[Finding]:
        for profile in context.schema.columns:
            kind, values = kind_of(profile), context.filled(profile)
            valid = values[kind.valid(values)]
            yield from self.change(Fix.SAFE, kind.same_style_title, valid,
                                   kind.preferred(valid, context.filled_originally(profile)), profile)  # fmt: skip


class LikelySlips(Check):
    name = "likely_slips"

    def find(self, context: Context) -> Iterator[Finding]:
        for profile in context.schema.columns:
            values = context.filled(profile)
            for idea in kind_of(profile).suggestions(values, context.filled_originally(profile)):
                yield from self.change(Fix.SUGGESTED, idea.title, values, idea.new, profile, idea.detail)


class NameCapitals(Check):
    """AMINA BELLO among "Chinedu Okafor". A suggestion, because names such as McDonald have their own rules."""

    name = "name_capitals"
    _PERSON = re.compile(
        r"(?<![a-z])(?:sur|first|last|middle|other|full|customer|staff|employee|applicant)?\s?names?(?![a-z])",
        re.I,
    )
    _WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)?")

    def find(self, context: Context) -> Iterator[Finding]:
        for profile in context.of_kind(Kind.TEXT, Kind.CATEGORY):
            if not self._PERSON.search(profile.name.replace("_", " ")):
                continue
            values = context.filled(profile)
            one_case = each(values, lambda v: v.isupper() or v.islower()).astype(bool)
            if 0 < one_case.sum() < 0.5 * len(values):
                shouted = values[one_case]
                new = each(shouted, lambda v: self._WORD.sub(self._capitalise, v)).astype("str")
                yield from self.change(Fix.SUGGESTED, "Capitals as in the other names", shouted, new, profile)

    @staticmethod
    def _capitalise(found: re.Match[str]) -> str:
        word = found[0]
        return (
            word[:2].upper() + word[2:].capitalize() if word[1:2] in ("'", "’") else word.capitalize()
        )  # O'Brien


class ImpossibleValues(Check):
    """What is wrong and has no suggestion. Runs after all others."""

    name = "impossible"
    _SAY = {
        Kind.PHONE: "Not a complete phone number", Kind.EMAIL: "Not a complete email address",
        Kind.DATE: "Not a possible date", Kind.NUMBER: "Not a clear number", Kind.MONEY: "Not a clear amount",
        Kind.IDENTIFIER: "Digits lost in Excel (such as 2.03E+10)", Kind.STATE: "Not a Nigerian state",
    }  # fmt: skip

    def find(self, context: Context) -> Iterator[Finding]:
        for profile in context.schema.columns:
            values = context.filled(profile)
            wrong = values[~kind_of(profile).valid(values)]
            errors = each(wrong, lambda v: v.strip().lower() in EXCEL_ERRORS).astype(bool)
            yield from self.flag("Excel error instead of a value", wrong[errors], profile.id, "error")
            yield from self.flag(self._SAY.get(profile.kind, "Damaged letters"), wrong[~errors], profile.id)


class OpenDates(Check):
    """Dates in both orders in one column: 03/04/2026 could be either, and nothing in the file can tell."""

    name = "open_dates"

    def find(self, context: Context) -> Iterator[Finding]:
        for profile in context.of_kind(Kind.DATE):
            values = context.filled(profile)
            valid = values[KINDS[Kind.DATE].valid(values)]
            yield from self.flag(
                "Day and month could be swapped", valid[KINDS[Kind.DATE].unclear(valid)], profile.id
            )


class MissingValues(Check):
    name = "missing"

    def find(self, context: Context) -> Iterator[Finding]:
        for profile in context.schema.columns:
            if not profile.optional:
                values = context.frame[profile.id]
                yield from self.flag("Missing", values[each(values, is_empty).astype(bool)], profile.id)


class UnusualNumbers(Check):
    """Far outside the rest. Only pointed out: unusual is not wrong."""

    name = "unusual"
    ENOUGH = 20

    def find(self, context: Context) -> Iterator[Finding]:
        for profile in context.of_kind(Kind.NUMBER, Kind.MONEY):
            values = context.filled(profile)
            amounts = each(values, read_amount)
            amounts = amounts[amounts.notna()]
            if len(amounts) < self.ENOUGH:
                continue
            # Only for finding, never for the value itself, so a float is precise enough here.
            numbers = amounts.map(lambda a: float(a.value)).to_numpy(dtype=float)
            far = self._far_out(numbers)
            if (numbers > 0).all():  # prices and salaries are naturally lopsided
                far &= self._far_out(np.log10(numbers))
            yield from self.flag(
                "Very different from the other values", values.loc[amounts.index[far]], profile.id
            )

    @staticmethod
    def _far_out(numbers: np.ndarray) -> np.ndarray:
        low, high = np.percentile(numbers, [25, 75])
        reach = 3 * (high - low)
        return (
            (numbers < low - reach) | (numbers > high + reach)
            if reach
            else np.zeros(len(numbers), dtype=bool)
        )
