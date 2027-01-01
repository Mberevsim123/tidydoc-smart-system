"""Who did what, and when. Ids and counts only, never the data itself."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import JSON, String, delete
from sqlalchemy.orm import Mapped, Session, mapped_column

from .database import Base, UtcDateTime, now


class AuditEvent(Base):
    """Not tied to the users table, so that the record of a deletion outlives the account."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(UtcDateTime, default=now, index=True)
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    action: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(20))
    job_id: Mapped[str] = mapped_column(String(32))
    counts: Mapped[dict] = mapped_column(JSON, default=dict)


def record(
    db: Session, user_id: str, action: str, kind: str, job_id: str, counts: dict[str, int] | None = None
) -> None:
    """Part of the caller's transaction: either both are saved or neither."""
    clean = {
        name: int(count) for name, count in (counts or {}).items()
    }  # a text here would be a mistake, so it fails
    db.add(AuditEvent(user_id=user_id, action=action, kind=kind, job_id=job_id, counts=clean))


def forget_old(db: Session, days: int) -> None:
    db.execute(delete(AuditEvent).where(AuditEvent.at <= now() - timedelta(days=days)))
    db.commit()
