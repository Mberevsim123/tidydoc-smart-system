"""Works out what each column holds, from its values and its name."""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass, replace

import pandas as pd

from .kinds import KINDS, Kind, each
from .reference import state_of
from .table import Column, Table
from .values import is_empty, read_amount, read_date, read_shorthand, squeeze

ENOUGH = 0.6  # this share of the values must fit before a column is called a date, a number and so on
SAMPLE = 20_000


@dataclass(frozen=True)
class ColumnProfile:
    id: str
    name: str
    kind: Kind
    optional: bool = False
    unique: bool = False  # every row should have its own value, such as a staff number
    locked: bool = False  # spaces and the way of writing may change, the value never, not even by the user

    @property
    def plain(self) -> str:
        return plain_name(self.name)


@dataclass(frozen=True)
class Schema:
    columns: tuple[ColumnProfile, ...]
    rows_locked: bool = False  # no row may be removed

    def column(self, column_id: str) -> ColumnProfile:
        return next(c for c in self.columns if c.id == column_id)

    def with_optional_ids(self, ids: Collection[str]) -> Schema:
        """Exactly these are optional, and columns without any value."""
        return replace(
            self,
            columns=tuple(replace(c, optional=c.id in ids or c.kind is Kind.EMPTY) for c in self.columns),
        )

    def with_optional(self, *names: str) -> Schema:
        return replace(
            self, columns=tuple(replace(c, optional=c.optional or c.name in names) for c in self.columns)
        )


def plain_name(name: str) -> str:
    """ "dateJoined" and "date_joined" are "date joined"."""
    return re.sub(r"[_.]+", " ", re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)).strip()


def hint(*words: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![a-z])(?:{'|'.join(words)})(?![a-z])", re.I)


PHONE = hint("phones?", "mobile", "gsm", "tel", "telephone", "whatsapp", "cell", "phone ?(?:no|number)")
EMAIL = hint("e-?mails?")
DATE = hint("dates?", "dob", "day", "birthday", "born", "joined", "started?", "ended?", "expiry", "due")
MONEY = hint("amounts?", "price", "cost", "salary", "pay", "wages?", "balance", "debit", "credit", "total", "fees?",
              "paid", "naira", "allowance", "tax", "pension", "deductions?", "bonus", "gross", "net", "income")  # fmt: skip
STATE = hint("states?")
IDENTIFIER = hint("id", "ids", "code", "sku", "ref", "reference", "reg", "matric", "serial", "account", "acct", "bvn",
                   "nin", "passport", "barcode", "no", "number", "s/n")  # fmt: skip
NAMES_ONE_ROW = hint("id", "sku", "ref", "reference", "reg(?:istration)? ?(?:no|number)?", "matric ?(?:no|number)?",
                      "s/n", "invoice ?(?:no|number)", "(?:staff|customer|product|item|student|employee) ?(?:no|number|code)")  # fmt: skip
SHARED = hint("account", "acct", "phone", "mobile", "parent", "manager", "branch", "department", "state")
_ID_SHAPE = re.compile(
    r"0\d{4,}|\d{10,}|\d(?:\.\d+)?e\+?\d{1,3}|(?=.{0,20}\d)[a-z]{1,6}[-/ ]?[\w/-]{1,20}", re.I | re.ASCII
)
_PHONE_SHAPE = re.compile(r"(?:\+?234|0)[789][01]\d{8}", re.ASCII)


def detect_schema(table: Table) -> Schema:
    return Schema(tuple(_profile(column, table.frame[column.id]) for column in table.columns))


def _profile(column: Column, values: pd.Series) -> ColumnProfile:
    filled = values[~each(values, is_empty).astype(bool)]
    if filled.empty:
        return ColumnProfile(column.id, column.name, Kind.EMPTY, optional=True)
    name = plain_name(column.name)
    sample = filled if len(filled) <= SAMPLE else filled.sample(SAMPLE, random_state=0)
    kind = _kind(name, sample)
    unique = bool(
        kind in (Kind.IDENTIFIER, Kind.NUMBER) and NAMES_ONE_ROW.search(name) and not SHARED.search(name)
        and filled.nunique() >= 0.9 * len(filled)
    )  # fmt: skip
    return ColumnProfile(column.id, column.name, kind, unique=unique)


def _kind(name: str, values: pd.Series) -> Kind:
    def share(test) -> float:  # noqa: ANN001
        return float(each(values, test).astype(bool).mean())

    if EMAIL.search(name) or share(lambda v: "@" in v) >= ENOUGH:
        return Kind.EMAIL
    if PHONE.search(name):
        digits = share(lambda v: sum(c.isdigit() for c in v) >= 7 or "e+" in v.lower())
        if digits >= 0.5:
            return Kind.PHONE
    if share(lambda v: _PHONE_SHAPE.fullmatch(re.sub(r"[\s()-]", "", v))) >= ENOUGH and not IDENTIFIER.search(
        name
    ):
        return Kind.PHONE

    def is_date(text: str) -> bool:
        reading = read_date(text)
        return reading is not None and (reading.pattern != "serial" or bool(DATE.search(name)))

    if share(is_date) >= ENOUGH:
        return Kind.DATE
    money_name = bool(MONEY.search(name))
    numeric = share(lambda v: read_amount(v) is not None or read_shorthand(v) is not None)
    if numeric >= ENOUGH and (money_name or share(lambda v: bool((a := read_amount(v)) and a.sign)) >= 0.3):
        return Kind.MONEY
    if share(lambda v: _ID_SHAPE.fullmatch(squeeze(v))) >= ENOUGH and (
        IDENTIFIER.search(name) or share(lambda v: any(c.isdigit() for c in v)) >= 0.9
    ):
        return Kind.IDENTIFIER
    if numeric >= ENOUGH:
        return Kind.IDENTIFIER if IDENTIFIER.search(name) else Kind.NUMBER
    if STATE.search(name) and share(state_of) >= 0.5:
        return Kind.STATE
    different = each(values, lambda v: squeeze(v).casefold()).nunique()
    if len(values) >= 8 and different <= min(60, len(values) / 2):
        return Kind.CATEGORY
    return Kind.TEXT


def kind_of(profile: ColumnProfile):  # noqa: ANN201
    return KINDS.get(profile.kind, KINDS[Kind.TEXT])
