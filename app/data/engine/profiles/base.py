from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace

from ..checks import CORRECTIONS, FLAGS, Check
from ..kinds import Kind
from ..schema import ColumnProfile, Schema


@dataclass(frozen=True)
class Role:
    """What a column with such a name means in this kind of data."""

    name: re.Pattern[str]
    speaks: int = 0  # how strongly it suggests the profile
    kind: Kind | None = None  # used where the values alone did not settle it
    optional: bool = False

    def fits(self, column: ColumnProfile) -> bool:
        return self.name.search(column.plain) is not None


class DataProfile:
    """Rules for one kind of data. To add one: extend this, set what differs, and add it to PROFILES."""

    key = "general"
    title = "General"
    roles: Sequence[Role] = ()
    extra_checks: Sequence[Check] = ()

    @property
    def checks(self) -> tuple[Check, ...]:
        """The extra ones come before the general flags, because they can say more exactly what is wrong."""
        return (*CORRECTIONS, *self.extra_checks, *FLAGS)

    def likeness(self, schema: Schema) -> int:
        return sum(role.speaks for role in self.roles if any(role.fits(c) for c in schema.columns))

    def fit(self, schema: Schema) -> Schema:
        return replace(schema, columns=tuple(self._fit(column) for column in schema.columns))

    def _fit(self, column: ColumnProfile) -> ColumnProfile:
        role = next((r for r in self.roles if r.fits(column)), None)
        if role is None:
            return column
        unsettled = column.kind in (Kind.TEXT, Kind.CATEGORY) or (
            column.kind in (Kind.NUMBER, Kind.IDENTIFIER) and role.kind is Kind.MONEY
        )
        kind = role.kind if role.kind and unsettled else column.kind
        return replace(column, kind=kind, optional=column.optional or role.optional)
