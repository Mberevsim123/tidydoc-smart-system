"""Moves everything to the current master key, so that an old key can be retired."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Table, select, true, type_coerce, update
from sqlalchemy.orm import Session
from sqlalchemy.types import Text

from ..core.columns import EncryptedText
from ..core.crypto import SealBroken, TextCipher
from ..core.database import Base
from ..core.errors import Refused
from .models import FileOwner
from .storage import FileRef, FileStorage


@dataclass
class Moved:
    files: int = 0
    values: int = 0
    failed: int = 0


class KeyRotation:
    def __init__(self, db: Session, files: FileStorage, texts: TextCipher) -> None:
        self._db = db
        self._files = files
        self._texts = texts

    def run(self) -> Moved:
        moved = Moved()
        for table in Base.metadata.sorted_tables:
            self._move_values(table, moved)
        owners = {m.class_ for m in Base.registry.mappers if issubclass(m.class_, FileOwner)}
        for model in sorted(owners, key=lambda m: m.__tablename__):
            self._move_files(model, moved)
        return moved

    def _move_values(self, table: Table, moved: Moved) -> None:
        key = list(table.primary_key)
        for column in (c for c in table.columns if isinstance(c.type, EncryptedText)):
            stored = type_coerce(column, Text)  # the encrypted form, as it is in the database
            rows = self._db.execute(select(*key, stored).where(column.is_not(None))).all()
            for *identity, token in rows:
                if self._texts.is_current(token):
                    continue
                try:
                    fresh = self._texts.seal(
                        self._texts.open(token, column.type.purpose), column.type.purpose
                    )
                except SealBroken:
                    moved.failed += 1
                    continue
                same_row = [k == v for k, v in zip(key, identity, strict=True)]
                # Only if nobody changed the value meanwhile.
                done = self._db.execute(
                    update(table).where(*same_row, stored == token).values({column: type_coerce(fresh, Text)})
                )
                moved.values += done.rowcount
            self._db.commit()

    def _move_files(self, model: type[FileOwner], moved: Moved) -> None:
        sealed_column = getattr(model, "sealed", true())  # only jobs are old enough to have open files
        for job_id, owner_id, sealed in self._db.execute(
            select(model.id, model.user_id, sealed_column)
        ).all():
            for name in self._files.names(job_id):
                try:
                    moved.files += self._files.reseal(FileRef(owner_id, job_id, name, sealed))
                except FileNotFoundError:
                    continue  # deleted by its owner meanwhile
                except (SealBroken, Refused):
                    moved.failed += 1
