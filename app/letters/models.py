from datetime import datetime
from uuid import uuid4

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from ..core.columns import EncryptedJson
from ..core.database import Base, UtcDateTime, now
from ..jobs.models import FileOwner, JobRecord


class LetterJob(JobRecord):
    """One letter and its latest layout."""

    __tablename__ = "letters"

    template: Mapped[str] = mapped_column(String(30))
    details: Mapped[dict] = mapped_column(EncryptedJson("letters.details"))  # fields, look, letterhead
    report: Mapped[dict | None] = mapped_column(EncryptedJson("letters.report"))


class SavedLetterhead(FileOwner, Base):
    """Kept until its owner deletes it. The logo or Word file lies in the file storage under this id."""

    __tablename__ = "letterheads"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid4().hex)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(10))  # "details" or "word"
    contact: Mapped[dict] = mapped_column(EncryptedJson("letterheads.contact"))
    confirmed_at: Mapped[datetime] = mapped_column(UtcDateTime)  # when the user said they may use it
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=now)
