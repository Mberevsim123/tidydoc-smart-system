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

# What they propose can change the table. The flags come last and only say what is left.
CORRECTIONS: tuple[Check, ...] = (
    Spaces(), EmptyWords(), BrokenLetters(), SameStyle(), LikelySlips(), NameCapitals(), TotalRows(), RepeatedRows(),
    LookAlikes(),
)  # fmt: skip
FLAGS: tuple[Check, ...] = (UnusualNumbers(), OpenDates(), ImpossibleValues(), MissingValues())
GENERAL_CHECKS = (*CORRECTIONS, *FLAGS)

__all__ = ["CORRECTIONS", "FLAGS", "GENERAL_CHECKS", "Check", "Context"]
