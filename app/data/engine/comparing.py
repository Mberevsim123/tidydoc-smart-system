from __future__ import annotations

import pandas as pd

from .kinds import each
from .values import is_empty, squeeze


def comparable(frame: pd.DataFrame) -> pd.DataFrame:
    """Without differences that do not matter: spaces, capitals, and the ways to write "empty"."""
    return frame.apply(lambda c: each(c, lambda v: "" if is_empty(v) else squeeze(v).casefold()))
