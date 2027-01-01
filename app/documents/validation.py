"""Everything uploaded is treated as hostile until it has passed through here."""

from __future__ import annotations

import io
import re
import unicodedata
import zipfile
from pathlib import PurePosixPath, PureWindowsPath

from lxml import etree

from ..core.errors import AppError

MAX_FILES = 3000
MAX_UNPACKED = 250 * 1024 * 1024
MAX_XML_PART = 60 * 1024 * 1024
MAX_TEXT_CHARS = 2_000_000
MAX_PIXELS = 60_000_000
EXTENSIONS = {".docx", ".txt", ".md"}
MAIN_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
RELATIONSHIPS = "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"
# Fields that can pull in other files or start programs.
ACTIVE_FIELDS = re.compile(r"\b(?:DDEAUTO|DDE|INCLUDETEXT|INCLUDEPICTURE|IMPORT|LINK|DATABASE)\b", re.I)
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_PARSER = {"resolve_entities": False, "no_network": True, "load_dtd": False, "huge_tree": False}


def clean_name(raw: str | None) -> tuple[str, str]:
    """Returns (display name, extension). The name is never used as a path."""
    base = PureWindowsPath(PurePosixPath(raw or "").name).name
    base = "".join(c for c in unicodedata.normalize("NFC", base) if c.isprintable() and c not in '<>:"/\\|?*')
    path = PurePosixPath(base.strip(". ") or "document")
    extension = path.suffix.lower()
    if extension not in EXTENSIONS:
        hint = " Open it in Word and save it as .docx first." if extension in {".doc", ".odt", ".rtf"} else ""
        hint = hint or (
            " PDFs cannot be edited reliably: please upload the Word version." if extension == ".pdf" else ""
        )
        raise AppError(f"Please upload a Word document (.docx) or a text file (.txt, .md).{hint}")
    return path.stem[:140] or "document", extension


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


class DocxSanitiser:
    """Checks a .docx package and removes everything that could reach outside the document."""

    def __init__(self, content: bytes) -> None:
        self._content = content

    def run(self) -> bytes:
        if self._content[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            raise AppError(
                "This file is password-protected or in an old Word format. Save it as an ordinary .docx and try again."
            )
        try:
            with zipfile.ZipFile(io.BytesIO(self._content)) as package:
                self._check_package(package)
                return self._rewrite(package)
        except (
            zipfile.BadZipFile,
            NotImplementedError,
            RuntimeError,
            EOFError,
            KeyError,
            etree.XMLSyntaxError,
        ) as error:
            raise AppError("That file is damaged or is not a real Word document.") from error

    def _check_package(self, package: zipfile.ZipFile) -> None:
        entries = package.infolist()
        if len(entries) > MAX_FILES or sum(e.file_size for e in entries) > MAX_UNPACKED:
            raise AppError("That document is too large once unpacked.")
        names = [e.filename for e in entries]
        if len(set(names)) != len(names) or any(
            n.startswith(("/", "\\")) or ".." in n.split("/") for n in names
        ):
            raise AppError("That file is damaged or is not a real Word document.")
        if any("vbaproject" in n.lower() or "/activex/" in n.lower() for n in names):
            raise AppError(
                "Documents with macros are not accepted. Save it as an ordinary .docx and try again."
            )
        if MAIN_TYPE not in package.read("[Content_Types].xml").decode("utf-8", "replace"):
            raise AppError("That file is damaged or is not a real Word document.")

    def _rewrite(self, package: zipfile.ZipFile) -> bytes:
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as clean:
            total = 0
            for entry in package.infolist():
                if entry.is_dir():
                    continue
                # Read with a cap: the size written in a zip header can be a lie.
                with package.open(entry) as stream:
                    data = stream.read(MAX_UNPACKED - total + 1)
                total += len(data)
                if total > MAX_UNPACKED:
                    raise AppError("That document is too large once unpacked.")
                name = entry.filename.lower()
                if name.endswith((".xml", ".rels")):
                    data = self._clean_xml(data, name.endswith(".rels"))
                elif name.endswith((".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp")):
                    self._check_picture(data)
                clean.writestr(entry.filename, data)
        return output.getvalue()

    @staticmethod
    def _clean_xml(data: bytes, relationships: bool) -> bytes:
        if len(data) > MAX_XML_PART:
            raise AppError("That document is too large once unpacked.")
        root = etree.fromstring(data, etree.XMLParser(**_PARSER))
        if root.getroottree().docinfo.doctype:
            raise AppError("That file is damaged or is not a real Word document.")
        changed = False
        if relationships:
            for relation in root.iter(RELATIONSHIPS):
                if relation.get("TargetMode") == "External" and not relation.get("Type", "").endswith(
                    "/hyperlink"
                ):
                    # Linked pictures or templates would make the server call other machines.
                    relation.set("Target", "about:blank")
                    changed = True
        else:
            for field in root.iter(f"{W}instrText", f"{W}fldSimple"):
                code = field.text if field.tag == f"{W}instrText" else field.get(f"{W}instr")
                if code and ACTIVE_FIELDS.search(code):
                    if field.tag == f"{W}instrText":
                        field.text = " QUOTE "
                    else:
                        field.set(f"{W}instr", " QUOTE ")
                    changed = True
            for chunk in list(root.iter(f"{W}altChunk")):
                chunk.getparent().remove(chunk)
                changed = True
        return (
            etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True) if changed else data
        )

    @staticmethod
    def _check_picture(data: bytes) -> None:
        from PIL import Image, UnidentifiedImageError

        try:
            with Image.open(io.BytesIO(data)) as image:
                width, height = image.size
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
            return  # unknown to us; the renderer simply skips pictures it cannot read
        if width * height > MAX_PIXELS:
            raise AppError("One of the pictures in that document is far too large.")
