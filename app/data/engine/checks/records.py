"""Checks that know what columns mean. Profiles choose them and tell them which columns to look at.

All of them only point things out: when two values disagree, nothing in the file tells which one is wrong.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from datetime import date
from decimal import Decimal

import pandas as pd

from ..comparing import comparable
from ..findings import Finding, Fix
from ..kinds import KINDS, Kind, each
from ..reference import state_of
from ..schema import ColumnProfile, hint
from ..values import is_empty, read_amount, read_date, squeeze
from .base import Check, Context

NUMBERS = (Kind.MONEY, Kind.NUMBER)
STARTS = hint(
    "start(?:ed|s|ing)?",
    "from",
    "joined",
    "employed",
    "employment",
    "hired?",
    "resum(?:ed|ption)",
    "commenced?",
)
ENDS = hint(
    "end(?:ed|s|ing)?",
    "to",
    "left",
    "exit(?:ed)?",
    "resigned",
    "terminat(?:ed|ion)",
    "finish(?:ed)?",
    "leaving",
)
BIRTH = hint("dob", "birth", "birthday", "born", "date of birth")
PERSON_NUMBER = hint("(?:applicant|candidate|staff|employee) ?(?:id|no|number|code)", "id")
_YEAR = re.compile(r"(?:19|20)\d\d", re.ASCII)


def dates(context: Context, profile: ColumnProfile) -> pd.Series:
    """Row -> date, only for values whose meaning is settled. A bare year counts as its first day."""
    order = KINDS[Kind.DATE].order(context.filled_originally(profile)) if profile.kind == Kind.DATE else None

    def settle(text: str) -> date | None:
        if _YEAR.fullmatch(squeeze(text)):
            return date(int(squeeze(text)), 1, 1)
        reading = read_date(text) if profile.kind == Kind.DATE else None
        if reading is None or not reading.possible or (reading.ambiguous and order is None):
            return None
        return date.fromisoformat(reading.iso(month_first=order == "month")[:10])

    settled = each(context.filled(profile), settle).astype(object)
    return settled[settled.notna()]


def amounts(context: Context, profile: ColumnProfile) -> pd.Series:
    """Row -> exact amount, only for readable values."""
    read = each(context.filled(profile), lambda v: a.value if (a := read_amount(v)) else None).astype(object)
    return read[read.notna()]


def _flagged(check: Check, title: str, context: Context, profile: ColumnProfile, rows) -> Iterator[Finding]:  # noqa: ANN001
    yield from check.flag(title, context.frame.loc[sorted(rows), profile.id], profile.id)


class RunningBalance(Check):
    """balance = previous balance + credit - debit, for each account, oldest or newest row first."""

    name = "running_balance"
    counts_as_invalid = True

    def __init__(self, debit: re.Pattern[str], credit: re.Pattern[str], balance: re.Pattern[str],
                 account: re.Pattern[str]) -> None:  # fmt: skip
        self._debit, self._credit, self._balance, self._account = debit, credit, balance, account

    def find(self, context: Context) -> Iterator[Finding]:
        balance, debit, credit = (
            context.one(p, *NUMBERS) for p in (self._balance, self._debit, self._credit)
        )
        if balance is None or (debit is None and credit is None):
            return
        index = context.frame.index
        stated = amounts(context, balance).reindex(index).tolist()
        moves = self._moves(context, debit, credit)
        rows = list(zip(index.tolist(), moves, [None if pd.isna(v) else v for v in stated], strict=True))
        account = context.one(self._account, Kind.IDENTIFIER, Kind.NUMBER)
        owners = context.frame[account.id].map(squeeze).tolist() if account else [""] * len(rows)
        books: dict[str, list] = {}
        for owner, row in zip(owners, rows, strict=True):
            books.setdefault(owner, []).append(row)
        oldest_first = [row for book in books.values() for row in self._wrong(book)]
        newest_first = [row for book in books.values() for row in self._wrong(book[::-1])]
        yield from _flagged(self, "Balance does not follow from the row before", context, balance,
                            min(oldest_first, newest_first, key=len))  # fmt: skip

    @staticmethod
    def _moves(
        context: Context, debit: ColumnProfile | None, credit: ColumnProfile | None
    ) -> list[Decimal | None]:
        """Credit minus debit in each row. None if an amount cannot be read."""
        total = [Decimal(0)] * len(context.frame)
        for profile, sign in ((debit, -1), (credit, 1)):
            if profile is None:
                continue
            read = amounts(context, profile)
            if len(read) and max(read) <= 0:
                read = read.map(abs)  # some banks write money out as -500
            blank = each(context.frame[profile.id], is_empty).astype(bool)
            values = [
                Decimal(0) if b else v for b, v in zip(blank, read.reindex(context.frame.index), strict=True)
            ]
            total = [
                None if t is None or pd.isna(v) else t + sign * v for t, v in zip(total, values, strict=True)
            ]
        return total

    @staticmethod
    def _wrong(book: list[tuple[int, Decimal | None, Decimal | None]]) -> list[int]:
        """After a wrong balance, the next row may follow either from it or from what it should have been."""
        wrong: list[int] = []
        possible: list[Decimal] = []
        for row, move, stated in book:
            expected = [before + move for before in possible] if move is not None else []
            if stated is None:
                possible = expected
            elif not expected or stated in expected:
                possible = [stated]
            else:
                wrong.append(row)
                possible = [stated, *expected[:2]]  # no more, or a long wrong file would take forever
        return wrong


class EndsBeforeStart(Check):
    name = "ends_before_start"
    counts_as_invalid = True

    def find(self, context: Context) -> Iterator[Finding]:
        for start, end in periods(context):
            begun, ended = dates(context, start), dates(context, end)
            both = begun.index.intersection(ended.index)
            yield from _flagged(self, f"Earlier than {start.name}", context, end,
                                [row for row in both if ended[row] < begun[row]])  # fmt: skip


def periods(context: Context) -> list[tuple[ColumnProfile, ColumnProfile]]:
    """ "Start Date 2" belongs to "End Date 2". A single start and a single end belong together whatever their names."""
    columns = [c for c in context.of_kind(Kind.DATE, Kind.NUMBER) if not BIRTH.search(c.plain)]
    ends = [c for c in columns if ENDS.search(c.plain)]
    starts = [c for c in columns if STARTS.search(c.plain) and c not in ends]
    if len(starts) == len(ends) == 1:
        return [(starts[0], ends[0])]
    rest = {ENDS.sub("", end.plain).strip().lower(): end for end in ends}
    return [
        (start, rest[key]) for start in starts if (key := STARTS.sub("", start.plain).strip().lower()) in rest
    ]


class OverlappingPeriods(Check):
    """Two jobs at once are possible, so this does not lower the score."""

    name = "overlapping_periods"

    def find(self, context: Context) -> Iterator[Finding]:
        person = context.one(PERSON_NUMBER, Kind.IDENTIFIER, Kind.NUMBER) or next(
            iter(context.of_kind(Kind.EMAIL)), None
        )
        who = comparable(context.frame[[person.id]])[person.id].to_dict() if person else {}
        spans: dict[object, list] = {}
        for start, end in periods(context):
            begun, ended = dates(context, start).to_dict(), dates(context, end).to_dict()
            for row in begun.keys() & ended.keys():
                if begun[row] <= ended[row]:
                    spans.setdefault(who.get(row) or row, []).append((begun[row], ended[row], row, start))
        found: dict[str, set[int]] = {}
        profiles = {}
        for own in spans.values():
            latest = None
            for begun_on, ended_on, row, start in sorted(own, key=lambda s: s[:3]):
                if latest and begun_on < latest:
                    found.setdefault(start.id, set()).add(row)
                    profiles[start.id] = start
                latest = max(latest or ended_on, ended_on)
        for column, rows in found.items():
            yield from _flagged(self, "Overlaps another period of the same person. Both can be right", context,
                                profiles[column], rows)  # fmt: skip


class BirthDates(Check):
    """Born in the future, more than 100 years ago, or too young on the day work began or today."""

    name = "birth_dates"
    counts_as_invalid = True
    YOUNGEST = 15

    def find(self, context: Context) -> Iterator[Finding]:
        birth = context.one(BIRTH, Kind.DATE)
        if birth is None:
            return
        born, today = dates(context, birth), date.today()
        wrong = {row for row, day in born.items() if not self.YOUNGEST <= today.year - day.year <= 100}
        for start, _ in periods(context) or [(c, c) for c in context.named(STARTS, Kind.DATE)]:
            begun = dates(context, start)
            wrong |= {
                r
                for r in born.index.intersection(begun.index)
                if begun[r].year - born[r].year < self.YOUNGEST
            }
        yield from _flagged(self, "Date of birth does not fit the person's age", context, birth, wrong)


class LikelyYear(Check):
    name = "likely_year"
    counts_as_invalid = True

    def __init__(self, column: re.Pattern[str], title: str, after_birth: int) -> None:
        self._column, self._title, self._after_birth = column, title, after_birth

    def find(self, context: Context) -> Iterator[Finding]:
        birth = context.one(BIRTH, Kind.DATE)
        born = dates(context, birth) if birth else pd.Series(dtype=object)
        latest = date.today().year + 6  # expected graduation
        for profile in context.named(self._column, Kind.NUMBER, Kind.DATE, Kind.IDENTIFIER):
            years = dates(context, profile).map(lambda d: d.year)
            wrong = {row for row, year in years.items() if not 1940 <= year <= latest}
            wrong |= {
                r for r in years.index.intersection(born.index) if years[r] - born[r].year < self._after_birth
            }
            if profile.kind != Kind.DATE:
                wrong |= set(context.filled(profile).index.difference(years.index))
            yield from _flagged(self, self._title, context, profile, wrong)


class NotNegative(Check):
    name = "not_negative"
    counts_as_invalid = True

    def __init__(self, column: re.Pattern[str]) -> None:
        self._column = column

    def find(self, context: Context) -> Iterator[Finding]:
        for profile in context.named(self._column, *NUMBERS):
            read = amounts(context, profile)
            yield from _flagged(self, "Below zero", context, profile, read.index[[v < 0 for v in read]])


class PayAddsUp(Check):
    name = "pay_adds_up"
    counts_as_invalid = True

    def __init__(self, gross: re.Pattern[str], deductions: re.Pattern[str], net: re.Pattern[str]) -> None:
        self._gross, self._deductions, self._net = gross, deductions, net

    def find(self, context: Context) -> Iterator[Finding]:
        gross, taken, net = (context.one(p, *NUMBERS) for p in (self._gross, self._deductions, self._net))
        if gross is None or net is None:
            return
        before, after = amounts(context, gross), amounts(context, net)
        both = before.index.intersection(after.index)
        yield from _flagged(
            self, f"More than {gross.name}", context, net, [r for r in both if after[r] > before[r]]
        )
        if taken is not None:
            less = amounts(context, taken)
            wrong = [
                r for r in both.intersection(less.index) if before[r] - abs(less[r]) != after[r] <= before[r]
            ]
            yield from check_detail(
                self, f"Not equal to {gross.name} minus {taken.name}", context, net, wrong
            )


def check_detail(
    check: Check, title: str, context: Context, profile: ColumnProfile, rows: list[int]
) -> Iterator[Finding]:
    yield from check.flag(title, context.frame.loc[sorted(rows), profile.id], profile.id, "sum")


class SharedValue(Check):
    """One bank account for two staff, or one code for two products."""

    name = "shared_value"

    def __init__(self, column: re.Pattern[str], title: str) -> None:
        self._column, self._title = column, title

    def find(self, context: Context) -> Iterator[Finding]:
        for profile in context.named(self._column, Kind.IDENTIFIER, Kind.NUMBER, Kind.TEXT):
            values = comparable(context.frame[[profile.id]])[profile.id]
            values = values[values != ""]
            if values.nunique() >= 0.5 * len(values):  # otherwise it repeats by nature, as in a list of sales
                yield from _flagged(
                    self, self._title, context, profile, values.index[values.duplicated(keep=False)]
                )


class OddText(Check):
    """A phone number in the name column, an address without a word."""

    name = "odd_text"

    def __init__(self, column: re.Pattern[str], title: str, is_odd: Callable[[str], bool]) -> None:
        self._column, self._title, self._is_odd = column, title, is_odd

    def find(self, context: Context) -> Iterator[Finding]:
        for profile in context.named(self._column, Kind.TEXT, Kind.CATEGORY):
            values = context.filled(profile)
            yield from self.flag(self._title, values[each(values, self._is_odd).astype(bool)], profile.id)


class AddressState(Check):
    """ "12 Ahmadu Bello Way, Kaduna" with the state Lagos. Only the end of the address counts."""

    name = "address_state"

    def find(self, context: Context) -> Iterator[Finding]:
        address, state = (
            context.one(hint("address"), Kind.TEXT, Kind.CATEGORY),
            context.one(hint("states?"), Kind.STATE),
        )
        if address is None or state is None:
            return

        def last_part(text: str) -> str | None:
            found = state_of(re.split(r"[,\n]", squeeze(text))[-1])
            return found[0] if found else None

        ends = each(context.filled(address), last_part).dropna()
        given = each(context.filled(state), lambda v: s[0] if (s := state_of(v)) else None).dropna()
        both = ends.index.intersection(given.index)
        yield from _flagged(self, f"{address.name} names another state", context, state,
                            both[(ends[both] != given[both]).to_numpy(dtype=bool)])  # fmt: skip


class SameWord(Check):
    """B.Sc. and BSc, kg and kilograms: the spelling that the column uses most wins."""

    name = "same_word"

    def __init__(self, column: re.Pattern[str], title: str, words: Mapping[str, str]) -> None:
        """``words`` maps each spelling, in small letters without dots and spaces, to its meaning."""
        self._column, self._title, self._words = column, title, words

    def find(self, context: Context) -> Iterator[Finding]:
        for profile in context.named(self._column, Kind.TEXT, Kind.CATEGORY):
            values = context.filled(profile)
            known = values[each(values, lambda v: self._meaning(v) is not None).astype(bool)]
            usual: dict[str, str] = {}
            counts = known.map(squeeze).value_counts().to_dict()
            for spelling in sorted(counts, key=lambda s: (-counts[s], s)):
                usual.setdefault(self._meaning(spelling), spelling)
            new = each(known, lambda v, u=usual: u[self._meaning(v)]).astype("str")
            yield from self.change(Fix.SAFE, self._title, known, new, profile)

    def _meaning(self, text: str) -> str | None:
        return self._words.get(re.sub(r"[.\s]", "", text[:60]).lower())
