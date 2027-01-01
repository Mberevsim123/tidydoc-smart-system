"""Lays a letter out. It follows the template and uses the user's words, and nothing else."""

from __future__ import annotations

import io
import re
from collections import Counter
from dataclasses import dataclass, field

from docx import Document
from docx.document import Document as WordDocument
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_COLOR_INDEX
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from docx.table import Table
from docx.text.paragraph import Paragraph

from .letterhead import Letterhead, draw_letterhead, open_letterhead, set_font
from .template import (
    BodyBlock,
    HeadingBlock,
    LetterTemplate,
    Look,
    SignatureBlock,
    TableBlock,
    TextBlock,
)

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffe\uffff]|[\ud800-\udfff]")
_TITLE_ONLY = re.compile(
    r"dear (?:sirs?|madams?|ma|ma'?am|all|editor|team|colleagues?|members|students|parents|customers?)"
    r"(?: ?(?:/|or|and) ?(?:sirs?|madams?|ma|ma'?am))?", re.I)  # fmt: skip
_BOLD = re.compile(r"\*\*([^*\n]{1,500})\*\*")
_LISTED = re.compile(r"(?:[-*•–]|\(?(?:\d{1,2}|[a-z]|[ivx]{1,4})[.)])[ \t]+(?=\S)", re.I)


class WordsChanged(Exception):
    """A word of the user is missing in the result. It must not be delivered."""


@dataclass
class Letter:
    docx: bytes
    blanks: list[str] = field(default_factory=list)  # labels of what is still missing
    close: str = ""


def matching_close(salutation: str) -> str:
    """ "Dear Sir" goes with "Yours faithfully", "Dear Mr Okafor" with "Yours sincerely"."""
    plain = salutation.strip().rstrip(",.:;! ")
    if not plain:
        return ""
    return "Yours faithfully," if _TITLE_ONLY.fullmatch(plain) else "Yours sincerely,"


def tidy(text: str) -> str:
    lines = (
        re.sub(r"[ \t\u00a0]+", " ", line).strip() for line in re.split(r"\r\n|\r|\n", _CONTROL.sub("", text))
    )
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n")


class LetterComposer:
    def compose(
        self, template: LetterTemplate, fields: dict[str, str], look: Look, head: Letterhead | None = None
    ) -> Letter:
        values = {f.key: tidy(fields.get(f.key, "")) for f in template.fields}
        document = self._paper(head, look)
        letter = Letter(b"")
        if "close" in values and not values["close"]:
            letter.close = values["close"] = matching_close(values.get("salutation", ""))
        _Writer(document, template, values, look, head is not None, letter).write()
        _check_words(
            document, template, {k: v for k, v in values.items() if not _is_left_out(template, k, head)}
        )
        about = document.core_properties
        about.title, about.author, about.comments = values.get("subject", "")[:200] or template.title, "", ""
        target = io.BytesIO()
        document.save(target)
        letter.docx = target.getvalue()
        return letter

    @staticmethod
    def _paper(head: Letterhead | None, look: Look) -> WordDocument:
        if head and head.word_file:
            return open_letterhead(head.word_file)
        document = Document()
        section = document.sections[0]
        section.page_width, section.page_height = Cm(21), Cm(29.7)
        section.left_margin = section.right_margin = section.top_margin = section.bottom_margin = Cm(2.54)
        if head:
            draw_letterhead(document, head, look.font)
        return document


def _is_left_out(template: LetterTemplate, key: str, head: Letterhead | None) -> bool:
    return head is not None and any(
        isinstance(b, TextBlock) and b.field == key and b.unless_letterhead for b in template.layout
    )


class _Writer:
    def __init__(self, document: WordDocument, template: LetterTemplate, values: dict[str, str], look: Look,
                 has_head: bool, letter: Letter) -> None:  # fmt: skip
        self._document, self._template, self._values = document, template, values
        self._look, self._has_head, self._letter = look, has_head, letter
        self._fields = {f.key: f for f in template.fields}
        section = document.sections[0]
        self._width = section.page_width - section.left_margin - section.right_margin

    def write(self) -> None:
        ending = False
        for block in self._template.layout:
            before = len(self._document.paragraphs)
            match block:
                case TextBlock():
                    self._text(block)
                case BodyBlock():
                    self._body()
                    ending = True
                case SignatureBlock():
                    self._signature(block)
                case HeadingBlock():
                    self._heading(block)
                case TableBlock():
                    self._table(block)
            if ending and isinstance(block, TextBlock | SignatureBlock):
                for paragraph in self._document.paragraphs[before - 1 :]:
                    paragraph.paragraph_format.keep_with_next = (
                        True  # the ending never stands alone on a page
                    )
        last = self._document.paragraphs[-1]
        last.paragraph_format.keep_with_next = False

    # ---- blocks --------------------------------------------------------------------------------

    def _text(self, block: TextBlock) -> None:
        if block.unless_letterhead and self._has_head:
            return
        text = self._values[block.field]
        if not text and not self._is_missing(block.field):
            return
        lines = text.split("\n") if text else [""]
        lines = [line for line in lines if line] or [""]
        for position, line in enumerate(lines):
            paragraph = self._paragraph(
                block.gap if position == len(lines) - 1 else 0, self._side(block.side)
            )
            if block.label and position == 0:
                self._run(paragraph, f"{block.label} ", bold=True)
            if not text:
                self._blank(paragraph, block.field)
            elif block.look == "subject":
                paragraph.alignment = (
                    WD_ALIGN_PARAGRAPH.CENTER if self._look.subject_align == "center" else None
                )
                run = self._run(paragraph, line, bold=True)
                run.font.all_caps = self._look.subject_capitals
            else:
                self._run(paragraph, line, bold=block.bold)

    def _body(self) -> None:
        text = self._values["body"]
        if not text:
            self._blank(self._paragraph(12), "body")
            return
        # Text with empty lines: those part the paragraphs. Text without: each line is a paragraph.
        blocks = text.split("\n\n") if "\n\n" in text else text.split("\n")
        for block in blocks:
            lines = [line for line in block.split("\n") if line]
            for position, line in enumerate(lines):
                last = position == len(lines) - 1
                listed = _LISTED.match(line)
                paragraph = self._paragraph(8 if last or listed else 0)
                form = paragraph.paragraph_format
                if listed:
                    mark = listed[0].strip()
                    form.left_indent, form.first_line_indent = Cm(1.2), Cm(-0.7)
                    form.tab_stops.add_tab_stop(Cm(1.2))
                    form.space_after = Pt(8 if last else 3)
                    self._run(paragraph, ("•" if mark in "-*•–" else mark) + "\t")
                    line = line[listed.end() :]
                elif self._look.paragraphs == "indented" and position == 0:
                    form.first_line_indent = Cm(1.27)
                self._rich(paragraph, line)

    def _signature(self, block: SignatureBlock) -> None:
        if not block.only_with or self._values.get(block.only_with):
            self._paragraph(36, self._side(block.side))

    def _heading(self, block: HeadingBlock) -> None:
        paragraph = self._paragraph(14)
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        self._run(paragraph, block.words, bold=True, size=self._look.size + 3)

    def _table(self, block: TableBlock) -> None:
        rows = [(label, key) for label, key in block.rows if self._values[key] or self._is_missing(key)]
        table = self._document.add_table(len(rows), 2)
        table.autofit = False
        table.columns[0].width, table.columns[1].width = Cm(3), self._width - Cm(3)
        for row, (label, key) in zip(table.rows, rows, strict=True):
            row.cells[0].width, row.cells[1].width = Cm(3), self._width - Cm(3)
            self._run(self._dress(row.cells[0].paragraphs[0], 4), label, bold=True)
            lines = self._values[key].split("\n") if self._values[key] else [""]
            for position, line in enumerate(lines):
                cell = row.cells[1]
                paragraph = self._dress(cell.paragraphs[0] if position == 0 else cell.add_paragraph(), 4)
                if line:
                    self._run(paragraph, line, bold=key == "subject")
                else:
                    self._blank(paragraph, key)
        self._line_below(table)
        self._paragraph(4)

    # ---- small parts ---------------------------------------------------------------------------

    def _side(self, side: str) -> bool:
        """True: in the right half of the page, with all lines starting at the same place."""
        return {"sender": self._look.sender_side, "close": self._look.close_side}.get(side, "left") == "right"

    def _paragraph(self, gap: float, right: bool = False) -> Paragraph:
        paragraph = self._dress(self._document.add_paragraph(), gap)
        if right:
            paragraph.paragraph_format.left_indent = int(self._width * 0.56)
        return paragraph

    def _dress(self, paragraph: Paragraph, gap: float) -> Paragraph:
        """Set directly and not through styles: those belong to the user's letterhead."""
        form = paragraph.paragraph_format
        form.space_before, form.space_after, form.line_spacing = Pt(0), Pt(gap), self._look.spacing
        form.left_indent = form.right_indent = form.first_line_indent = 0
        form.widow_control = True
        paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
        return paragraph

    def _run(self, paragraph: Paragraph, text: str, bold: bool = False, size: float | None = None):  # noqa: ANN202
        run = paragraph.add_run(text)
        set_font(run, self._look.font, size or self._look.size)
        run.bold, run.italic, run.underline = bold, False, False
        return run

    def _rich(self, paragraph: Paragraph, line: str) -> None:
        """**bold** as chatbots write it becomes bold."""
        for position, part in enumerate(_BOLD.split(line)):
            if part:
                self._run(paragraph, part, bold=position % 2 == 1)

    def _is_missing(self, key: str) -> bool:
        return self._fields[key].required or key == "close"

    def _blank(self, paragraph: Paragraph, key: str) -> None:
        label = self._fields[key].label
        self._run(paragraph, f"[{label}]").font.highlight_color = WD_COLOR_INDEX.YELLOW
        self._letter.blanks.append(label)

    @staticmethod
    def _line_below(table: Table) -> None:
        from docx.oxml import OxmlElement

        borders, line = OxmlElement("w:tblBorders"), OxmlElement("w:bottom")
        for name, value in (("val", "single"), ("sz", "8"), ("space", "0"), ("color", "auto")):
            line.set(qn(f"w:{name}"), value)
        borders.append(line)
        table._tbl.tblPr.append(borders)


def words(text: str) -> Counter[str]:
    return Counter(re.findall(r"\w+", text))


def _check_words(document: WordDocument, template: LetterTemplate, values: dict[str, str]) -> None:
    written = words(" ".join("".join(t.text or "" if t.tag == qn("w:t") else " " for t in p.iter(qn("w:t"), qn("w:tab")))
                             for p in document.element.body.iter(qn("w:p"))))  # fmt: skip
    if words(" ".join(values.values())) - written:
        raise WordsChanged
