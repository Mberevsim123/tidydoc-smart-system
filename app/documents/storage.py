"""Moved to app/jobs/storage.py, which every feature shares. Kept so that old imports still work."""

from ..jobs.storage import FileStorage

__all__ = ["FileStorage"]
