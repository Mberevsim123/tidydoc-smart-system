"""The checks that run on every file, in this order. Earlier ones make the work of later ones easier."""

from .base import Check, Context
from .rows import LookAlikes, RepeatedRows, TotalRows
from .values import (
    BrokenLetters,
    EmptyWords,
    ImpossibleValues,
    LikelySlips,
    MissingValues,
    NameCapitals,
    OpenDates,
    SameStyle,
    Spaces,
    UnusualNumbers,
)

GENERAL_CHECKS: tuple[Check, ...] = (
    Spaces(), EmptyWords(), BrokenLetters(), SameStyle(), LikelySlips(), NameCapitals(), TotalRows(), RepeatedRows(),
    LookAlikes(), UnusualNumbers(), OpenDates(), ImpossibleValues(), MissingValues(),
)  # fmt: skip

__all__ = ["GENERAL_CHECKS", "Check", "Context"]
