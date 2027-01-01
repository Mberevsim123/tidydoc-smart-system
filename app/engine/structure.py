"""Works out what each paragraph *is* (chapter title, caption, list item...), not how it looks."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum, auto

from docx.document import Document as WordDocument
from docx.oxml.ns import qn
from lxml.etree import _Element as Element

from .cleaner import Hints
from .ooxml import PPR, RPR, P, T, blocks, has_drawing, runs, text_of


class Role(Enum):
    COVER = auto()
    TITLE = auto()
    HEADING = auto()
    BODY = auto()
    LIST = auto()
    TABLE = auto()
    TABLE_CAPTION = auto()
    FIGURE_CAPTION = auto()
    FIGURE = auto()
    REFERENCE = auto()
    QUOTE = auto()
    CODE = auto()


@dataclass
class Block:
    element: Element
    role: Role
    text: str = ""
    level: int = 0  # heading level, or list depth
    continues_chapter: bool = False  # the title line directly under "CHAPTER ONE"


NUMBER_WORDS = (
    "one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|"
    "sixteen|seventeen|eighteen|nineteen|twenty"
)
CHAPTER = re.compile(rf"^chapter\s+(?:{NUMBER_WORDS}|\d{{1,2}}|[ivxlc]{{1,6}})\b\s*(?P<sep>[:.\-–—]*)\s*(?P<rest>.*)$", re.I | re.S)  # fmt: skip
FRONT = re.compile(
    r"^(?:title page|dedications?|declarations?|certifications?|approval(?: page)?|acknowledge?ments?|"
    r"abstract|preface|foreword|executive summary|abbreviations|list of (?:abbreviations|symbols|acronyms|"
    r"appendices|plates)(?: and \w+)?|definition of terms)$", re.I)  # fmt: skip
BACK = re.compile(r"^(?:references?|bibliography|works cited|reference list|(?:appendix|appendices)(?:\s+[a-z0-9]{1,3})?(?:\s*[:.\-–].{0,100})?)$", re.I)  # fmt: skip
REFERENCES = re.compile(r"^(?:references?|bibliography|works cited|reference list)$", re.I)
SECTION = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){1,4})\.?\s+(?=[\"“'(]?[A-Z])")
SINGLE = re.compile(r"^(\d{1,2})[.)]?\s+(?=[A-Z])")
CAPTION = re.compile(r"^(table|figure|fig\.?|plate|chart|diagram)\s*\d+(?:[.\-]\d+)*(?P<sep>\s*[:.\-–—])?\s*(?P<rest>.*)$", re.I | re.S)  # fmt: skip
TYPED_MARKER = re.compile(r"^\s*(?:\(?(?:\d{1,3}|[a-z]|[ivx]{1,5})[.)])\s+(?=\S)", re.I)
MAX_HEADING_WORDS = 18


class StructureDetector:
    """Evidence is weighed from strongest to weakest: the wording itself ("CHAPTER ONE", "2.1 ..."),
    then existing heading styles or Markdown marks, then visual cues such as a short bold line."""

    def __init__(self, document: WordDocument, hints: Hints, plain_text: bool) -> None:
        self._hints = hints
        self._plain_text = plain_text
        self._items = list(blocks(document.element.body))
        self._texts = [" ".join(text_of(b).split()) if b.tag == P else "" for b in self._items]
        self._style_levels = self._read_style_levels(document)
        self._list_styles = {
            s.style_id for s in document.styles if (s.name or "").lower().startswith("list")
            or s.element.find(f"{PPR}/{qn('w:numPr')}") is not None
        }  # fmt: skip
        self.has_chapters = any(self._is_chapter(t) for t in self._texts)

    # ---- public ------------------------------------------------------------------------------

    def detect(self) -> list[Block]:
        result = [self._classify(i) for i in range(len(self._items))]
        self._normalise_levels(result)
        self._mark_references(result)
        self._mark_opening(result)
        return result

    # ---- one paragraph -----------------------------------------------------------------------

    def _classify(self, index: int) -> Block:
        element, text = self._items[index], self._texts[index]
        if element.tag != P:
            return Block(element, Role.TABLE)
        if element in self._hints.code:
            return Block(element, Role.CODE, text)
        if not text:
            return Block(element, Role.FIGURE if has_drawing(element) else Role.BODY)
        if caption := self._caption(text):
            return Block(element, caption, text)
        if level := self._heading_level(index):
            under_chapter = self._under_bare_chapter(index)
            return Block(element, Role.HEADING, text, 1 if under_chapter else level, under_chapter)
        if element in self._hints.quote:
            return Block(element, Role.QUOTE, text)
        if element in self._hints.bullet:
            return Block(element, Role.LIST, text, self._hints.bullet[element])
        if self._is_list(element, text):
            return Block(element, Role.LIST, text)
        return Block(element, Role.BODY, text)

    def _heading_level(self, index: int) -> int:
        element, text = self._items[index], self._texts[index]
        if self._is_chapter(text) or FRONT.match(text) or BACK.match(text):
            return 1
        word_count = len(text.split())
        if word_count > MAX_HEADING_WORDS or len(text) > 200:
            return 0
        if self._under_bare_chapter(index):
            return 1
        styled = self._hints.heading.get(element) or self._style_level(element)
        if (match := SECTION.match(text)) and (styled or not text.endswith((".", ";", ","))):
            parts = match.group(1).split(".")
            if len(parts) == 2 and parts[1] == "0" and not self.has_chapters:
                return 1  # "1.0 Introduction"
            return min(len(parts), 3)
        if styled:
            return min(styled, 3)
        if text.endswith((".", ",", ";", ":", "?", "!")) or self._is_list(element, ""):
            return 0
        if self._is_lone_number_heading(index):
            return 2 if self.has_chapters else 1
        return self._visual_level(index, word_count)

    def _visual_level(self, index: int, word_count: int) -> int:
        element, text = self._items[index], self._texts[index]
        following = self._neighbour(index, 1)
        if word_count > 12 or following is None or not re.match(r"[\"“(]?[A-Z]", text):
            return 0
        next_is_prose = len(self._texts[following]) > 60 or self._items[following].tag != P
        letters = [c for c in text if c.isalpha()]
        if len(letters) < 3 or not next_is_prose:
            return 0
        if _all_bold(element) and not _all_bold(self._items[following]):
            return 2
        if text.isupper():
            return 2
        if self._plain_text and word_count <= 9 and len(self._texts[following]) > 100:
            return 2
        return 0

    def _is_lone_number_heading(self, index: int) -> bool:
        """ "3. Results" followed by prose is a heading; "3. Salt" between "2." and "4." is a list."""
        text = self._texts[index]
        if not SINGLE.match(text) or len(text.split()) > 12:
            return False
        for step in (-1, 1):
            other = self._neighbour(index, step)
            if other is not None and TYPED_MARKER.match(self._texts[other]):
                return False
        following = self._neighbour(index, 1)
        return following is not None and len(self._texts[following]) > 60

    def _under_bare_chapter(self, index: int) -> bool:
        previous, text = self._neighbour(index, -1), self._texts[index]
        if previous is None or self._is_chapter(text) or SECTION.match(text):
            return False
        match = CHAPTER.match(self._texts[previous])
        return bool(
            match and not match["rest"] and self._is_chapter(self._texts[previous])
            and len(text.split()) <= 15 and not text.endswith((".", ":", ";"))
            and not self._is_list(self._items[index], text)
        )  # fmt: skip

    @staticmethod
    def _is_chapter(text: str) -> bool:
        match = CHAPTER.match(text)
        if not match or len(text) > 160 or len(text.split()) > MAX_HEADING_WORDS:
            return False
        rest = match["rest"]
        if not rest:
            return True
        # "Chapter two reviews the literature" is a sentence, not a title.
        return not rest.endswith(".") and (bool(match["sep"]) or rest[0].isupper())

    @staticmethod
    def _caption(text: str) -> Role | None:
        match = CAPTION.match(text)
        if not match or len(text) > 220:
            return None
        rest = match["rest"]
        # "Table 4.1 shows that ..." talks about a table; it does not name one.
        if rest and not match["sep"] and (rest[0].islower() or len(rest.split()) > 20):
            return None
        return Role.TABLE_CAPTION if match.group(1).lower() == "table" else Role.FIGURE_CAPTION

    def _is_list(self, element: Element, text: str) -> bool:
        if element.find(f"{PPR}/{qn('w:numPr')}") is not None:
            return True
        style = element.find(f"{PPR}/{qn('w:pStyle')}")
        if style is not None and style.get(qn("w:val")) in self._list_styles:
            return True
        return bool(TYPED_MARKER.match(text))

    def _neighbour(self, index: int, step: int) -> int | None:
        index += step
        while 0 <= index < len(self._items):
            if self._texts[index] or self._items[index].tag != P:
                return index
            index += step
        return None

    # ---- existing heading styles ---------------------------------------------------------------

    @staticmethod
    def _read_style_levels(document: WordDocument) -> dict[str, int]:
        levels: dict[str, int] = {}
        for style in document.styles:
            current, seen = style, 0
            while current is not None and seen < 10:
                name = (current.name or "").lower()
                if match := re.match(r"heading (\d)", name):
                    levels[style.style_id] = int(match.group(1))
                    break
                if name == "title":
                    levels[style.style_id] = 1
                    break
                current, seen = getattr(current, "base_style", None), seen + 1
        return levels

    def _style_level(self, element: Element) -> int:
        style = element.find(f"{PPR}/{qn('w:pStyle')}")
        if style is not None and (level := self._style_levels.get(style.get(qn("w:val")), 0)):
            return level
        outline = element.find(f"{PPR}/{qn('w:outlineLvl')}")
        value = int(outline.get(qn("w:val"), "9")) if outline is not None else 9
        return value + 1 if value < 9 else 0

    # ---- whole-document passes -------------------------------------------------------------------

    def _fixed(self, block: Block) -> bool:
        """Headings whose level follows from their wording."""
        return bool(
            block.continues_chapter or self._is_chapter(block.text) or FRONT.match(block.text)
            or BACK.match(block.text) or SECTION.match(block.text)
        )  # fmt: skip

    def _normalise_levels(self, result: list[Block]) -> None:
        """A lone "# Title" above "## Sections" is the title; the rest moves up one level."""
        headings = [b for b in result if b.role is Role.HEADING]
        free = [b for b in headings if not self._fixed(b)]
        first_text = next((b for b in result if b.text), None)
        if free and first_text is free[0] and not self.has_chapters:
            others = [b for b in headings if b is not free[0]]
            marked = self._hints.heading.get(free[0].element) or self._style_level(free[0].element)
            if others and marked and all(self._fixed(b) or b.level > free[0].level for b in others):
                free[0].role, free[0].level = Role.TITLE, 0
                free = free[1:]
        if not free:
            return
        shift = (2 if self.has_chapters else 1) - min(b.level for b in free)
        if not self.has_chapters and any(SECTION.match(b.text) and b.level == 1 for b in headings):
            shift = min(shift, 0)
        for block in free:
            block.level = max(1, min(3, block.level + shift))

    @staticmethod
    def _mark_references(result: list[Block]) -> None:
        inside = False
        for block in result:
            if block.role is Role.HEADING and block.level == 1:
                inside = bool(REFERENCES.match(block.text))
            elif inside and block.role in (Role.BODY, Role.LIST) and block.text:
                block.role = Role.REFERENCE

    def _mark_opening(self, result: list[Block]) -> None:
        """Everything before the first preliminary page or chapter is the cover, if it looks like one."""
        landmark = next(
            (i for i, b in enumerate(result) if b.role is Role.HEADING
             and (FRONT.match(b.text) or self._is_chapter(b.text))), 0)  # fmt: skip
        opening = result[:landmark]
        if opening and len([b for b in opening if b.text]) <= 40 and all(
            len(b.text) <= 400 and b.role is not Role.TABLE for b in opening
        ):  # fmt: skip
            for block in opening:
                block.role, block.level = Role.COVER, 0


def main_matter_start(result: list[Block], is_chapter: Callable[[str], bool]) -> int | None:
    """Index where chapter one begins, when something comes before it."""
    start = next((i for i, b in enumerate(result) if b.role is Role.HEADING and is_chapter(b.text)), None)
    if start is None:
        front = [i for i, b in enumerate(result) if b.role is Role.HEADING and FRONT.match(b.text)]
        if front:
            start = next((i for i, b in enumerate(result) if i > front[0] and b.role is Role.HEADING
                          and b.level == 1 and not FRONT.match(b.text)), None)  # fmt: skip
    return start or None


def _all_bold(element: Element) -> bool:
    if element.tag != P:
        return False
    visible = [r for r in runs(element) if any((t.text or "").strip() for t in r.iter(T))]

    def bold(run: Element) -> bool:
        node = run.find(f"{RPR}/{qn('w:b')}")
        return node is not None and node.get(qn("w:val"), "1") not in ("0", "false")

    return bool(visible) and all(bold(r) for r in visible)
