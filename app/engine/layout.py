"""Pages: paper, margins, the split between preliminary pages and chapters, and page numbers."""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass

from docx.document import Document as WordDocument
from docx.enum.section import WD_ORIENT
from docx.oxml.ns import qn
from docx.section import Section
from docx.shared import Cm
from lxml.etree import _Element as Element

from ..spec.models import FormatSpec, Paper
from .ooxml import PPR, SECT, P, child, drop, field_char, field_code, make, new_paragraph, new_run, text_of
from .styler import ALIGN

PAPER = {Paper.A4: (21.0, 29.7), Paper.LETTER: (21.59, 27.94), Paper.LEGAL: (21.59, 35.56)}


def to_roman(number: int) -> str:
    result = ""
    for value, mark in ((100, "c"), (90, "xc"), (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"),
                        (4, "iv"), (1, "i")):  # fmt: skip
        while number >= value:
            result, number = result + mark, number - value
    return result


@dataclass
class PageNumbers:
    """Converts a physical page (0-based) into the number printed on it."""

    roman_prelims: bool = False
    main_page: int | None = None

    def printed(self, page: int) -> str:
        if not self.roman_prelims or self.main_page is None:
            return str(page + 1)
        return to_roman(page + 1) if page < self.main_page else str(page - self.main_page + 1)


class PageLayout:
    def __init__(self, document: WordDocument, spec: FormatSpec) -> None:
        self._document = document
        self._spec = spec

    def apply_page_size(self) -> None:
        page = self._spec.page
        for section in self._document.sections:
            short, long = PAPER[page.paper]
            landscape = (section.orientation == WD_ORIENT.LANDSCAPE if page.landscape is None
                         else page.landscape)  # fmt: skip
            section.orientation = WD_ORIENT.LANDSCAPE if landscape else WD_ORIENT.PORTRAIT
            section.page_width, section.page_height = (
                (Cm(long), Cm(short)) if landscape else (Cm(short), Cm(long))
            )
            section.top_margin, section.bottom_margin = Cm(page.top), Cm(page.bottom)
            section.left_margin, section.right_margin = Cm(page.left), Cm(page.right)
            section.gutter = 0
            section.header_distance = Cm(min(1.25, page.top / 2))
            section.footer_distance = Cm(min(1.25, page.bottom / 2))

    def split_before(self, main: Element) -> None:
        """Starts a new section at chapter one so its numbering can restart."""
        governing = next(
            (s for s in self._document.element.body.iter(SECT) if _comes_after(s, main)),
            self._document.element.body.sectPr,
        )
        previous = main.getprevious()
        if previous is not None and previous.tag == P and previous.find(f"{PPR}/{SECT}") is not None:
            return  # the author already has a section break here
        if previous is None or previous.tag != P:
            previous = new_paragraph()
            main.addprevious(previous)
        ppr = previous.get_or_add_pPr()
        ppr.append(copy.deepcopy(governing))
        # Headers and footers stay with the first section; later sections inherit them.
        for reference in [
            c for c in governing if c.tag in (qn("w:headerReference"), qn("w:footerReference"))
        ]:
            governing.remove(reference)

    def number_pages(self, main: Element | None, hide_first: bool) -> None:
        numbering = self._spec.numbering
        sections = list(self._document.sections)
        for section in sections:
            drop(section._sectPr, ["w:pgNumType", "w:titlePg"])
            kind = child(section._sectPr, "w:type")
            if kind is not None and kind.get(qn("w:val")) in ("oddPage", "evenPage"):
                kind.set(qn("w:val"), "nextPage")
        drop(self._document.settings.element, ["w:evenAndOddHeaders"])
        if not numbering.enabled:
            for section in sections:
                for area in (section.header, section.footer):
                    _remove_numbers(area)
            return
        first = sections[0]
        for section in sections[1:]:
            section.header.is_linked_to_previous = section.footer.is_linked_to_previous = True
        for area in (first.header, first.footer):
            _remove_numbers(area)
        self._write_number(first.header if numbering.in_header else first.footer)
        if hide_first:
            first.different_first_page_header_footer = True
            for section in sections[1:]:
                section.different_first_page_header_footer = False
        if numbering.roman_prelims and main is not None:
            reached = False
            for section in sections:
                is_last_before = not reached and not _section_contains(section, main)
                if is_last_before:
                    _number_type(section, fmt="lowerRoman")
                elif not reached:
                    _number_type(section, fmt="decimal", start="1")
                    reached = True
                else:
                    _number_type(section, fmt="decimal")

    def _write_number(self, area) -> None:  # noqa: ANN001 - header or footer
        area.is_linked_to_previous = False
        empty = [p for p in area.paragraphs if not p.text.strip() and not len(p._p.findall(qn("w:r")))]
        paragraph = empty[0] if empty else area.add_paragraph()
        for run in (
            field_char("begin"),
            field_code("PAGE"),
            field_char("separate"),
            new_run("1"),
            field_char("end"),
        ):
            paragraph._p.append(run)
        drop(paragraph._p.pPr, ["w:jc", "w:ind", "w:pStyle"])
        paragraph.alignment = ALIGN[self._spec.numbering.align]


def _number_type(section: Section, **values: str) -> None:
    node = make("w:pgNumType", **values)
    properties = section._sectPr
    followers = {qn(f"w:{n}") for n in ("cols", "formProt", "vAlign", "noEndnote", "titlePg", "textDirection",
                                        "bidi", "rtlGutter", "docGrid", "printerSettings", "sectPrChange")}  # fmt: skip
    for index, existing in enumerate(properties):
        if existing.tag in followers:
            properties.insert(index, node)
            return
    properties.append(node)


def _comes_after(section: Element, main: Element) -> bool:
    return _position(section) >= _position(main)


def _section_contains(section: Section, main: Element) -> bool:
    return _position(section._sectPr) >= _position(main)


def _position(element: Element) -> int:
    """Index of the top-level body child that holds this element."""
    while element.getparent().tag != qn("w:body"):
        element = element.getparent()
    return element.getparent().index(element)


def _remove_numbers(area) -> None:  # noqa: ANN001
    """Deletes old page-number lines but leaves real header or footer text alone."""
    if area.is_linked_to_previous:
        return
    for sdt in list(area._element.iter(qn("w:sdt"))):
        if any("PAGE" in (i.text or "") for i in sdt.iter(qn("w:instrText"))) and not re.search(
            r"[A-Za-z]{2,}",
            "".join(t.text or "" for t in sdt.iter(qn("w:t"))).replace("Page", "").replace("of", ""),
        ):
            sdt.getparent().replace(sdt, new_paragraph())
    for paragraph in list(area._element.iter(P)):
        has_field = any("PAGE" in (i.text or "") for i in paragraph.iter(qn("w:instrText"))) or any(
            "PAGE" in s.get(qn("w:instr"), "") for s in paragraph.iter(qn("w:fldSimple"))
        )
        words_left = re.sub(r"\b(?:page|of)\b|[\W\d]|\b[ivxlc]+\b", "", text_of(paragraph), flags=re.I)
        if has_field and not words_left:
            for node in [c for c in paragraph if c.tag != PPR]:
                paragraph.remove(node)
