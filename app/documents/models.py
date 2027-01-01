from datetime import datetime
from uuid import uuid4

from sqlalchemy import JSON, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from ..core.columns import EncryptedJson
from ..core.database import Base, UtcDateTime, now
from ..jobs.models import JobRecord


class DocumentJob(JobRecord):
    """One uploaded document and the state of its latest formatting run."""

    __tablename__ = "documents"

    extension: Mapped[str] = mapped_column(String(8))
    instructions: Mapped[str] = mapped_column(Text)
    spec: Mapped[dict] = mapped_column(JSON)
    understood: Mapped[list] = mapped_column(JSON, default=list)
    not_understood: Mapped[list] = mapped_column(JSON, default=list)
    report: Mapped[dict | None] = mapped_column(
        EncryptedJson("documents.report")
    )  # warnings may quote the text


class SavedFormat(Base):
    __tablename__ = "saved_formats"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid4().hex)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(60))
    instructions: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=now)
