"""Keeps people's letterheads: encrypted, and visible to their owner only."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core import audit
from ..core.database import now
from ..core.errors import AppError, NotFound
from ..core.word_files import DocxSanitiser
from ..jobs.storage import FileRef, FileStorage
from .engine.letterhead import BadLetterhead, Letterhead, clean_logo, open_letterhead
from .models import SavedLetterhead

LOGO, WORD_FILE = "logo.png", "letterhead.docx"
MOST = 10


class LetterheadStore:
    def __init__(self, files: FileStorage) -> None:
        self._files = files

    def add(self, db: Session, user_id: str, contact: dict[str, str], logo: bytes | None,
            word_file: bytes | None, confirmed: bool) -> SavedLetterhead:  # fmt: skip
        if not confirmed:
            raise AppError("Please confirm that you may use this letterhead.")
        mine = select(func.count()).select_from(SavedLetterhead).where(SavedLetterhead.user_id == user_id)
        if db.scalar(mine) >= MOST:
            raise AppError(f"You can keep up to {MOST} letterheads. Delete one first.")
        files: dict[str, bytes] = {}
        try:
            if word_file is not None:
                files[WORD_FILE] = DocxSanitiser(word_file).run()
                open_letterhead(files[WORD_FILE])  # tells the user now, not when the letter fails
            elif logo is not None:
                files[LOGO] = clean_logo(logo)
        except BadLetterhead as error:
            raise AppError(str(error)) from error
        saved = SavedLetterhead(user_id=user_id, source="word" if word_file is not None else "details",
                                contact=contact, confirmed_at=now())  # fmt: skip
        db.add(saved)
        db.flush()
        for name, content in files.items():
            self._files.write(FileRef(user_id, saved.id, name), content)
        audit.record(db, user_id, "uploaded", "letterhead", saved.id)
        db.commit()
        return saved

    def list(self, db: Session, user_id: str) -> list[SavedLetterhead]:
        mine = select(SavedLetterhead).where(SavedLetterhead.user_id == user_id)
        return list(db.scalars(mine.order_by(SavedLetterhead.created_at.desc())))

    def get(self, db: Session, user_id: str, letterhead_id: str) -> SavedLetterhead:
        mine = (SavedLetterhead.id == letterhead_id, SavedLetterhead.user_id == user_id)
        saved = db.scalar(select(SavedLetterhead).where(*mine))
        if saved is None:
            raise NotFound("That letterhead is no longer there. Please choose another one.")
        return saved

    def load(self, db: Session, user_id: str, letterhead_id: str) -> Letterhead:
        saved = self.get(db, user_id, letterhead_id)
        held = {
            name: self._files.read(FileRef(user_id, saved.id, name)) for name in self._files.names(saved.id)
        }
        return Letterhead(**saved.contact, logo=held.get(LOGO), word_file=held.get(WORD_FILE))

    def delete(self, db: Session, user_id: str, letterhead_id: str) -> None:
        saved = self.get(db, user_id, letterhead_id)
        self._files.delete(saved.id)
        db.delete(saved)
        audit.record(db, user_id, "deleted", "letterhead", letterhead_id)
        db.commit()

    def delete_all_for(self, db: Session, user_id: str) -> None:
        """Goes by ids, so that one unreadable row cannot stop the deletion."""
        for letterhead_id in db.scalars(
            select(SavedLetterhead.id).where(SavedLetterhead.user_id == user_id)
        ).all():
            self._files.delete(letterhead_id)
        db.query(SavedLetterhead).where(SavedLetterhead.user_id == user_id).delete(synchronize_session=False)
