import shutil
from pathlib import Path


class FileStorage:
    """Files live in folders named by random id; user-supplied names never touch the disk."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _path(self, job_id: str, name: str) -> Path:
        if len(job_id) != 32 or not job_id.isalnum():
            raise ValueError("invalid job id")
        return self.root / job_id / name

    def write(self, job_id: str, name: str, content: bytes) -> None:
        path = self._path(job_id, name)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".part")
        temporary.write_bytes(content)
        temporary.chmod(0o600)
        temporary.replace(path)  # readers see the old file or the new one, never half of one

    def read(self, job_id: str, name: str) -> bytes:
        return self._path(job_id, name).read_bytes()

    def delete(self, job_id: str) -> None:
        shutil.rmtree(self._path(job_id, "x").parent, ignore_errors=True)
