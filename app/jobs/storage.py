from __future__ import annotations

import io
import logging
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from ..core.crypto import FileCipher, SealBroken
from ..core.errors import Refused

log = logging.getLogger("tidydoc.security")


@dataclass(frozen=True)
class FileRef:
    """Which file, whose it is, and whether it must be encrypted (only files from before encryption are not)."""

    owner_id: str
    job_id: str
    name: str
    sealed: bool = True

    @property
    def identity(self) -> str:
        return f"{self.owner_id}/{self.job_id}/{self.name}"


class FileStorage:
    """Encrypted files in folders named by random id; user-supplied names never touch the disk."""

    def __init__(self, root: Path, cipher: FileCipher) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._cipher = cipher

    def _folder(self, job_id: str) -> Path:
        if len(job_id) != 32 or not job_id.isalnum():
            raise ValueError("invalid job id")
        return self.root / job_id

    def write(self, ref: FileRef, content: bytes | BinaryIO) -> None:
        source = io.BytesIO(content) if isinstance(content, bytes) else content
        self._replace(ref, lambda target: self._cipher.seal(source, target, ref.identity))

    def read(self, ref: FileRef) -> bytes:
        return b"".join(self.chunks(ref))

    def chunks(self, ref: FileRef) -> Iterator[bytes]:
        """For large files. Do not use the pieces until the last one has arrived without an error."""
        with (self._folder(ref.job_id) / ref.name).open("rb") as file:
            try:
                if ref.sealed or file.read(len(FileCipher.MAGIC)) == FileCipher.MAGIC:
                    file.seek(0)
                    yield from self._cipher.open(file, ref.identity)
                    return
            except SealBroken as error:
                log.warning("file refused: job=%s file=%s reason=%s", ref.job_id, ref.name, error)
                raise Refused from None
            file.seek(0)
            while chunk := file.read(1 << 18):
                yield chunk

    def reseal(self, ref: FileRef) -> bool:
        """Moves one file to the current master key. False when there was nothing to do."""
        path = self._folder(ref.job_id) / ref.name
        with path.open("rb") as file:
            if not ref.sealed and file.read(len(FileCipher.MAGIC)) != FileCipher.MAGIC:
                return False
            file.seek(0)
            if self._cipher.version_of(file) == self._cipher.current:
                return False
            file.seek(0)
            self._replace(ref, lambda target: self._cipher.reseal(file, target, ref.identity))
        return True

    def names(self, job_id: str) -> list[str]:
        folder = self._folder(job_id)
        return sorted(p.name for p in folder.iterdir() if p.suffix != ".part") if folder.exists() else []

    def delete(self, job_id: str) -> None:
        shutil.rmtree(self._folder(job_id), ignore_errors=True)

    def _replace(self, ref: FileRef, fill) -> None:  # noqa: ANN001
        path = self._folder(ref.job_id) / ref.name
        path.parent.mkdir(mode=0o700, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".part")
        with temporary.open("wb") as target:
            temporary.chmod(0o600)
            fill(target)
        temporary.replace(path)  # readers see the old file or the new one, never half of one
