from __future__ import annotations

from dataclasses import replace

from ..checks.records import RunningBalance
from ..kinds import Kind
from ..schema import Schema, hint
from .base import DataProfile, Role
from .people import ACCOUNT_NUMBER

DEBIT = hint("debits?", "withdrawals?", "money out", "paid out", "dr")
CREDIT = hint("credits?", "deposits?", "money in", "paid in", "lodge?ments?", "cr")
BALANCE = hint("balance", "bal")


class BankProfile(DataProfile):
    """The strict one. Everything except dates is locked: spaces and the way of writing may change, a value never.

    No row can be removed, and nothing is suggested for a locked column. The session enforces this for every check,
    and the reconciliation proves it again afterwards.
    """

    key = "bank"
    title = "Bank and transactions"
    roles = (
        Role(DEBIT, speaks=2, kind=Kind.MONEY, optional=True),
        Role(CREDIT, speaks=1, kind=Kind.MONEY, optional=True),
        Role(BALANCE, speaks=1, kind=Kind.MONEY),
        Role(hint("amount"), kind=Kind.MONEY),
        Role(hint("narrations?", "description", "particulars", "transaction details", "remarks?"), speaks=2,
             optional=True),
        Role(hint("value date", "transaction date", "trans date", "posting date"), speaks=1),
        Role(hint("ref", "reference", "cheque ?(?:no|number)?"), optional=True),
    )  # fmt: skip
    extra_checks = (RunningBalance(DEBIT, CREDIT, BALANCE, ACCOUNT_NUMBER),)

    def fit(self, schema: Schema) -> Schema:
        fitted = super().fit(schema)
        columns = tuple(replace(c, locked=c.kind is not Kind.DATE) for c in fitted.columns)
        return replace(fitted, columns=columns, rows_locked=True)
