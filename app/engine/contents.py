"""Contents list, list of tables and list of figures, with page numbers that are already right.

Word only fills these in when somebody presses "Update field". Here the real layout is measured
first, so the numbers are correct on opening, and the lists remain genuine Word fields."""

from __future__ import annotations

import re
from dataclasses import dataclass

from docx.document import Document as WordDocument
from docx.enum.text import WD_TAB_ALIGNMENT, WD_TAB_LEADER
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from lxml.etree import _Element as Element

from ..spec.models import FormatSpec, LetterCase
from .ooxml import (
    BOOKMARK_PREFIX,
    GENERATED_TAG,
    field_char,
    field_code,
    make,
    new_paragraph,
    new_run,
    set_outline_level,
)
from .renderer import OutlineEntry
from .structure import Block, Role
from .styler import CONTENTS_HEADING, FIGURE_CAPTION, TABLE_CAPTION

CAPTIONS = (Role.TABLE_CAPTION, Role.FIGURE_CAPTION)


@dataclass
class Entry:
    block: Block
    number: Element  # the w:t that shows the page number


class ContentsBuilder:
    def __init__(self, document: WordDocument, spec: FormatSpec, blocks: list[Block]) -> None:
        self._document = document
        self._spec = spec
        self._targets = [b for b in blocks if b.role is Role.HEADING or b.role in CAPTIONS]
        self._entries: list[Entry] = []
        existing = [int(b.get(qn("w:id"), 0)) for b in document.element.body.iter(qn("w:bookmarkStart"))
                    if b.get(qn("w:id"), "0").isdigit()]  # fmt: skip
        self._next_bookmark = max(existing, default=0) + 1

    @property
    def is_empty(self) -> bool:
        return not self._entries

    def insert(self, kind: str, before: Element, new_page: bool) -> bool:
        title, roles, code, styles = {
            "contents": ("TABLE OF CONTENTS", (Role.HEADING,), r'TOC \o "1-3" \h \z', "toc {}"),
            "tables": ("LIST OF TABLES", (Role.TABLE_CAPTION,), rf'TOC \h \z \t "{TABLE_CAPTION},1"',
                       "table of figures"),
            "figures": ("LIST OF FIGURES", (Role.FIGURE_CAPTION,), rf'TOC \h \z \t "{FIGURE_CAPTION},1"',
                        "table of figures"),
        }[kind]  # fmt: skip
        targets = [b for b in self._targets if b.role in roles]
        if not targets:
            return False
        sdt = OxmlElement("w:sdt")
        properties = OxmlElement("w:sdtPr")
        properties.append(make("w:tag", val=GENERATED_TAG))
        content = OxmlElement("w:sdtContent")
        sdt.append(properties)
        sdt.append(content)
        heading = new_paragraph(title, self._document.styles[CONTENTS_HEADING].style_id)
        if new_page:
            heading.pPr.append(OxmlElement("w:pageBreakBefore"))
        content.append(heading)
        for index, block in enumerate(targets):
            line = self._line(block, styles.format(block.level))
            if index == 0:
                for position, run in enumerate(
                    (field_char("begin"), field_code(code), field_char("separate"))
                ):
                    line.insert(1 + position, run)
            if index == len(targets) - 1:
                line.append(field_char("end"))
            content.append(line)
        before.addprevious(sdt)
        return True

    def _line(self, block: Block, style: str) -> Element:
        name = self._bookmark(block.element)
        text = block.text
        if block.role is Role.HEADING and self._spec.heading(block.level).case is LetterCase.UPPER:
            text = text.upper()
        line = new_paragraph("", self._document.styles[style].style_id)
        link = make("w:hyperlink", anchor=name, history="1")
        link.append(new_run(text))
        tab = OxmlElement("w:r")
        tab.append(OxmlElement("w:tab"))
        number = new_run("0")
        for run in (tab, field_char("begin"), field_code(rf"PAGEREF {name} \h"), field_char("separate"), number,
                    field_char("end")):  # fmt: skip
            link.append(run)
        line.append(link)
        self._entries.append(Entry(block, number.find(qn("w:t"))))
        return line

    def _bookmark(self, paragraph: Element) -> str:
        identifier, self._next_bookmark = self._next_bookmark, self._next_bookmark + 1
        name = f"{BOOKMARK_PREFIX}{identifier:08d}"
        position = 1 if paragraph.pPr is not None else 0
        paragraph.insert(position, make("w:bookmarkStart", id=identifier, name=name))
        paragraph.append(make("w:bookmarkEnd", id=identifier))
        return name

    def set_tab_stops(self) -> None:
        section = self._document.sections[0]
        width = section.page_width - section.left_margin - section.right_margin
        for name in ("toc 1", "toc 2", "toc 3", "table of figures"):
            layout = self._document.styles[name].paragraph_format
            layout.right_indent = None
            layout.tab_stops.add_tab_stop(width, WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS)

    # ---- measuring ---------------------------------------------------------------------------

    def mark_captions(self, on: bool) -> None:
        """Lists captions in the PDF outline while measuring, so that their pages can be read."""
        for block in self._targets:
            if block.role in CAPTIONS:
                set_outline_level(block.element, 8 if on else None)

    def locate(self, outline: list[OutlineEntry]) -> dict[int, int] | None:
        """Matches every heading and caption to its page, strictly in order; None if in doubt."""
        pages: dict[int, int] = {}
        cursor = 0
        for block in self._targets:
            wanted = _key(block.text)
            while cursor < len(outline) and _key(outline[cursor].text) != wanted:
                cursor += 1
            if cursor == len(outline):
                return None
            pages[id(block)] = outline[cursor].page
            cursor += 1
        return pages

    def fill(self, numbers: dict[int, str]) -> bool:
        """Writes page numbers; returns True if anything changed."""
        changed = False
        for entry in self._entries:
            value = numbers.get(id(entry.block), "")
            changed |= entry.number.text != value
            entry.number.text = value
        return changed


def _key(text: str) -> str:
    return re.sub(r"\W+", "", text).lower()
