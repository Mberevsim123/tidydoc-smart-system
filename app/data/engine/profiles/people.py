"""Customers, applicants and staff."""

from __future__ import annotations

import re

from ..checks.records import (
    BIRTH,
    ENDS,
    AddressState,
    BirthDates,
    EndsBeforeStart,
    LikelyYear,
    NotNegative,
    OddText,
    OverlappingPeriods,
    PayAddsUp,
    SameWord,
    SharedValue,
)
from ..kinds import Kind
from ..schema import hint
from .base import DataProfile, Role

NAME = re.compile(
    r"^(?:sur|first|last|other|full|customer|client|applicant|candidate|staff|employee)?\s?names?$", re.I
)
ACCOUNT_NUMBER = hint("account ?(?:no|number)", "acct ?(?:no|number)", "nuban", "account")
PAY = hint(
    "salary", "basic", "gross", "net", "allowance", "deductions?", "pension", "paye", "pay", "wages?", "bonus"
)
_LETTER = re.compile(r"[^\W\d_]")

NOT_A_NAME = OddText(
    NAME, "Does not look like a name", lambda v: "@" in v or sum(c.isdigit() for c in v) >= 4
)
NOT_AN_ADDRESS = OddText(
    hint("address"), "Does not look like an address", lambda v: "@" in v or not _LETTER.search(v)
)

OFTEN_BLANK = (
    Role(hint("middle name", "other names?"), optional=True),
    Role(hint("(?:alternative|alternate|second|other|whatsapp) (?:phone|mobile|number|no)", "phone ?2", "mobile ?2"),
         kind=Kind.PHONE, optional=True),
)  # fmt: skip
CONTACT = (
    Role(hint("phones?", "mobile", "gsm", "telephone"), speaks=1, kind=Kind.PHONE),
    Role(hint("e-?mails?"), speaks=1, kind=Kind.EMAIL),
)

_QUALIFICATIONS = {
    word: word
    for word in ("bsc", "ba", "bed", "beng", "btech", "llb", "mbbs", "msc", "ma", "mba", "med", "meng", "mphil", "phd",
                 "pgd", "pgde", "hnd", "ond", "nd", "nce", "ssce", "waec", "neco", "ican", "acca")
} | {"bsced": "bscedu", "bsc(ed)": "bscedu"}  # fmt: skip


class CustomerProfile(DataProfile):
    key = "customers"
    title = "Customers"
    roles = (
        Role(hint("customers?", "clients?"), speaks=3),
        *OFTEN_BLANK, *CONTACT,
        Role(hint("address"), speaks=1),
        Role(hint("states?"), speaks=1, kind=Kind.STATE),
    )  # fmt: skip
    extra_checks = (NOT_A_NAME, NOT_AN_ADDRESS, AddressState())


class ApplicantProfile(DataProfile):
    """A table of applicants. Reading separate CV documents is something else."""

    key = "applicants"
    title = "Applicants and CV records"
    _GRADUATION = hint("graduat(?:ed|ion)", "grad", "year of graduation", "completion year")
    roles = (
        Role(hint("applicants?", "candidates?"), speaks=3),
        *OFTEN_BLANK, *CONTACT,
        Role(hint("qualifications?", "degree", "course of study", "class of degree", "discipline"), speaks=2),
        Role(_GRADUATION, speaks=2),
        Role(hint("institution", "university", "school", "experience", "position applied(?: for)?"), speaks=1),
        Role(BIRTH, kind=Kind.DATE),
        Role(ENDS, kind=Kind.DATE, optional=True),
        Role(hint("states?", "state of origin"), kind=Kind.STATE),
    )  # fmt: skip
    extra_checks = (
        SameWord(hint("qualifications?", "degree"), "Qualification written in the same way", _QUALIFICATIONS),
        NOT_A_NAME, EndsBeforeStart(), OverlappingPeriods(), BirthDates(),
        LikelyYear(_GRADUATION, "Not a likely graduation year", after_birth=12),
    )  # fmt: skip


class StaffProfile(DataProfile):
    key = "staff"
    title = "Staff and payroll"
    roles = (
        Role(hint("staff", "employees?"), speaks=3),
        *OFTEN_BLANK,
        Role(hint("departments?", "dept", "designation", "job title", "grade level", "unit head"), speaks=1),
        Role(ENDS, kind=Kind.DATE, optional=True),
        Role(
            hint("date employed", "employment date", "hire date", "date joined", "resumption date"), speaks=1
        ),
        Role(BIRTH, kind=Kind.DATE),
        Role(PAY, speaks=2, kind=Kind.MONEY),
    )
    extra_checks = (
        NOT_A_NAME, EndsBeforeStart(), BirthDates(), NotNegative(PAY),
        PayAddsUp(hint("gross"), hint("(?:total )?deductions?"), hint("net")),
        SharedValue(ACCOUNT_NUMBER, "The same bank account for several staff"),
    )  # fmt: skip
