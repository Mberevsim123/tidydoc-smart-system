"""The top of an organisation's letters: made from its details, or taken from its own Word file."""

from __future__ import annotations

import io
from dataclasses import dataclass

from docx import Document
from docx.document import Document as WordDocument
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from PIL import Image, UnidentifiedImageError

MAX_LOGO_PIXELS = 40_000_000
_KEEP = ("styles", "settings", "theme", "fontTable", "numbering", "webSettings", "header", "footer")


class BadLetterhead(Exception):
    """The message is written for the user."""


@dataclass(frozen=True)
class Letterhead:
    name: str = ""
    address: str = ""
    phone: str = ""
    email: str = ""
    colour: str = "0C3B2E"
    logo: bytes | None = None
    word_file: bytes | None = None  # if given, the rest is not used


def clean_logo(content: bytes) -> bytes:
    """Written again as a fresh PNG, so that nothing hidden in the upload survives."""
    try:
        with Image.open(io.BytesIO(content), formats=("PNG", "JPEG")) as picture:
            if picture.width * picture.height > MAX_LOGO_PIXELS:
                raise BadLetterhead("That logo is far too large. Use a picture of about 1,000 pixels.")
            picture.load()
            fresh = picture.convert("RGBA")
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
        raise BadLetterhead("Please use a PNG or JPEG picture as your logo.") from error
    fresh.thumbnail((1000, 1000))
    plain = Image.new("RGBA", fresh.size)
    plain.paste(fresh)
    target = io.BytesIO()
    plain.save(target, "PNG", optimize=True)
    return target.getvalue()


def open_letterhead(word_file: bytes) -> WordDocument:
    """The file with its header, footer and page size, and without anything else that was written in it."""
    try:
        document = Document(io.BytesIO(word_file))
    except Exception as error:  # python-docx raises almost anything for odd files
        raise BadLetterhead(
            "That Word file could not be read. Open it in Word, save it again as .docx, and retry."
        ) from error
    body = document.element.body
    first = next(body.iter(qn("w:sectPr")), None)
    if first is None:
        raise BadLetterhead("That Word file has no page settings. Open it in Word, save it again, and retry.")
    for element in list(body):
        body.remove(element)
    body.append(first)
    for change in first.findall(qn("w:sectPrChange")):
        first.remove(change)
    kinds = first.find(qn("w:type"))
    if kinds is not None:
        first.remove(kinds)
    if not _has_content(document):
        raise BadLetterhead("We found no header or footer in that file. In Word, put your letterhead into the header "
                            "(Insert, then Header) and upload it again.")  # fmt: skip
    _forget_the_rest(document)
    return document


def _has_content(document: WordDocument) -> bool:
    section = document.sections[0]
    parts = (
        section.header,
        section.first_page_header,
        section.even_page_header,
        section.footer,
        section.first_page_footer,
    )
    for part in parts:
        if part.is_linked_to_previous:
            continue
        element = part._element
        if any((t.text or "").strip() for t in element.iter(qn("w:t"))) or any(
            True for _ in element.iter(qn("w:drawing"), qn("w:pict"))
        ):
            return True
    return False


def _forget_the_rest(document: WordDocument) -> None:
    """Comments, footnotes, old pictures and the small preview would otherwise travel with every letter."""
    part = document.part
    for key, relation in list(part.rels.items()):
        if relation.reltype.rsplit("/", 1)[-1] not in _KEEP:
            part.rels.pop(key)
    for key, relation in list(part.package.rels.items()):
        if relation.reltype.rsplit("/", 1)[-1] not in (
            "officeDocument",
            "core-properties",
            "extended-properties",
        ):
            part.package.rels.pop(key)
    settings = document.settings.element
    for name in (
        "w:footnotePr",
        "w:endnotePr",
        "w:mailMerge",
        "w:attachedTemplate",
        "w:documentProtection",
        "w:trackRevisions",
    ):
        for element in settings.findall(qn(name)):
            settings.remove(element)
    about = document.core_properties
    for name in ("author", "last_modified_by", "title", "subject", "comments", "keywords", "category"):
        setattr(about, name, "")


def draw_letterhead(document: WordDocument, head: Letterhead, font: str) -> None:
    """On the first page only, as organisations do."""
    section = document.sections[0]
    section.different_first_page_header_footer = True
    header = section.first_page_header
    header.is_linked_to_previous = False
    section.header_distance = Cm(1.2)
    width = section.page_width - section.left_margin - section.right_margin
    start = header.paragraphs[0]
    if head.logo:
        table = header.add_table(1, 2, width)
        table.alignment = WD_TABLE_ALIGNMENT.LEFT
        table.autofit = False
        picture, words = table.rows[0].cells
        picture.width, words.width = Cm(4), width - Cm(4)
        table.columns[0].width, table.columns[1].width = Cm(4), width - Cm(4)
        with Image.open(io.BytesIO(head.logo)) as logo:
            wide = logo.width / logo.height > 3.6 / 2.4
        picture.paragraphs[0].add_run().add_picture(
            io.BytesIO(head.logo), **({"width": Cm(3.6)} if wide else {"height": Cm(2.4)})
        )
        paragraph, align = words.paragraphs[0], WD_ALIGN_PARAGRAPH.LEFT
        add = words.add_paragraph
        last = header.add_paragraph()
        start._element.getparent().remove(start._element)
    else:
        paragraph, align, add = start, WD_ALIGN_PARAGRAPH.CENTER, header.add_paragraph
        last = None
    colour = RGBColor.from_string(head.colour)
    _write(paragraph, head.name, font, 18, align, colour, bold=True)
    contact = "  |  ".join(text for text in (head.phone, head.email) if text)
    for line in (*head.address.split("\n"), contact):
        if line.strip():
            _write(add(), line.strip(), font, 9.5, align)
    _rule(last if last is not None else header.add_paragraph(), head.colour)


def _write(
    paragraph, text: str, font: str, size: float, align, colour: RGBColor | None = None, bold: bool = False
) -> None:  # noqa: ANN001
    paragraph.alignment = align
    paragraph.paragraph_format.space_after = Pt(1)
    run = paragraph.add_run(text)
    set_font(run, font, size)
    run.bold = bold
    if colour is not None:
        run.font.color.rgb = colour


def _rule(paragraph, colour: str) -> None:  # noqa: ANN001
    paragraph.paragraph_format.space_after = Pt(6)
    paragraph.paragraph_format.line_spacing = Pt(6)
    borders, line = OxmlElement("w:pBdr"), OxmlElement("w:bottom")
    for name, value in (("val", "single"), ("sz", "12"), ("space", "1"), ("color", colour)):
        line.set(qn(f"w:{name}"), value)
    borders.append(line)
    paragraph._element.get_or_add_pPr().insert_element_before(
        borders, "w:shd", "w:tabs", "w:suppressAutoHyphens", "w:spacing", "w:ind", "w:jc", "w:rPr")  # fmt: skip


def set_font(run, font: str, size: float) -> None:  # noqa: ANN001
    run.font.name = font
    fonts = run._element.get_or_add_rPr().get_or_add_rFonts()
    for script in ("ascii", "hAnsi", "cs", "eastAsia"):
        fonts.set(qn(f"w:{script}"), font)
    run.font.size = Pt(size)
