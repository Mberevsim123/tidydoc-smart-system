from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from ..core.columns import EncryptedJson
from ..jobs.models import JobRecord


class CleaningJob(JobRecord):
    """One uploaded table and the state of its latest run. Cell values live in encrypted files, not here."""

    __tablename__ = "cleanings"

    extension: Mapped[str] = mapped_column(String(8))
    task: Mapped[str] = mapped_column(String(10), default="clean")  # or "training"
    settings: Mapped[dict] = mapped_column(EncryptedJson("cleanings.settings"))  # names sheets and columns
    decisions: Mapped[list] = mapped_column(EncryptedJson("cleanings.decisions"))  # typed values
    summary: Mapped[dict | None] = mapped_column(EncryptedJson("cleanings.summary"))
    training: Mapped[dict | None] = mapped_column(EncryptedJson("cleanings.training"))
