"""Numbers that open doors: how they are shown, and when a file must not be stored at all."""

from __future__ import annotations

import re

from .kinds import Kind, each
from .schema import ColumnProfile, hint, plain_name
from .table import Table, UnreadableTable

SECRET_NAMES = hint("account ?(?:no|number|num)?", "acct ?(?:no|number|num)?", "nuban", "bvn", "nin", "card", "pan",
                    "card ?(?:no|number)", "national id(?:entity)?(?: ?(?:no|number))?")  # fmt: skip
_ABOUT = hint("name", "type", "officer", "manager", "balance", "status", "date", "title")
SECURITY_CODE = hint("cvv2?", "cvc2?", "cid", "security code", "card pin", "pin")
_CARD = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)", re.ASCII)
_LONG_NUMBER = re.compile(r"(?<!\d)\d{10,}(?!\d)", re.ASCII)
_CODE_BESIDE = re.compile(r"(?<![a-z])(?:cvv2?|cvc2?|security code)\W{0,3}\d{3,4}(?!\d)", re.I | re.ASCII)


class CardDataRefused(UnreadableTable):
    """Card numbers with their security codes may not be stored by anybody."""


def shown(text: str, column: ColumnProfile) -> str:
    """The value as it may appear on a screen."""
    if is_secret(column):
        return _mask(text)
    if column.kind in (Kind.TEXT, Kind.CATEGORY):  # "TRF TO 0123456789"
        return _LONG_NUMBER.sub(lambda found: _mask(found[0]), text)
    return text


def is_secret(column: ColumnProfile) -> bool:
    name = plain_name(column.name)
    return bool(SECRET_NAMES.search(name)) and not _ABOUT.search(name)


def _mask(text: str) -> str:
    """Only the last four digits stay. A number of four digits or fewer is hidden completely."""
    digits = sum(c.isdigit() for c in text)
    keep, seen, out = (4 if digits > 4 else 0), 0, []
    for character in reversed(text):
        if character.isdigit():
            seen += 1
            out.append(character if seen <= keep else "•")
        else:
            out.append(character)
    return "".join(reversed(out))


def refuse_card_secrets(table: Table) -> None:
    """Call this before the file is stored."""
    codes = [c for c in table.columns if SECURITY_CODE.search(plain_name(c.name))]
    has_codes = any(
        each(table.frame[c.id], lambda v: bool(re.fullmatch(r"\s*\d{3,4}\s*", v, re.ASCII)))
        .astype(bool)
        .any()
        for c in codes
    )
    for column in table.columns:
        values = table.frame[column.id]
        named = bool(hint("card", "pan").search(plain_name(column.name)))
        cards = each(values, lambda v, n=named: _has_card(v, n)).astype(bool)
        if cards.any() and (has_codes or each(values[cards], lambda v: bool(_CODE_BESIDE.search(v))).any()):
            raise CardDataRefused(
                "This file holds card numbers together with their security codes. Nobody may store those, so we did "
                "not keep it. Delete the security code column and upload the file again."
            )


def _has_card(text: str, named: bool) -> bool:
    """In a card column any long number counts: Excel spoils the last digit of a 16-digit number."""
    return any(named or _luhn(re.sub(r"\D", "", found)) for found in _CARD.findall(text))


def _luhn(digits: str) -> bool:
    doubled = (int(d) * (1 + place % 2) for place, d in enumerate(reversed(digits)))
    return sum(n - 9 if n > 9 else n for n in doubled) % 10 == 0
