"""Checks that compare whole rows."""

from __future__ import annotations

import re
from collections.abc import Iterator
from decimal import Decimal

import pandas as pd
from rapidfuzz.distance import OSA
from rapidfuzz.fuzz import token_sort_ratio

from ..comparing import comparable
from ..findings import Finding, Fix
from ..kinds import Kind, each
from ..schema import ColumnProfile
from ..values import read_amount, squeeze
from .base import Check, Context


class RepeatedRows(Check):
    """Certain only if the row's own unique number is repeated too, and no money is involved.

    Two identical sales can both be real, and removing a row with an amount changes a total.
    """

    name = "repeated_rows"

    def find(self, context: Context) -> Iterator[Finding]:
        frame = comparable(context.frame[[c.id for c in context.schema.columns]])
        filled = (frame != "").any(axis=1)
        first = self._first_same(frame)
        again = first[(first != first.index) & filled]
        unique = [c.id for c in context.schema.columns if c.unique]
        numbered = (
            (frame.loc[again.index, unique] != "").any(axis=1) if unique else pd.Series(False, again.index)
        )
        certain = numbered & (not context.of_kind(Kind.MONEY))
        yield from self.remove(Fix.SAFE, "Exact copy of another row", again[certain], "certain")
        yield from self.remove(Fix.SUGGESTED, "Same as another row. Both can be real", again[~certain])
        for profile in context.schema.columns:
            if profile.unique:
                column = frame[profile.id]
                twice = column.duplicated(keep=False) & (column != "") & ~frame.index.isin(again.index)
                twice &= column.isin(column[twice][column[twice].duplicated()])  # besides the copies above
                yield from self.flag(f"The same {profile.name} on different rows",
                                     context.frame.loc[twice, profile.id], profile.id, "number")  # fmt: skip

    @staticmethod
    def _first_same(frame: pd.DataFrame) -> pd.Series:
        rows = pd.Series(frame.index, index=frame.index)
        return (
            rows.groupby([frame[c] for c in frame.columns], sort=False).transform("first")
            if len(frame)
            else rows
        )


class LookAlikes(Check):
    """The same person twice, with small differences. Compared inside small groups only, never all with all."""

    name = "look_alikes"
    LARGEST_GROUP = 40  # a phone shared by more rows is an office, not a person
    LONGEST_NAME = 100
    _NAME = re.compile(r"(?<![a-z])(?:full |customer |applicant |staff |employee )?names?(?![a-z])", re.I)

    def find(self, context: Context) -> Iterator[Finding]:
        names = next(
            (c for c in context.of_kind(Kind.TEXT) if self._NAME.search(c.name.replace("_", " "))), None
        )
        contacts = context.of_kind(Kind.PHONE, Kind.EMAIL)
        if names is None or not contacts:
            return
        whole = comparable(context.frame[[c.id for c in context.schema.columns]])
        people = whole[names.id]
        like: dict[int, int] = {}
        for contact in contacts:
            reach = self._contact(whole[contact.id], contact)
            usable = (people != "") & (people.str.len() <= self.LONGEST_NAME) & (reach != "")
            self._compare(people[usable], reach[usable], contact.kind == Kind.PHONE, like)
        copies = whole.index[whole.duplicated()]  # reported by RepeatedRows
        found = pd.Series({row: self._first(like, row) for row in sorted(like)}, dtype="int64")
        yield from self.remove(
            Fix.SUGGESTED, "Probably the same person as another row", found[~found.index.isin(copies)]
        )

    @staticmethod
    def _contact(values: pd.Series, profile: ColumnProfile) -> pd.Series:
        if profile.kind == Kind.EMAIL:
            return values
        return each(values, lambda v: d[-10:] if len(d := re.sub(r"\D", "", v)) >= 10 else "")

    def _compare(self, people: pd.Series, reach: pd.Series, is_phone: bool, like: dict[int, int]) -> None:
        """Same contact and a similar name; or nearly the same name and a phone number with one wrong digit."""
        name, way = people.to_dict(), reach.to_dict()

        def same_contact(one: int, two: int) -> bool:
            return token_sort_ratio(name[one], name[two]) >= 75

        def one_slip(one: int, two: int) -> bool:
            return OSA.distance(way[one], way[two]) <= 1 and token_sort_ratio(name[one], name[two]) >= 90

        groupings = [(reach, same_contact)]
        if is_phone:  # the wrong digit is either in the first part or in the last
            groupings += [
                (people.str[:3] + reach.str[-4:], one_slip),
                (people.str[:3] + reach.str[:6], one_slip),
            ]
        for groups, matches in groupings:
            shared = groups[groups.duplicated(keep=False)]
            for rows in shared.groupby(shared).groups.values():
                if len(rows) > self.LARGEST_GROUP:
                    continue
                for position, later in enumerate(rows):
                    if later not in like:
                        match = next(
                            (earlier for earlier in rows[:position] if matches(earlier, later)), None
                        )
                        if match is not None:
                            like[later] = match

    @staticmethod
    def _first(like: dict[int, int], row: int) -> int:
        while row in like:  # always leads to an earlier row, so it ends
            row = like[row]
        return row


class TotalRows(Check):
    """ "Total" at the bottom of a list is not one more customer. Still a suggestion: a shop may be called Total."""

    name = "total_rows"
    _TOTAL = re.compile(r"(?:grand |sub ?-?|overall )?totals?(?: amount)?:?", re.I)

    def find(self, context: Context) -> Iterator[Finding]:
        frame = context.frame
        says_total = pd.Series(False, index=frame.index)
        for profile in context.schema.columns:
            says_total |= each(frame[profile.id], lambda v: bool(self._TOTAL.fullmatch(squeeze(v)))).astype(
                bool
            )
        rows = frame.index[says_total]
        if len(rows) == 0 or len(rows) > max(3, 0.2 * len(frame)):
            return  # a word this frequent is a value, not a footer
        numbers = context.of_kind(Kind.NUMBER, Kind.MONEY)
        adds_up = [row for row in rows if any(self._adds_up(frame, c.id, row, says_total) for c in numbers)]
        others = rows.difference(adds_up)
        yield from self.remove(Fix.SUGGESTED, "Total of the rows above, not a record of its own",
                               pd.Series(-1, index=adds_up), "sum")  # fmt: skip
        yield from self.remove(Fix.SUGGESTED, "Looks like a total, not a record of its own",
                               pd.Series(-1, index=others))  # fmt: skip

    @staticmethod
    def _adds_up(frame: pd.DataFrame, column: str, row: int, totals: pd.Series) -> bool:
        amount = read_amount(frame.at[row, column])
        if amount is None or not amount.value:
            return False
        above = frame.loc[(frame.index < row) & ~totals, column]
        read = [read_amount(v) for v in above]
        return sum((a.value for a in read if a), Decimal(0)) == amount.value
