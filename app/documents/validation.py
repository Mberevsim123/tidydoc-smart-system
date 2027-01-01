"""Everything uploaded is treated as hostile until it has passed through here."""

from __future__ import annotations

from ..core.errors import AppError
from ..core.names import split_filename
from ..core.word_files import DocxSanitiser

MAX_TEXT_CHARS = 2_000_000
EXTENSIONS = {".docx", ".txt", ".md"}


def clean_name(raw: str | None) -> tuple[str, str]:
    """Returns (display name, extension). The name is never used as a path."""
    stem, extension = split_filename(raw)
    if extension not in EXTENSIONS:
        hint = " Open it in Word and save it as .docx first." if extension in {".doc", ".odt", ".rtf"} else ""
        hint = hint or (
            " PDFs cannot be edited reliably: please upload the Word version." if extension == ".pdf" else ""
        )
        raise AppError(f"Please upload a Word document (.docx) or a text file (.txt, .md).{hint}")
    return stem, extension


def check_upload(content: bytes, extension: str) -> bytes:
    if not content.strip():
        raise AppError("That file is empty.")
    if extension == ".docx":
        return DocxSanitiser(content).run()
    if b"\x00" in content and content[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        raise AppError("That does not look like a text file.")
    if len(content) > MAX_TEXT_CHARS * 2:
        raise AppError("That text is too long.")
    return content
