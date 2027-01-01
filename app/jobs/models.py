from datetime import datetime
from enum import StrEnum
from uuid import uuid4

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from ..core.columns import EncryptedText
from ..core.database import Base, UtcDateTime, now


class Status(StrEnum):
    QUEUED = "queued"
    WORKING = "working"
    READY = "ready"
    FAILED = "failed"


BUSY = (Status.QUEUED, Status.WORKING)


class FileOwner:
    """Marks every table whose rows have a folder of encrypted files, so that changing the master key finds them all."""


class JobRecord(FileOwner, Base):
    """The columns every feature's job table has. Each feature adds its own table and its own columns."""

    __abstract__ = True

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid4().hex)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(EncryptedText("job.name"))
    status: Mapped[str] = mapped_column(String(10), default=Status.QUEUED, index=True)
    revision: Mapped[int] = mapped_column(default=1)
    error: Mapped[str | None] = mapped_column(String(300))
    attempts: Mapped[int] = mapped_column(default=0)
    attention_at: Mapped[datetime | None] = mapped_column(UtcDateTime)  # see runner.py
    sealed: Mapped[bool] = mapped_column(default=True)  # False only for files from before encryption
    fingerprint: Mapped[str | None] = mapped_column(String(64))  # SHA-256 of the original file
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=now)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime, index=True)
