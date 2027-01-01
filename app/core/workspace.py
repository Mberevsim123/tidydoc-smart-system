"""Working copies are readable while LibreOffice uses them. They normally vanish with the job; this removes what a
crash or a power cut left behind."""

import re
import shutil
import tempfile
import time
from pathlib import Path

OURS = re.compile(r"tidydoc-[a-z0-9_]{8}")
MAX_AGE_SECONDS = 3600  # far longer than any job may run


def remove_abandoned_workspaces(root: Path | None = None) -> int:
    removed = 0
    for folder in (root or Path(tempfile.gettempdir())).glob("tidydoc-*"):
        try:
            old = folder.stat().st_mtime < time.time() - MAX_AGE_SECONDS
            if old and OURS.fullmatch(folder.name) and folder.is_dir() and not folder.is_symlink():
                shutil.rmtree(folder, ignore_errors=True)
                removed += 1
        except FileNotFoundError:
            continue  # finished and gone between looking and removing
    return removed
