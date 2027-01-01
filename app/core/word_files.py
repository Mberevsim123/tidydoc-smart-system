"""Makes an uploaded Word file harmless. Used for documents and for letterheads."""

from __future__ import annotations

import io
import re
import zipfile

from lxml import etree

from .errors import AppError
from .packages import OLD_OFFICE, PackageLimits, PackageWording, check_package

LIMITS = PackageLimits()
MAX_PIXELS = 60_000_000
MAIN_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
SAY = PackageWording(
    too_large="That document is too large once unpacked.",
    damaged="That file is damaged or is not a real Word document.",
    macros="Documents with macros are not accepted. Save it as an ordinary .docx and try again.",
)
RELATIONSHIPS = "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"
# Fields that can pull in other files or start programs.
ACTIVE_FIELDS = re.compile(r"\b(?:DDEAUTO|DDE|INCLUDETEXT|INCLUDEPICTURE|IMPORT|LINK|DATABASE)\b", re.I)
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_PARSER = {"resolve_entities": False, "no_network": True, "load_dtd": False, "huge_tree": False}


class DocxSanitiser:
    """Checks a .docx package and removes everything that could reach outside the document."""

    def __init__(self, content: bytes) -> None:
        self._content = content

    def run(self) -> bytes:
        if self._content[:8] == OLD_OFFICE:
            raise AppError(
                "This file is password-protected or in an old Word format. Save it as an ordinary .docx and try again."
            )
        try:
            with zipfile.ZipFile(io.BytesIO(self._content)) as package:
                check_package(package, MAIN_TYPE, LIMITS, SAY)
                return self._rewrite(package)
        except (
            zipfile.BadZipFile,
            NotImplementedError,
            RuntimeError,
            EOFError,
            KeyError,
            etree.XMLSyntaxError,
        ) as error:
            raise AppError(SAY.damaged) from error

    def _rewrite(self, package: zipfile.ZipFile) -> bytes:
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as clean:
            total = 0
            for entry in package.infolist():
                if entry.is_dir():
                    continue
                # Read with a cap: the size written in a zip header can be a lie.
                with package.open(entry) as stream:
                    data = stream.read(LIMITS.unpacked - total + 1)
                total += len(data)
                if total > LIMITS.unpacked:
                    raise AppError(SAY.too_large)
                name = entry.filename.lower()
                if name.endswith((".xml", ".rels")):
                    data = self._clean_xml(data, name.endswith(".rels"))
                elif name.endswith((".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp")):
                    self._check_picture(data)
                clean.writestr(entry.filename, data)
        return output.getvalue()

    @staticmethod
    def _clean_xml(data: bytes, relationships: bool) -> bytes:
        if len(data) > LIMITS.xml_part:
            raise AppError(SAY.too_large)
        root = etree.fromstring(data, etree.XMLParser(**_PARSER))
        if root.getroottree().docinfo.doctype:
            raise AppError(SAY.damaged)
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
