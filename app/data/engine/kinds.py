"""What a column can hold. Each kind knows which values are valid and how the same value can be written.

``judge`` marks values that are wrong, and values that are right but not written like the others.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

import pandas as pd
import phonenumbers
from email_validator import EmailNotValidError, validate_email

from .values import is_broken, is_tidy, read_amount, read_date, squeeze


class Kind(StrEnum):
    EMPTY = "empty"
    TEXT = "text"
    CATEGORY = "category"
    IDENTIFIER = "identifier"
    NUMBER = "number"
    MONEY = "money"
    DATE = "date"
    EMAIL = "email"
    PHONE = "phone"


@dataclass(frozen=True)
class Judgement:
    """Both are True/False for every filled value; a value is never marked twice."""

    invalid: pd.Series
    inconsistent: pd.Series


def each(values: pd.Series, test: Callable[[str], object]) -> pd.Series:
    """Applies ``test`` once to every different value, which is far faster than once to every row."""
    answers = {value: test(value) for value in values.unique().tolist()}
    return values.map(answers)


class ColumnKind(ABC):
    """To add a kind: extend this and register it in KINDS."""

    kind: Kind

    @abstractmethod
    def is_valid(self, text: str) -> bool: ...

    def habits(self, text: str) -> tuple:
        """How the value is written, one entry per habit. None means that this value shows no habit."""
        return ()

    def judge(self, values: pd.Series) -> Judgement:
        """``values`` holds the filled cells only."""
        valid = each(values, lambda v: not is_broken(v) and self.is_valid(v)).astype(bool)
        odd = ~each(values, is_tidy).astype(bool)
        written = each(values[valid], self.habits)
        for position in range(len(written.iloc[0]) if len(written) else 0):
            habit = written.str[position].dropna()
            if len(habit):
                # Ties go to the habit seen first in alphabetical order, so the answer never depends on row order.
                usual = habit.astype(str).value_counts().sort_index(kind="stable").idxmax()
                odd.loc[habit.index[habit.astype(str) != usual]] = True
        return Judgement(
            ~valid, (odd | self.unclear(values[valid]).reindex(values.index, fill_value=False)) & valid
        )

    def unclear(self, values: pd.Series) -> pd.Series:
        """Valid values whose meaning is still open."""
        return pd.Series(False, index=values.index)


class TextKind(ColumnKind):
    kind = Kind.TEXT

    def is_valid(self, text: str) -> bool:
        return True


class CategoryKind(TextKind):
    """A short list of repeated values, where "lagos" and "LAGOS" are the same thing."""

    kind = Kind.CATEGORY

    def unclear(self, values: pd.Series) -> pd.Series:
        clean = each(values, squeeze)
        counts = clean.value_counts().sort_index().sort_values(ascending=False, kind="stable")
        usual: dict[str, str] = {}
        for spelling in counts.index:
            usual.setdefault(spelling.casefold(), spelling)
        return clean != each(clean, lambda v: usual[v.casefold()])


class IdentifierKind(ColumnKind):
    kind = Kind.IDENTIFIER
    _DAMAGED = re.compile(r"\d(?:\.\d+)?e\+?\d{1,3}", re.I)  # 2.03E+10: Excel has thrown the digits away

    def is_valid(self, text: str) -> bool:
        return not self._DAMAGED.fullmatch(text.strip())


class NumberKind(ColumnKind):
    kind = Kind.NUMBER

    def is_valid(self, text: str) -> bool:
        return read_amount(text) is not None

    def habits(self, text: str) -> tuple:
        amount = read_amount(text)
        return (amount.sign or "no sign", None if amount.grouped is None else str(amount.grouped))


class MoneyKind(NumberKind):
    kind = Kind.MONEY


class DateKind(ColumnKind):
    kind = Kind.DATE

    def is_valid(self, text: str) -> bool:
        reading = read_date(text)
        return reading is not None and reading.possible

    def habits(self, text: str) -> tuple:
        return (read_date(text).pattern,)

    def unclear(self, values: pd.Series) -> pd.Series:
        """03/04/2026 is clear only if the rest of the column always agrees on one order."""
        readings = each(values, read_date)
        ambiguous = readings.map(lambda r: r.ambiguous).astype(bool)
        order = date_order(readings)
        return ambiguous if order is None else ambiguous & False


def date_order(readings: pd.Series) -> str | None:
    """ "day" or "month" if the dates that can be read in one way only all agree; otherwise None."""
    found = {
        "day" if reading.day_first else "month"
        for reading in readings.unique()
        if reading
        and reading.pattern.startswith("?")
        and bool(reading.day_first) != bool(reading.month_first)
    }
    return found.pop() if len(found) == 1 else None


class EmailKind(ColumnKind):
    kind = Kind.EMAIL
    # A shortcut for speed: addresses that are plainly well formed. Everything else is asked at the library.
    _PLAIN = re.compile(r"[a-z0-9]{1,30}(?:[._-][a-z0-9]{1,30}){0,2}@[a-z0-9]{1,30}\.(?:com|org|net|ng|com\.ng|edu\.ng|gov\.ng)",
                        re.I | re.ASCII)  # fmt: skip

    def is_valid(self, text: str) -> bool:
        if self._PLAIN.fullmatch(text):
            return True
        try:
            validate_email(squeeze(text), check_deliverability=False)
        except EmailNotValidError:
            return False
        return True


class PhoneKind(ColumnKind):
    """Nigerian unless the number says otherwise."""

    kind = Kind.PHONE
    # A shortcut for speed: number ranges that the library always accepts. Everything else is asked there.
    _PLAIN = re.compile(r"(?:\+?234|0)?(?:70[013-9]|71\d|80\d|81[0-8]|90[1-9]|91[0-6])\d{7}", re.ASCII)

    def is_valid(self, text: str) -> bool:
        if self._PLAIN.fullmatch(squeeze(text)):
            return True
        return self.parse(text) is not None

    @staticmethod
    def parse(text: str) -> phonenumbers.PhoneNumber | None:
        body = squeeze(text)
        if len(body) > 30 or not re.fullmatch(r"[+()\d][\d\s()./-]*", body, re.ASCII):
            return None
        if body.startswith("234") and len(re.sub(r"\D", "", body)) >= 12:
            body = f"+{body}"
        try:
            number = phonenumbers.parse(body, "NG")
        except phonenumbers.NumberParseException:
            return None
        return number if phonenumbers.is_valid_number(number) else None

    def habits(self, text: str) -> tuple:
        body = squeeze(text)
        start = next((s for s in ("+", "234", "0") if body.startswith(s)), "no zero")
        return (start, "plain" if re.fullmatch(r"\+?\d+", body, re.ASCII) else "spaced")


KINDS: dict[Kind, ColumnKind] = {
    k.kind: k
    for k in (TextKind(), CategoryKind(), IdentifierKind(), NumberKind(), MoneyKind(), DateKind(), EmailKind(),
              PhoneKind())
}  # fmt: skip
