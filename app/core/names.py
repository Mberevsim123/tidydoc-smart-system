from __future__ import annotations

import unicodedata
from pathlib import PurePosixPath, PureWindowsPath


def split_filename(raw: str | None) -> tuple[str, str]:
    """(display name, extension in small letters). The name is never used as a path."""
    base = PureWindowsPath(PurePosixPath(raw or "").name).name
    base = "".join(c for c in unicodedata.normalize("NFC", base) if c.isprintable() and c not in '<>:"/\\|?*')
    path = PurePosixPath(base.strip(". ") or "document")
    return path.stem[:140] or "document", path.suffix.lower()
