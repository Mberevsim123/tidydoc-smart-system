"""Everything uploaded for cleaning is treated as hostile until it has passed through here.

The file itself is never changed: it is accepted exactly as it is, or refused.
"""

from __future__ import annotations

import io
import zipfile

from ..core.errors import AppError
from ..core.packages import OLD_OFFICE, PackageLimits, PackageWording, check_package

WORKBOOK = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
LIMITS = PackageLimits(unpacked=200 * 1024 * 1024, xml_part=150 * 1024 * 1024)
SAY = PackageWording(
    too_large="That workbook is too large once unpacked. Split it into smaller files and try again.",
    damaged="That file is damaged or is not a real Excel workbook.",
    macros="Workbooks with macros are not accepted. Save it as an ordinary .xlsx and try again.",
)
PIECE = 1 << 20


def check_data_upload(content: bytes, extension: str) -> None:
    if not content.strip():
        raise AppError("That file is empty.")
    if extension == ".xlsx":
        _check_workbook(content)
    elif extension != ".csv":
        raise AppError("Please upload an Excel workbook (.xlsx) or a .csv file.")
    elif content[:4] == b"PK\x03\x04" or content[:8] == OLD_OFFICE:
        raise AppError("That is an Excel workbook with a .csv name. Save it as .xlsx and try again.")
    elif b"\x00" in content and content[:2] not in (b"\xff\xfe", b"\xfe\xff"):
        raise AppError("That does not look like a CSV file.")


def _check_workbook(content: bytes) -> None:
    if content[:8] == OLD_OFFICE:
        raise AppError(
            "This file is password-protected or in the old .xls format. Save it as .xlsx and try again."
        )
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as package:
            check_package(package, WORKBOOK, LIMITS, SAY)
            total = 0
            for entry in package.infolist():
                total += _check_part(package, entry, LIMITS.unpacked - total)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, KeyError, OSError) as error:
        raise AppError(SAY.damaged) from error


def _check_part(package: zipfile.ZipFile, entry: zipfile.ZipInfo, room: int) -> int:
    """Measures what really comes out: the size written in a zip header can be a lie."""
    is_xml = entry.filename.lower().endswith((".xml", ".rels", ".vml"))
    size, tail = 0, b""
    with package.open(entry) as stream:
        while piece := stream.read(PIECE):
            if is_xml:
                # Zero bytes are dropped so that UTF-16 cannot hide anything.
                text = piece.replace(b"\x00", b"")
                if not size and not text.lstrip(b"\xef\xbb\xbf\xff\xfe \t\r\n").startswith(b"<"):
                    raise AppError(SAY.damaged)
                # A document type is how XML attacks are written. Excel never uses one, and in cell text
                # the "<" would be written as "&lt;".
                if b"<!DOCTYPE" in tail + text or b"<!ENTITY" in tail + text:
                    raise AppError(SAY.damaged)
                tail = text[-16:]
            size += len(piece)
            if size > room or (is_xml and size > LIMITS.xml_part):
                raise AppError(SAY.too_large)
    return size
