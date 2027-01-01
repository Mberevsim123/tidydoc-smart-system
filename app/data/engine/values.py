"""Reads single values. Nothing here guesses: a value that could mean two things is reported as such."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from dateutil import parser as date_parser

MEANS_EMPTY = {
    "n/a", "#n/a", "na", "n.a", "n.a.", "nil", "null", "none", "nan", "-", "--", "---", "_", "?", "not available",
    "not applicable",
}  # fmt: skip
EXCEL_ERRORS = {"#ref!", "#div/0!", "#value!", "#name?", "#num!", "#null!", "#spill!", "#calc!"}
BROKEN_TEXT = re.compile(r"\ufffd|[\u00c2\u00c3][\u0080-\u00bf]|\u00e2\u20ac|[\x00-\x08\x0b\x0c\x0e-\x1f]")
# Not the joiners U+200C and U+200D: some scripts and emoji need them.
INVISIBLE = re.compile(r"[\u200b\u200e\u200f\u202a-\u202e\u2060\ufeff\u00ad]")


def is_empty(text: str) -> bool:
    clean = squeeze(text)
    return not clean or clean.lower() in MEANS_EMPTY


def squeeze(text: str) -> str:
    """Without invisible characters and extra spaces. Line breaks inside a cell, as in addresses, stay."""
    if text.isascii() and text.isprintable() and "  " not in text and text[:1] != " " and text[-1:] != " ":
        return text  # already tidy, as most cells are
    lines = (" ".join(line.split()) for line in INVISIBLE.sub("", text).splitlines())
    return "\n".join(line for line in lines if line)


def is_tidy(text: str) -> bool:
    return text == squeeze(text)


def is_broken(text: str) -> bool:
    return text.strip().lower() in EXCEL_ERRORS or BROKEN_TEXT.search(text) is not None


# ---- numbers and money -----------------------------------------------------------------------------

_PLAIN = re.compile(r"\d{1,30}(?:\.\d{1,20})?|\.\d{1,20}", re.ASCII)
_GROUPED = re.compile(r"\d{1,3}(?:,\d{3}){1,9}(?:\.\d{1,20})?", re.ASCII)
_SIGNS = {
    "₦": "₦", "ngn": "NGN", "n": "N", "naira": "naira", "$": "$", "usd": "USD", "£": "£", "gbp": "GBP", "€": "€",
    "eur": "EUR",
}  # fmt: skip
_MONEY = re.compile(
    r"(₦|\$|£|€|ngn|usd|gbp|eur|n)?\s?([\d.,]{1,60})\s?(₦|naira|ngn|usd|gbp|eur)?\s?(cr|dr)?", re.I | re.ASCII
)
_SHORTHAND = re.compile(r"(?:₦|ngn|n)?\s?(\d{1,9}(?:\.\d{1,3})?)\s?(k|m|million|thousand)", re.I | re.ASCII)


@dataclass(frozen=True)
class Amount:
    value: Decimal
    sign: str | None  # the currency as written, or "CR/DR" where a bank marks the side
    grouped: bool | None  # None when the number is too small to show a habit


def read_amount(text: str) -> Amount | None:
    """Exact, never through a float. None if the text is not one clear number."""
    body = squeeze(text)
    negative = False
    if body.startswith("(") and body.endswith(")"):  # the accountants' minus
        negative, body = True, body[1:-1].strip()
    elif body[:1] in ("-", "−", "+"):
        negative, body = body[0] != "+", body[1:].strip()
    found = _MONEY.fullmatch(body)
    if not found or (found[1] and found[3]):
        return None
    digits = found[2]
    if not (_PLAIN.fullmatch(digits) or _GROUPED.fullmatch(digits)):
        return None
    try:
        value = Decimal(digits.replace(",", ""))
    except InvalidOperation:
        return None
    sign = found[1] or found[3]
    if found[4]:
        if negative:
            return None  # a minus and a side: which one counts?
        grouped = "," in digits if value >= 1000 else None
        return Amount(-value if found[4].lower() == "dr" else value, "CR/DR", grouped)
    grouped = "," in digits if value >= 1000 else None
    return Amount(-value if negative else value, _SIGNS[sign.lower()] if sign else None, grouped)


def read_shorthand(text: str) -> Decimal | None:
    """5k, 2.5m: probably clear to a person, but only the owner can confirm it."""
    found = _SHORTHAND.fullmatch(squeeze(text))
    if not found:
        return None
    thousands = found[2].lower() in ("k", "thousand")
    value = Decimal(found[1]) * (1000 if thousands else 1_000_000)
    return value.quantize(Decimal(1)) if value == value.to_integral_value() else value


def repair_encoding(text: str) -> str | None:
    """ "JosÃ©" is "José" in UTF-8, read as if it were Windows text. None if that does not explain it completely."""
    if not BROKEN_TEXT.search(text):
        return None
    try:
        better = text.encode("cp1252").decode("utf-8")
    except UnicodeError:
        return None
    return better if better != text and not BROKEN_TEXT.search(better) else None


# ---- dates -------------------------------------------------------------------------------------------

_NUMERIC_DATE = re.compile(
    r"(\d{1,4})([/.\-])(\d{1,2})\2(\d{1,4})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?(?: ?([ap]m))?)?",
    re.I | re.ASCII,
)
_HAS_MONTH = re.compile(
    r"(?<![a-z])(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?"
    r"|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?![a-z])", re.I)  # fmt: skip
_WRITTEN_DATE = re.compile(r"[\w ,./'-]{5,40}")
_SERIAL = re.compile(r"\d{5}(?:\.\d{1,12})?", re.ASCII)
_EXCEL_ZERO = date(1899, 12, 30)


@dataclass(frozen=True)
class DateReading:
    """``day_first`` and ``month_first`` are the two ways to read 03/04/2026; equal when there is only one."""

    day_first: date | None
    month_first: date | None
    pattern: str  # how it is written, such as "?/?/yyyy", to compare habits
    time: str = ""  # "14:30:00"
    guesses_century: bool = False

    @property
    def possible(self) -> bool:
        return bool(self.day_first or self.month_first)

    @property
    def ambiguous(self) -> bool:
        return bool(self.day_first and self.month_first and self.day_first != self.month_first)

    def iso(self, month_first: bool = False) -> str:
        """Only for possible dates."""
        one, other = (self.month_first, self.day_first) if month_first else (self.day_first, self.month_first)
        return f"{(one or other).isoformat()} {self.time}".strip()


def read_date(text: str) -> DateReading | None:
    """None if this is not a date at all. An impossible date, such as 31/02/2026, has two empty readings."""
    body = squeeze(text)
    if found := _NUMERIC_DATE.fullmatch(body):
        return _numeric_date(found)
    if _SERIAL.fullmatch(body):
        serial = int(body[:5])
        when = _EXCEL_ZERO + timedelta(days=serial) if 10_000 <= serial <= 80_000 else None
        return DateReading(when, when, "serial") if when else None
    if _HAS_MONTH.search(body) and _WRITTEN_DATE.fullmatch(body):
        return _written_date(body)
    return None


def _numeric_date(found: re.Match[str]) -> DateReading | None:
    first, mark, second, third = found[1], found[2], found[3], found[4]
    clock = _clock(found)
    if clock is None:
        return None
    if len(first) == 4:
        if len(third) > 2:
            return None
        when = _make(int(first), int(second), int(third))
        return DateReading(when, when, f"y{mark}m{mark}d", clock)
    if len(first) > 2 or len(third) not in (2, 4):
        return None
    year = int(third) if len(third) == 4 else _century(int(third))
    return DateReading(
        _make(year, int(second), int(first)), _make(year, int(first), int(second)),
        f"?{mark}?{mark}{'yyyy' if len(third) == 4 else 'yy'}",
        clock, guesses_century=len(third) == 2,
    )  # fmt: skip


def _clock(found: re.Match[str]) -> str | None:
    """The time in 24 hours, "" if there is none, None if it is impossible."""
    if found[5] is None:
        return ""
    hour, minute, second = int(found[5]), int(found[6]), int(found[7] or 0)
    if found[8]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if found[8].lower() == "pm" else 0)
    return f"{hour:02}:{minute:02}:{second:02}" if hour < 24 and minute < 60 and second < 60 else None


def _century(short: int) -> int:
    return 2000 + short if short <= (date.today().year + 10) % 100 else 1900 + short


def _written_date(body: str) -> DateReading | None:
    """Uses two different fill-ins: where the answers differ, a part was missing and must not be invented."""
    try:
        one, two = (date_parser.parse(body, dayfirst=True, default=d)
                    for d in (datetime(2000, 1, 1), datetime(2003, 2, 2)))  # fmt: skip
    except (ValueError, OverflowError):
        shape = re.search(r"\d{1,2}", body) and re.search(r"\d{4}", body)
        return DateReading(None, None, "written") if shape else None
    if one.date() != two.date():
        return None
    return DateReading(one.date(), one.date(), "written")


def _make(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day) if 1000 <= year <= 9999 else None
    except ValueError:
        return None
