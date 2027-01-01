"""The formatting pipeline: read, clean, understand, style, lay out, verify."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field

from docx.document import Document as WordDocument
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from lxml.etree import _Element as Element

from ..spec.models import FormatSpec
from .cleaner import Cleaner, Hints, is_blank
from .contents import ContentsBuilder
from .integrity import Ledger, snapshot, verify
from .layout import PageLayout, PageNumbers
from .ooxml import PPR, SECT, P, has_page_break, remove, text_of
from .readers import reader_for
from .renderer import Renderer
from .structure import FRONT, Block, Role, StructureDetector, main_matter_start
from .styler import StyleBook, Styler

MAX_LAYOUT_PASSES = 4
# Fonts whose letter widths the server can reproduce exactly, so its page breaks match Word's.
MEASURABLE_FONTS = {"Times New Roman", "Arial", "Courier New", "Calibri", "Cambria", "Helvetica"}

CHATBOT_TALK = re.compile(
    r"^(?:certainly|sure[,!.]|of course|absolutely|great question|here(?:'s|’s| is| are) (?:your|the|a|an)\b|i hope this"
    r"|let me know|would you like me|feel free to|if you(?:'d|’d| would) like,? i)", re.I)  # fmt: skip
MAX_BLOCKS = 30_000  # about 1,000 pages; protects the server from endless documents
RAW_FORMULA = re.compile(r"\$[^$\n]*[\\^_=][^$\n]*\$|\\[(\[]|\\(?:frac|sqrt|sum|times)\b")


class DocumentTooLong(Exception):
    """More paragraphs than one job may take up."""


@dataclass
class Report:
    pages: int = 0
    words: int = 0
    headings: int = 0
    tables: int = 0
    figures: int = 0
    fixes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class FormatResult:
    docx: bytes
    pdf: bytes
    report: Report


class DocumentFormatter:
    """Stateless and safe to share between threads; each call works on its own copy."""

    def __init__(self, renderer: Renderer) -> None:
        self._renderer = renderer

    def format(self, content: bytes, extension: str, spec: FormatSpec) -> FormatResult:
        reader = reader_for(extension)
        document = reader.read(content)
        body = document.element.body
        if sum(1 for _ in body.iter(P)) > MAX_BLOCKS:
            raise DocumentTooLong
        ledger = Ledger()

        cleaner = Cleaner(document, ledger)
        cleaner.remove_old_lists()
        before = snapshot(body)
        ledger.removed.clear()  # from here on only markup may disappear
        hints = cleaner.clean()

        detector = StructureDetector(document, hints, reader.plain_text)
        structure = detector.detect()
        structure = self._remove_blank_lines(structure, hints)
        self._style(document, spec, structure, hints)

        main = main_matter_start(structure, detector._is_chapter)
        contents = self._contents(document, spec, structure, hints, main)
        main_element = structure[main].element if main is not None else None
        self._lay_out(document, spec, structure, main_element)
        contents.set_tab_stops()

        verify(before, snapshot(body), ledger)
        docx, pdf, settled = self._settle(document, spec, contents, structure, main)
        return FormatResult(docx, pdf, self._report(pdf, before, structure, hints, spec, settled, body))

    # ---- steps ---------------------------------------------------------------------------------

    @staticmethod
    def _remove_blank_lines(structure: list[Block], hints: Hints) -> list[Block]:
        kept: list[Block] = []
        for index, block in enumerate(structure):
            element = block.element
            if element.tag != P or block.role in (Role.COVER, Role.CODE):
                kept.append(block)
                continue
            following = next((b for b in structure[index + 1 :] if b.text or b.element.tag != P), None)
            only_break = has_page_break(element) and not text_of(element).strip()
            before_heading = following is not None and following.role is Role.HEADING and following.level == 1
            section = element.find(f"{PPR}/{SECT}") is not None
            if (is_blank(element) or (only_break and before_heading and not section)) and (
                element.getparent().tag != qn("w:tc")
            ):
                remove(element)
                hints.count("empty lines removed")
                continue
            kept.append(block)
        return kept

    @staticmethod
    def _style(document: WordDocument, spec: FormatSpec, structure: list[Block], hints: Hints) -> None:
        PageLayout(document, spec).apply_page_size()
        # Read list numbering out of the old styles before they are redefined.
        book = StyleBook(document, spec)
        book.build()
        styler = Styler(document, spec, book)
        for block in structure:
            styler.apply(block, bullet=block.element in hints.bullet)

    def _contents(self, document: WordDocument, spec: FormatSpec, structure: list[Block], hints: Hints,
                  main: int | None) -> ContentsBuilder:  # fmt: skip
        builder = ContentsBuilder(document, spec, structure)
        wanted = {"contents": spec.contents, "tables": spec.list_of_tables, "figures": spec.list_of_figures}
        headings = [b for b in structure if b.role is Role.HEADING]
        default = structure[main].element if main is not None else headings[0].element if headings else None
        if default is None:
            return builder
        alive = {b.element for b in structure}
        for kind, choice in wanted.items():
            if choice is False or (choice is None and kind not in hints.old_lists):
                continue
            place = hints.old_lists.get(kind)
            usable = place is not None and place in alive and kind == "contents" and place is not default
            first_thing = default.getprevious() is None
            builder.insert(kind, place if usable else default, new_page=not first_thing)
        if not builder.is_empty and not self._chapters_on_new_page(spec, structure):
            _page_break_before(default)
        return builder

    @staticmethod
    def _chapters_on_new_page(spec: FormatSpec, structure: list[Block]) -> bool:
        if spec.chapter_new_page is not None:
            return spec.chapter_new_page
        return any(b.role is Role.COVER for b in structure) or any(
            b.role is Role.HEADING and (FRONT.match(b.text) or StructureDetector._is_chapter(b.text))
            for b in structure
        )

    def _lay_out(self, document: WordDocument, spec: FormatSpec, structure: list[Block],
                 main: Element | None) -> None:  # fmt: skip
        layout = PageLayout(document, spec)
        has_cover = any(b.role is Role.COVER for b in structure)
        if self._chapters_on_new_page(spec, structure):
            for index, block in enumerate(structure):
                if block.role is Role.HEADING and block.level == 1 and not block.continues_chapter and index:
                    _page_break_before(block.element)
        elif has_cover:
            _page_break_before(next(b.element for b in structure if b.role is not Role.COVER))
        if main is not None and spec.numbering.enabled and spec.numbering.roman_prelims:
            layout.split_before(main)
        hide = spec.numbering.hide_on_first
        layout.number_pages(main, has_cover if hide is None else hide)

    def _settle(self, document: WordDocument, spec: FormatSpec, contents: ContentsBuilder,
                structure: list[Block], main: int | None) -> tuple[bytes, bytes, bool]:  # fmt: skip
        """Measures the layout and fills in page numbers until a pass changes nothing."""
        if contents.is_empty:
            docx = _save(document)
            return docx, self._renderer.to_pdf(docx), True
        for _ in range(MAX_LAYOUT_PASSES):
            contents.mark_captions(True)
            pdf = self._renderer.to_pdf(_save(document))
            contents.mark_captions(False)
            pages = contents.locate(self._renderer.outline(pdf))
            if pages is None:
                break
            numbers = PageNumbers(spec.numbering.enabled and spec.numbering.roman_prelims,
                                  pages[id(structure[main])] if main is not None else None)  # fmt: skip
            if not contents.fill({key: numbers.printed(page) for key, page in pages.items()}):
                return _save(document), pdf, True
        docx = _save(document)
        return docx, self._renderer.to_pdf(docx), False

    def _report(self, pdf: bytes, before: list[str], structure: list[Block], hints: Hints, spec: FormatSpec,
                settled: bool, body: Element) -> Report:  # fmt: skip
        roles = [b.role for b in structure]
        report = Report(
            pages=self._renderer.page_count(pdf), words=len(before), headings=roles.count(Role.HEADING),
            tables=roles.count(Role.TABLE),
            figures=max(roles.count(Role.FIGURE), roles.count(Role.FIGURE_CAPTION)),
            fixes=[f"{number} {what if number > 1 else what.replace('s ', ' ', 1)}" for what, number in hints.fixes.items()],
        )  # fmt: skip
        say = report.warnings.append
        if not settled:
            say(
                "Page numbers in the contents list need a refresh: in Word, right-click the list and choose Update Field."
            )
        if spec.contents and spec.body.font not in MEASURABLE_FONTS:
            say(
                f"{spec.body.font} can break pages slightly differently in Word. Before submitting, right-click the "
                "contents list in Word and choose Update Field."
            )
        if not report.headings:
            say("No headings were found, so heading settings and the contents list had nothing to work on.")
        elif spec.contents and not spec.numbering.enabled:
            say(
                "You asked for a table of contents but no page numbers. Add “number the pages” so it is useful."
            )
        if spec.list_of_tables and Role.TABLE_CAPTION not in roles:
            say("No table captions were found (such as “Table 1: Results”), so there is no list of tables.")
        if spec.list_of_figures and Role.FIGURE_CAPTION not in roles:
            say("No figure captions were found (such as “Figure 1: Design”), so there is no list of figures.")
        if (
            spec.numbering.roman_prelims
            and main_matter_start(structure, StructureDetector._is_chapter) is None
        ):
            say("No preliminary pages were found before a first chapter, so Roman numerals were not used.")
        if any(True for _ in body.iter(qn("w:ins"), qn("w:del"))):
            say("This document has tracked changes. Accept or reject them in Word for a clean copy.")
        prose = [b.text for b in structure if b.text and b.role is not Role.CODE]
        for line in dict.fromkeys(prose[:3] + prose[-3:]):
            if CHATBOT_TALK.match(line) and len(line) < 400:
                say(f"This line looks like the chatbot talking to you, not part of your work: “{line[:90]}”. "
                    "Delete it before you submit.")  # fmt: skip
        if any(RAW_FORMULA.search(text) for text in prose):
            say(
                "Some formulas are written as code (such as $x^2$). Type them again with Word's Equation tool."
            )
        if any("**" in b.text for b in structure if b.role is not Role.CODE):
            say("Some ** symbols could not be removed safely. Please search for them in the document.")
        return report


def _page_break_before(paragraph: Element) -> None:
    if paragraph.tag != P:
        return
    ppr = paragraph.get_or_add_pPr()
    if ppr.find(qn("w:pageBreakBefore")) is None:
        ppr._insert_pageBreakBefore(OxmlElement("w:pageBreakBefore"))


def _save(document: WordDocument) -> bytes:
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()
