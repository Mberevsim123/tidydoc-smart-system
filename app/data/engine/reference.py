"""Facts about Nigeria and about email that the checks compare with."""

from __future__ import annotations

from .values import squeeze

STATES = (
    "Abia", "Adamawa", "Akwa Ibom", "Anambra", "Bauchi", "Bayelsa", "Benue", "Borno", "Cross River", "Delta", "Ebonyi",
    "Edo", "Ekiti", "Enugu", "FCT", "Gombe", "Imo", "Jigawa", "Kaduna", "Kano", "Katsina", "Kebbi", "Kogi", "Kwara",
    "Lagos", "Nasarawa", "Niger", "Ogun", "Ondo", "Osun", "Oyo", "Plateau", "Rivers", "Sokoto", "Taraba", "Yobe",
    "Zamfara",
)  # fmt: skip
_GOOD = {"abuja": "FCT", "fct abuja": "FCT", "abuja fct": "FCT", "federal capital territory": "FCT"}
_COMMON_SLIPS = {
    "nassarawa": "Nasarawa", "akwa-ibom": "Akwa Ibom", "akwaibom": "Akwa Ibom", "cross-river": "Cross River",
    "crossriver": "Cross River", "f.c.t": "FCT", "f.c.t.": "FCT", "river": "Rivers", "zamfra": "Zamfara",
    "anambara": "Anambra", "ebonyin": "Ebonyi",
}  # fmt: skip
_BY_NAME = {state.lower(): state for state in STATES} | _GOOD

EMAIL_DOMAINS = (
    "gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com", "live.com", "yahoo.co.uk", "ymail.com",
    "googlemail.com", "aol.com", "protonmail.com",
)  # fmt: skip


def state_of(text: str) -> tuple[str, bool] | None:
    """(official name, is it spelled correctly), or None. "Lagos State" and "LAGOS" are correct spellings of Lagos."""
    name = squeeze(text).lower().replace(",", "")
    name = name.removesuffix(" state").strip() or name
    if name in _BY_NAME:
        return _BY_NAME[name], True
    return (_COMMON_SLIPS[name], False) if name in _COMMON_SLIPS else None
