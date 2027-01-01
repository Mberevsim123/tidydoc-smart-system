"""What a column can hold. Each kind knows

- which values are valid,
- how the same value can be written in different ways (``judge`` marks those unlike the rest),
- how to write them all in one way without changing what they mean (``preferred``: certain, so it is done),
- what a wrong value probably meant (``suggestions``: uncertain, so the user decides).
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum

import pandas as pd
import phonenumbers
from email_validator import EmailNotValidError, validate_email
from rapidfuzz.distance import OSA

from .reference import EMAIL_DOMAINS, STATES, state_of
from .values import DateReading, is_broken, is_tidy, read_amount, read_date, read_shorthand, squeeze


class Kind(StrEnum):
    EMPTY = "empty"
    TEXT = "text"
    CATEGORY = "category"
    STATE = "state"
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


@dataclass(frozen=True)
class Suggestion:
    title: str
    new: pd.Series  # row -> proposed value
    detail: str = ""  # tells apart several suggestions for one column


def each(values: pd.Series, test: Callable[[str], object]) -> pd.Series:
    """Applies ``test`` once to every different value, which is far faster than once to every row."""
    answers = {value: test(value) for value in values.unique().tolist()}
    return values.map(answers)


def _rewritten(values: pd.Series, write: Callable[[str], str | None]) -> pd.Series:
    """Only the values for which ``write`` gives something new."""
    new = each(values, lambda v: n if (n := write(v)) is not None and n != v else None)
    return new[new.notna()].astype("str")


def _most_common(values: pd.Series) -> list[str]:
    """Most frequent first; ties in alphabetical order, so that row order never matters."""
    counts = values.value_counts()
    return sorted(counts.index, key=lambda v: (-counts[v], v))


class ColumnKind(ABC):
    """To add a kind: extend this and register it in KINDS."""

    kind: Kind
    same_style_title = "Written in the same way as the rest"

    @abstractmethod
    def is_valid(self, text: str) -> bool: ...

    def habits(self, text: str) -> tuple:
        """How the value is written, one entry per habit. None means that this value shows no habit."""
        return ()

    def judge(self, values: pd.Series) -> Judgement:
        """``values`` holds the filled cells only."""
        valid = self.valid(values)
        odd = ~each(values, is_tidy).astype(bool)
        for habit in self._habits(values[valid]):
            odd.loc[habit.index[habit != _most_common(habit)[0]]] = True
        unclear = self.unclear(values[valid]).reindex(values.index, fill_value=False)
        return Judgement(~valid, (odd | unclear) & valid)

    def valid(self, values: pd.Series) -> pd.Series:
        return each(values, lambda v: not is_broken(v) and self.is_valid(v)).astype(bool)

    def unclear(self, values: pd.Series) -> pd.Series:
        """Valid values whose meaning is still open, or that lost a part which can be put back."""
        return pd.Series(False, index=values.index)

    def preferred(self, values: pd.Series, original: pd.Series) -> pd.Series:
        """New text for valid values, only where the column mixes styles. ``original`` is the column as uploaded."""
        return values.iloc[:0]

    def suggestions(self, values: pd.Series, original: pd.Series) -> Iterator[Suggestion]:
        yield from ()

    def _habits(self, values: pd.Series) -> Iterator[pd.Series]:
        written = each(values, self.habits)
        for position in range(len(written.iloc[0]) if len(written) else 0):
            habit = written.str[position].dropna().astype(str)
            if len(habit):
                yield habit

    def _mixes_styles(self, values: pd.Series) -> bool:
        return any(habit.nunique() > 1 for habit in self._habits(values))


class TextKind(ColumnKind):
    kind = Kind.TEXT

    def is_valid(self, text: str) -> bool:
        return True


class CategoryKind(TextKind):
    """A short list of repeated values, where "lagos" and "LAGOS" are the same thing."""

    kind = Kind.CATEGORY
    same_style_title = "Same capitals as the other rows"
    LONGEST = 60  # longer text is a remark, not a category

    def unclear(self, values: pd.Series) -> pd.Series:
        return values.index.isin(self.preferred(values, values).index) & pd.Series(True, index=values.index)

    def preferred(self, values: pd.Series, original: pd.Series) -> pd.Series:
        clean = each(values, squeeze).astype("str")
        usual: dict[str, str] = {}
        for spelling in _most_common(clean):
            usual.setdefault(spelling.casefold(), spelling)
        return _rewritten(clean, lambda v: usual[v.casefold()])

    def suggestions(self, values: pd.Series, original: pd.Series) -> Iterator[Suggestion]:
        """A rare spelling one slip away from a frequent one: "Marketting" beside forty times "Marketing"."""
        clean = each(values, squeeze).astype("str")
        counts = clean.value_counts().to_dict()
        ordered = [spelling for spelling in _most_common(clean) if len(spelling) <= self.LONGEST][:500]
        for rare in reversed(ordered):
            for usual in ordered:
                if counts[usual] < 5 * counts[rare]:
                    break
                if self._looks_like(rare, usual):
                    rows = clean[clean == rare]
                    yield Suggestion(
                        f"“{usual}” may be meant", pd.Series(usual, index=rows.index, dtype="str"), rare
                    )
                    break

    @staticmethod
    def _looks_like(rare: str, usual: str) -> bool:
        one, two = rare.casefold(), usual.casefold()
        if min(len(one), len(two)) < 5 or re.sub(r"\D", "", one) != re.sub(r"\D", "", two):
            return False  # "Grade 1" and "Grade 2" differ on purpose; short words are too often both right
        return 0 < OSA.distance(one, two, score_cutoff=2) <= (1 if len(two) < 9 else 2)


class StateKind(ColumnKind):
    """Nigerian states. FCT or Abuja, "Lagos" or "Lagos State": the most used correct spelling in the column wins."""

    kind = Kind.STATE
    same_style_title = "State written in the same way"

    def is_valid(self, text: str) -> bool:
        return state_of(text) is not None

    def unclear(self, values: pd.Series) -> pd.Series:
        return values.index.isin(self.preferred(values, values).index) & pd.Series(True, index=values.index)

    def preferred(self, values: pd.Series, original: pd.Series) -> pd.Series:
        target = {}
        for text in _most_common(each(values, squeeze).astype("str")):
            state, correct = state_of(text)
            if correct:
                target.setdefault(state, text)
        return _rewritten(values, lambda v: target.get(state_of(v)[0], state_of(v)[0]))

    def suggestions(self, values: pd.Series, original: pd.Series) -> Iterator[Suggestion]:
        def closest(text: str) -> str | None:
            word = squeeze(text).casefold().removesuffix(" state")
            near = [s for s in STATES if 4 <= len(word) <= 30 and OSA.distance(word, s.casefold()) == 1]
            return near[0] if len(near) == 1 else None

        new = _rewritten(values[~self.valid(values)], closest)
        if len(new):
            yield Suggestion("This state may be meant", new)


class IdentifierKind(ColumnKind):
    kind = Kind.IDENTIFIER
    _DAMAGED = re.compile(r"\d(?:\.\d+)?e\+?\d{1,3}", re.I)  # 2.03E+10: Excel has thrown the digits away

    def is_valid(self, text: str) -> bool:
        return not self._DAMAGED.fullmatch(text.strip())


class NumberKind(ColumnKind):
    kind = Kind.NUMBER
    same_style_title = "Written as plain numbers"
    _NAIRA = {"₦", "NGN", "N", "naira", "no sign"}

    def is_valid(self, text: str) -> bool:
        return read_amount(text) is not None

    def habits(self, text: str) -> tuple:
        amount = read_amount(text)
        return (amount.sign or "no sign", None if amount.grouped is None else str(amount.grouped))

    def preferred(self, values: pd.Series, original: pd.Series) -> pd.Series:
        signs = set(each(values, lambda v: read_amount(v).sign or "no sign"))
        if not self._mixes_styles(values) or not signs <= self._NAIRA:
            return values.iloc[:0]  # removing a dollar sign would lose what the number means
        return _rewritten(values, self._plain)

    @staticmethod
    def _plain(text: str) -> str:
        digits = re.sub(r"[^\d.]", "", squeeze(text))
        return f"-{digits}" if read_amount(text).value < 0 else digits

    def suggestions(self, values: pd.Series, original: pd.Series) -> Iterator[Suggestion]:
        def full(text: str) -> str | None:
            value = read_shorthand(text)
            return None if value is None else format(value, "f")

        new = _rewritten(values[~self.valid(values)], full)
        if len(new):
            yield Suggestion("Short form written out in full", new)


class MoneyKind(NumberKind):
    kind = Kind.MONEY


class DateKind(ColumnKind):
    """Mixed columns are rewritten as 2026-04-03, the one form that nobody can read in two ways."""

    kind = Kind.DATE
    same_style_title = "Dates written as year-month-day"
    _ONGOING = {
        "present",
        "till date",
        "to date",
        "till present",
        "current",
        "now",
        "ongoing",
    }  # the end of a job

    def is_valid(self, text: str) -> bool:
        if self._is_ongoing(text):
            return True
        reading = read_date(text)
        return reading is not None and reading.possible

    def _is_ongoing(self, text: str) -> bool:
        return squeeze(text).lower() in self._ONGOING

    def habits(self, text: str) -> tuple:
        return (None if self._is_ongoing(text) else read_date(text).pattern,)

    def unclear(self, values: pd.Series) -> pd.Series:
        """03/04/2026 is clear only if the rest of the column always agrees on one order."""
        readings = each(values, read_date)
        ambiguous = readings.map(lambda r: bool(r and r.ambiguous)).astype(bool)
        serial = readings.map(lambda r: bool(r and r.pattern == "serial")).astype(bool)
        return serial if date_order(readings) else ambiguous | serial

    def preferred(self, values: pd.Series, original: pd.Series) -> pd.Series:
        if not self._mixes_styles(values):
            return values.iloc[:0]
        order = self.order(original)

        def iso(text: str) -> str | None:
            reading = read_date(text)
            if reading is None:
                return None
            if (
                reading.guesses_century
                or reading.pattern == "serial"
                or (reading.ambiguous and order is None)
            ):
                return None
            return reading.iso(month_first=order == "month")

        return _rewritten(values, iso)

    def suggestions(self, values: pd.Series, original: pd.Series) -> Iterator[Suggestion]:
        found = self._orders(original)
        order = self.order(original)
        month_first = order == "month"
        for title, detail, wanted in (
            ("Excel's number for a day, written as a date", "serial", lambda r: r.pattern == "serial"),
            (
                "Year written with four digits",
                "century",
                lambda r: r.guesses_century and (order or not r.ambiguous),
            ),
            ("Day first, then month", "order", lambda r: r.ambiguous and order is None and len(found) < 2),
        ):
            new = _rewritten(values, lambda v, w=wanted: (
                r.iso(month_first) if (r := read_date(v)) and r.possible and w(r) else None))  # fmt: skip
            if len(new):
                yield Suggestion(title, new, detail)

    @staticmethod
    def _orders(original: pd.Series) -> set[str]:
        return _clear_orders(each(original, read_date))

    @staticmethod
    def order(original: pd.Series) -> str | None:
        """From the column as uploaded: cleaning some dates must not change how the others are read."""
        return date_order(each(original, read_date))


def _clear_orders(readings: pd.Series) -> set[str]:
    return {
        "day" if reading.day_first else "month"
        for reading in readings.dropna().unique()
        if reading.pattern.startswith("?") and bool(reading.day_first) != bool(reading.month_first)
    }


def date_order(readings: pd.Series) -> str | None:
    """ "day" or "month" if the dates that can be read in one way only all agree; otherwise None.

    They must also be at least a tenth of the open ones: in real dates more than half the days are above 12, so a
    single clear date among many is more likely a mistake than proof.
    """
    found = _clear_orders(readings)
    if len(found) != 1:
        return None

    def is_clear(reading: DateReading | None) -> bool:
        return bool(
            reading and reading.pattern.startswith("?") and reading.possible and not reading.ambiguous
        )

    clear = sum(map(is_clear, readings))
    still_open = sum(bool(reading and reading.ambiguous) for reading in readings)
    return found.pop() if clear * 10 >= still_open else None


class EmailKind(ColumnKind):
    kind = Kind.EMAIL
    # A shortcut for speed: addresses that are plainly well formed. Everything else is asked at the library.
    _PLAIN = re.compile(
        r"[a-z0-9]{1,30}(?:[._-][a-z0-9]{1,30}){0,2}@[a-z0-9]{1,30}\.(?:com|org|net|ng|com\.ng|edu\.ng|gov\.ng)",
        re.I | re.ASCII,
    )

    def is_valid(self, text: str) -> bool:
        if self._PLAIN.fullmatch(text):
            return True
        try:
            validate_email(squeeze(text), check_deliverability=False)
        except EmailNotValidError:
            return False
        return True

    def suggestions(self, values: pd.Series, original: pd.Series) -> Iterator[Suggestion]:
        new = _rewritten(values, self._corrected)
        if len(new):
            yield Suggestion("Likely slip in the email address", new)

    def _corrected(self, text: str) -> str | None:
        name, at, domain = re.sub(r"\s+", "", squeeze(text)).strip(".,;").rpartition("@")
        domain = domain.lower().replace(",", ".")
        if not at or not name or len(domain) < 4 or len(domain) > 40:
            return None
        if domain not in EMAIL_DOMAINS:
            near = [d for d in EMAIL_DOMAINS
                    if domain == d.partition(".")[0] or OSA.distance(domain, d, score_cutoff=1) == 1]  # fmt: skip
            if near:
                domain = near[0]
            elif self.is_valid(text):
                return None
        elif self.is_valid(text):
            return None  # right already; capitals are left alone
        better = f"{name}@{domain}"
        return better if self.is_valid(better) else None


class PhoneKind(ColumnKind):
    """Nigerian unless the number says otherwise."""

    kind = Kind.PHONE
    same_style_title = "Phone number written like the others"
    # A shortcut for speed: number ranges that the library always accepts. Everything else is asked there.
    _PLAIN = re.compile(r"(?:\+?234|0)?(?:70[013-9]|71\d|80\d|81[0-8]|90[1-9]|91[0-6])\d{7}", re.ASCII)
    _SCIENTIFIC = re.compile(r"(\d)(?:\.(\d{1,14}))?e\+?(\d{1,2})", re.I | re.ASCII)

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
        return (self._start(body), "plain" if re.fullmatch(r"\+?\d+", body, re.ASCII) else "spaced")

    @staticmethod
    def _start(body: str) -> str:
        return next((s for s in ("+", "234", "0") if body.lstrip("(").startswith(s)), "no zero")

    def unclear(self, values: pd.Series) -> pd.Series:
        return each(values, lambda v: self._start(squeeze(v)) == "no zero").astype(bool)

    def preferred(self, values: pd.Series, original: pd.Series) -> pd.Series:
        starts = each(values, lambda v: self._start(squeeze(v)))
        no_zero = starts == "no zero"
        if not self._mixes_styles(values) and not no_zero.any():
            return values.iloc[:0]
        foreign = each(values, lambda v: not self._is_nigerian(v)).astype(bool).any()
        if foreign or (~no_zero).sum() < no_zero.sum():
            values = values[
                ~no_zero
            ]  # is 8031234567 Nigerian here? Probably, but that is for the user to say
        return _rewritten(values, lambda v: self._write(v, international=foreign))

    def suggestions(self, values: pd.Series, original: pd.Series) -> Iterator[Suggestion]:
        valid = self.valid(values)
        foreign = each(values[valid], lambda v: not self._is_nigerian(v)).astype(bool).any()
        zero = values[valid & each(values, lambda v: self._start(squeeze(v)) == "no zero").astype(bool)]
        new = _rewritten(zero, lambda v: self._write(v, international=foreign))
        if len(new):
            yield Suggestion("First zero put back", new, "zero")
        whole = _rewritten(values[~valid], lambda v: self._from_scientific(v, foreign))
        if len(whole):
            yield Suggestion("Number that Excel had shortened, all digits still there", whole, "scientific")

    def _is_nigerian(self, text: str) -> bool:
        return bool(self._PLAIN.fullmatch(squeeze(text))) or self.parse(text).country_code == 234

    def _write(self, text: str, international: bool) -> str:
        number = self.parse(text)
        if international:
            return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)
        return f"0{phonenumbers.national_significant_number(number)}"

    def _from_scientific(self, text: str, foreign: bool) -> str | None:
        found = self._SCIENTIFIC.fullmatch(squeeze(text))
        if not found or len(found[2] or "") < int(found[3]) - 1:
            return None  # more than a last zero is missing: the digits are gone
        try:
            digits = format(Decimal(squeeze(text)).to_integral_exact(), "f")
        except InvalidOperation:
            return None
        return self._write(digits, foreign) if self.is_valid(digits) else None


KINDS: dict[Kind, ColumnKind] = {
    k.kind: k
    for k in (TextKind(), CategoryKind(), StateKind(), IdentifierKind(), NumberKind(), MoneyKind(), DateKind(),
              EmailKind(), PhoneKind())
}  # fmt: skip
