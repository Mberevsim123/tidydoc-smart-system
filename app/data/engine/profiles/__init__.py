"""One class for each kind of data."""

from ..schema import Schema
from .bank import BankProfile
from .base import DataProfile, Role
from .people import ApplicantProfile, CustomerProfile, StaffProfile
from .stock import StockProfile

GENERAL = DataProfile()
PROFILES: dict[str, DataProfile] = {
    profile.key: profile
    for profile in (
        GENERAL,
        CustomerProfile(),
        ApplicantProfile(),
        BankProfile(),
        StaffProfile(),
        StockProfile(),
    )
}
ENOUGH = 3


def suggest_profile(schema: Schema) -> DataProfile:
    """The one that the column names speak for most. The user can always choose another."""
    best = max(PROFILES.values(), key=lambda profile: profile.likeness(schema))  # the first one wins a tie
    return best if best.likeness(schema) >= ENOUGH else GENERAL


__all__ = ["GENERAL", "PROFILES", "DataProfile", "Role", "suggest_profile"]
