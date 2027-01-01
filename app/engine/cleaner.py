"""Removes the mess: leftover Markdown, stale contents lists, empty lines, stray spaces.

Nothing here decides how the document *looks*; it only normalises the input and leaves hints for
the structure detector.
"""

from __future__ import annotations

import copy
import itertools
import re
from dataclasses import dataclass, field

from docx.document import Document as WordDocument
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from lxml.etree import _Element as Element

from .integrity import Ledger
from .ooxml import (
    BOOKMARK_PREFIX,
    PPR,
    RPR,
    SDT,
    SECT,
    TBL,
    P,
    R,
    T,
    blocks,
    has_drawing,
    has_page_break,
    is_generated,
    make,
    new_paragraph,
    new_run,
    remove,
    text_of,
)  # fmt: skip

HEADING = re.compile(r"^\s*(#{1,6})\s+(.*?)\s*#*\s*$", re.S)
RULE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,}|(?:- ){2,}-|(?:\* ){2,}\*)\s*$")
BULLET = re.compile(r"^(\s*)[-*+•●▪◦‣·–]\s+(?=\S)")
QUOTE = re.compile(r"^\s*>\s?")
TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
TABLE_RULE = re.compile(r"^\s*\|(?:\s*:?-{2,}:?\s*\|)+\s*$")
MAX_INLINE = 10_000  # no real paragraph is longer; searching one for symbols would take too long
LISTS = {
    "contents": re.compile(r"^\W*(?:table of )?contents?\W*$", re.I),
    "tables": re.compile(r"^\W*list of tables\W*$", re.I),
    "figures": re.compile(r"^\W*list of figures\W*$", re.I),
}
LEADER_ENTRY = re.compile(r"(?:\.{3,}|…|\t|\s{3,})[\s.…]*(?:\d{1,4}|[ivxlc]{1,7})\s*$", re.I)
TRAILING_PAGE = re.compile(r"\s+(?:\d{1,4}|[ivxlc]{1,7})\s*$", re.I)


@dataclass
class Hints:
    """What the clean-up learnt about each paragraph before removing the evidence."""

    heading: dict[Element, int] = field(default_factory=dict)
    bullet: dict[Element, int] = field(default_factory=dict)
    code: set[Element] = field(default_factory=set)
    quote: set[Element] = field(default_factory=set)
    old_lists: dict[str, Element | None] = field(default_factory=dict)
    fixes: dict[str, int] = field(default_factory=dict)

    def count(self, what: str, number: int = 1) -> None:
        self.fixes[what] = self.fixes.get(what, 0) + number


class Cleaner:
    def __init__(self, document: WordDocument, ledger: Ledger) -> None:
        self._body = document.element.body
        self._ledger = ledger
        self.hints = Hints()

    # Stale contents lists go first and separately: the integrity check compares word order
    # from after this step, because a contents list repeats the headings that follow it.
    def remove_old_lists(self) -> None:
        self._remove_own_lists()
        self._remove_automatic_lists()
        self._remove_typed_lists()

    def clean(self) -> Hints:
        self._split_soft_breaks()
        self._block_markup()
        inline = InlineMarkup(self._ledger)
        for paragraph in self._body.iter(P):
            if paragraph not in self.hints.code and inline.apply(paragraph):
                self.hints.count("leftover symbols removed")
        for paragraph in [b for b in blocks(self._body) if b.tag == P and b not in self.hints.code]:
            self._tidy_spaces(paragraph)
        return self.hints

    @staticmethod
    def _tidy_spaces(paragraph: Element) -> None:
        text = text_of(paragraph)
        if "__" in text or re.search(r"\S {6,}\S", text):
            return  # signature lines and text aligned by hand
        at_start = True
        for node in paragraph.iter(T):
            value = re.sub(r" {2,}", " ", node.text or "")
            node.text = value.lstrip(" \u00a0") if at_start else value
            at_start = at_start and not node.text

    # ---- old contents lists ------------------------------------------------------------------

    def _forget(self, element: Element) -> None:
        for paragraph in [element] if element.tag == P else list(element.iter(P)):
            self._ledger.record(text_of(paragraph))
        if element.tag == P and element.find(f"{PPR}/{SECT}") is not None:
            # A section boundary lives here: empty the paragraph but keep the boundary.
            for node in [c for c in element if c.tag != PPR]:
                element.remove(node)
            return
        remove(element)

    def _remove_own_lists(self) -> None:
        """A file that TidyDoc produced earlier may be uploaded again."""
        for sdt in [s for s in self._body.iter(SDT) if is_generated(s)]:
            title = text_of(next(sdt.iter(P)))
            kind = next((k for k, pattern in LISTS.items() if pattern.match(title)), "contents")
            self.hints.old_lists[kind] = None
            remove(sdt)
        for start in [b for b in self._body.iter(qn("w:bookmarkStart"))
                      if (b.get(qn("w:name")) or "").startswith(BOOKMARK_PREFIX)]:  # fmt: skip
            identifier = start.get(qn("w:id"))
            for end in [e for e in self._body.iter(qn("w:bookmarkEnd")) if e.get(qn("w:id")) == identifier]:
                remove(end)
            remove(start)

    def _remove_automatic_lists(self) -> None:
        for sdt in list(self._body.iter(SDT)):
            gallery = sdt.find(f".//{qn('w:docPartGallery')}")
            if gallery is not None and "Table of Contents" in (gallery.get(qn("w:val")) or ""):
                self.hints.old_lists["contents"] = self._next(sdt)
                self._forget(sdt)
        depth, kind, inside = 0, None, []
        for paragraph in [b for b in blocks(self._body) if b.tag == P]:
            touched = kind is not None
            for node in paragraph.iter(qn("w:fldChar"), qn("w:instrText")):
                if node.tag == qn("w:instrText"):
                    if kind is None and depth and re.match(r"\s*TOC\b", node.text or ""):
                        code = (node.text or "").lower()
                        kind = ("tables" if "table" in code else
                                "figures" if "figure" in code else "contents")  # fmt: skip
                        start, touched = depth, True
                elif node.get(qn("w:fldCharType")) == "begin":
                    depth += 1
                elif node.get(qn("w:fldCharType")) == "end":
                    depth -= 1
                    if kind and depth < start:
                        inside.append(paragraph)
                        self.hints.old_lists[kind] = self._next(paragraph)
                        for old in dict.fromkeys(inside):
                            self._forget(old)
                        kind, inside, touched = None, [], False
            if touched and kind:
                inside.append(paragraph)

    @staticmethod
    def _next(element: Element) -> Element | None:
        sibling = element.getnext()
        return sibling if sibling is not None and sibling.tag in (P, TBL) else None

    def _remove_typed_lists(self) -> None:
        items = list(blocks(self._body))
        plain = [_plain(text_of(b)) if b.tag == P else "" for b in items]
        last_seen = {text: position for position, text in enumerate(plain) if text}
        index = 0
        while index < len(items):
            kind = next((k for k, pattern in LISTS.items()
                         if items[index].tag == P and pattern.match(text_of(items[index]))), None)  # fmt: skip
            if kind is None:
                index += 1
                continue
            end = index + 1
            while end < len(items) and items[end].tag == P:
                text = text_of(items[end])
                # An entry without dot leaders only counts if the real heading comes later:
                # otherwise "CHAPTER 1" itself could be mistaken for "CHAPTER" on page 1.
                repeated = max(last_seen.get(plain[end], 0),
                               last_seen.get(TRAILING_PAGE.sub("", plain[end]), 0)) > end  # fmt: skip
                if text.strip() and not LEADER_ENTRY.search(text) and not repeated:
                    break
                if len(text) > 250 or any(p.match(text) for p in LISTS.values()):
                    break
                end += 1
            # Keep a page break or blank run that belongs to whatever follows.
            self.hints.old_lists[kind] = items[end] if end < len(items) else None
            for old in items[index:end]:
                self._forget(old)
            index = end

    # ---- block-level Markdown ----------------------------------------------------------------

    def _split_soft_breaks(self) -> None:
        """Pasted text often arrives as one paragraph full of line breaks."""
        for paragraph in [b for b in blocks(self._body) if b.tag == P]:
            text = text_of(paragraph)
            if "\n" not in text or not _is_simple(paragraph) or has_page_break(paragraph):
                continue
            lines = text.split("\n")
            if "\n\n" not in text and not any(
                HEADING.match(x) or BULLET.match(x) or TABLE_ROW.match(x) for x in lines
            ):
                continue
            characters, anchor = _characters(paragraph), paragraph
            section = paragraph.find(f"{PPR}/{SECT}")
            current: list = []
            groups = [current]
            for item in characters:
                if item[0] == "\n":
                    current = []
                    groups.append(current)
                else:
                    current.append(item)
            for group in groups:
                if not "".join(c for c, _ in group).strip():
                    continue
                clone = OxmlElement("w:p")
                if (ppr := paragraph.find(PPR)) is not None:
                    clone.append(copy.deepcopy(ppr))
                    for old in clone.iter(SECT):
                        remove(old)
                _write_characters(clone, group)
                anchor.addnext(clone)
                anchor = clone
            if section is not None:
                anchor.get_or_add_pPr().append(section)
            remove(paragraph)
            self.hints.count("pasted blocks separated into paragraphs")

    def _block_markup(self) -> None:
        items = list(blocks(self._body))
        in_code, index = False, 0
        while index < len(items):
            block = items[index]
            index += 1
            if block.tag != P:
                continue
            text = text_of(block)
            if text.lstrip().startswith("```"):
                self._forget(block)
                in_code = not in_code
                continue
            if in_code:
                self.hints.code.add(block)
                continue
            if not _is_simple(block):
                continue
            if RULE.match(text):
                self._forget(block)
                self.hints.count("leftover symbols removed")
            elif match := HEADING.match(text):
                self.hints.heading[block] = len(match.group(1))
                _cut(block, match.start(2), match.end(2))
                self.hints.count("leftover symbols removed")
            elif TABLE_ROW.match(text):
                end = index
                while end < len(items) and items[end].tag == P and TABLE_ROW.match(text_of(items[end])):
                    end += 1
                if end < len(items) + 1 and end - index >= 1 and TABLE_RULE.match(text_of(items[index])):
                    self._build_table(items[index - 1 : end])
                    index = end
            elif match := BULLET.match(text):
                self.hints.bullet[block] = min(len(match.group(1).expandtabs(4)) // 2, 2)
                _cut(block, match.end(), len(text))
            elif match := QUOTE.match(text):
                self.hints.quote.add(block)
                _cut(block, match.end(), len(text))

    def _build_table(self, lines: list[Element]) -> None:
        rows = [[c.replace("\\|", "|").strip() for c in re.split(r"(?<!\\)\|", text_of(x).strip()[1:-1])]
                for x in lines if not TABLE_RULE.match(text_of(x))]  # fmt: skip
        width = max(len(r) for r in rows)
        table = OxmlElement("w:tbl")
        properties = OxmlElement("w:tblPr")
        properties.append(make("w:tblW", w="5000", type="pct"))
        borders = OxmlElement("w:tblBorders")
        for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
            borders.append(make(f"w:{side}", val="single", sz="4", space="0", color="auto"))
        properties.append(borders)
        table.append(properties)
        grid = OxmlElement("w:tblGrid")
        for _ in range(width):
            grid.append(make("w:gridCol", w=str(9000 // width)))
        table.append(grid)
        for number, row in enumerate(rows):
            tr = OxmlElement("w:tr")
            for cell in row + [""] * (width - len(row)):
                tc = OxmlElement("w:tc")
                text = re.sub(r"<br\s*/?>", " ", cell)
                if text != cell:
                    self._ledger.record("br " * len(re.findall(r"<br", cell)))
                paragraph = new_paragraph(text)
                if number == 0:
                    for run in paragraph.iter(R):
                        run.get_or_add_rPr().append(OxmlElement("w:b"))
                tc.append(paragraph)
                tr.append(tc)
            table.append(tr)
        lines[0].addprevious(table)
        for line in lines:
            remove(line)
        self.hints.count("tables rebuilt from text")


class InlineMarkup:
    """``**bold**``, ``*italic*``, `` `code` `` and ``[links](…)`` inside one paragraph."""

    _BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*|(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)")
    _ITALIC = re.compile(r"(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![\w*])")
    _CODE = re.compile(r"`([^`\n]+)`")
    _LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)")

    def __init__(self, ledger: Ledger) -> None:
        self._ledger = ledger

    def apply(self, paragraph: Element) -> bool:
        text = text_of(paragraph)
        if (
            len(text) > MAX_INLINE
            or not any(mark in text for mark in ("*", "__", "`", "]("))
            or not _is_simple(paragraph)
        ):
            return False
        characters = _characters(paragraph)
        code = [m.span(1) for m in self._CODE.finditer(text)]

        def in_code(position: int) -> bool:
            return any(a <= position < b for a, b in code)

        bold, italic, dead = set(), set(), set()
        for a, b in code:
            dead |= {a - 1, b}
        for pattern, target in ((self._BOLD, bold), (self._ITALIC, italic)):
            # Blank out markers already used so that *** is read as bold plus italic.
            visible = "".join("\x00" if i in dead else c for i, c in enumerate(text))
            search = re.sub("\x00", " " if target is bold else "\u2060", visible)
            for match in pattern.finditer(search):
                if in_code(match.start()):
                    continue
                group = match.lastindex or 1
                start, end = match.span(group)
                dead |= set(range(match.start(), start)) | set(range(end, match.end()))
                target |= set(range(start, end))
        for match in self._LINK.finditer(text):
            if in_code(match.start()):
                continue
            dead.add(match.start())
            dead.add(match.end(1))  # "]" goes, "(address)" stays readable
            if match.group(1).strip() == match.group(2):
                dead |= set(range(match.end(1), match.end()))
                self._ledger.record(match.group(2))
        if not dead:
            return False
        link_gaps = {m.end(1) for m in self._LINK.finditer(text) if m.group(1).strip() != m.group(2)}
        kept = [i for i in range(len(text)) if i not in dead]
        self._ledger.joins += sum(
            b - a > 1 and a + 1 not in link_gaps and text[a].isalnum() and text[b].isalnum()
            for a, b in itertools.pairwise(kept)
        )
        output = []
        for index, (character, rpr) in enumerate(characters):
            if index in link_gaps:
                output.append((" ", rpr))
            if index in dead:
                continue
            output.append((character, _emphasise(rpr, index in bold, index in italic)))
        _replace_characters(paragraph, output)
        return True


# ---- character-level view of a paragraph ------------------------------------------------------


def _plain(text: str) -> str:
    text = re.sub(r"^[\s#>*•●▪◦‣·–-]+|[*_`]", "", text)
    return re.sub(r"\W+", " ", re.sub(r"^\d+[.)]\s+", "", text)).strip().lower()


def _is_simple(paragraph: Element) -> bool:
    """Only text runs: safe to rebuild character by character."""
    allowed = {PPR, R, qn("w:bookmarkStart"), qn("w:bookmarkEnd"), qn("w:proofErr")}
    in_run = {RPR, T, qn("w:tab"), qn("w:br"), qn("w:cr"), qn("w:lastRenderedPageBreak")}
    return all(c.tag in allowed for c in paragraph) and not has_drawing(paragraph) and all(
        g.tag in in_run for c in paragraph if c.tag == R for g in c
    )  # fmt: skip


def _characters(paragraph: Element) -> list[tuple[str, Element | None]]:
    result = []
    for run in paragraph.iterchildren(R):
        rpr = run.find(RPR)
        for node in run:
            if node.tag == T:
                result += [(c, rpr) for c in node.text or ""]
            elif node.tag == qn("w:tab"):
                result.append(("\t", rpr))
            elif node.tag in (qn("w:br"), qn("w:cr")):
                result.append(("\n", rpr))
    return result


def _emphasise(rpr: Element | None, bold: bool, italic: bool) -> Element | None:
    if not bold and not italic:
        return rpr
    result = copy.deepcopy(rpr) if rpr is not None else OxmlElement("w:rPr")
    if bold:
        result.get_or_add_b().val = True
    if italic:
        result.get_or_add_i().val = True
    return result


def _write_characters(paragraph: Element, characters: list[tuple[str, Element | None]]) -> None:
    index = 0
    while index < len(characters):
        character, rpr = characters[index]
        if character in "\t\n":
            run = OxmlElement("w:r")
            run.append(OxmlElement("w:tab" if character == "\t" else "w:br"))
            index += 1
        else:
            end = index
            while end < len(characters) and characters[end][0] not in "\t\n" and (
                characters[end][1] is rpr or _same(characters[end][1], rpr)
            ):  # fmt: skip
                end += 1
            run = new_run("".join(c for c, _ in characters[index:end]))
            index = end
        if rpr is not None:
            run.insert(0, copy.deepcopy(rpr))
        paragraph.append(run)


def _same(a: Element | None, b: Element | None) -> bool:
    if a is None or b is None:
        return a is b
    return [(c.tag, dict(c.attrib)) for c in a] == [(c.tag, dict(c.attrib)) for c in b]


def _replace_characters(paragraph: Element, characters: list[tuple[str, Element | None]]) -> None:
    for run in list(paragraph.iterchildren(R)):
        paragraph.remove(run)
    _write_characters(paragraph, characters)


def _cut(paragraph: Element, start: int, end: int) -> None:
    _replace_characters(paragraph, _characters(paragraph)[start:end])


def is_blank(paragraph: Element) -> bool:
    """Empty and carrying nothing that matters (image, field, section or page break)."""
    return (
        not text_of(paragraph).strip()
        and not has_drawing(paragraph)
        and not has_page_break(paragraph)
        and paragraph.find(f"{PPR}/{SECT}") is None
        and not any(True for _ in paragraph.iter(qn("w:fldChar"), qn("w:commentReference")))
        and not any(c.tag.endswith("}oMathPara") or c.tag.endswith("}oMath") for c in paragraph.iter())
    )
