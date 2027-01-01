"""Proves that formatting did not change what the author wrote."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from docx.oxml.ns import qn
from lxml.etree import _Element as Element

from .ooxml import SDT, P, is_generated, words


class TextChangedError(Exception):
    """The formatted document does not contain exactly the author's words."""


@dataclass
class Ledger:
    """Every word removed on purpose (old contents lists, markup). Anything else is a fault."""

    removed: Counter[str] = field(default_factory=Counter)
    joins: int = 0  # places where a symbol stood inside a word: "**class**es" becomes "classes"

    def record(self, text: str) -> None:
        self.removed.update(words(text))


def snapshot(body: Element) -> list[str]:
    """All words in reading order, excluding what TidyDoc itself generated."""
    found: list[str] = []

    def visit(element: Element) -> None:
        for node in element:
            if node.tag == SDT and is_generated(node):
                continue
            if node.tag == P:
                found.extend(words(_raw_text(node)))
            visit(node)

    visit(body)
    return found


def _raw_text(paragraph: Element) -> str:
    """Text belonging directly to this paragraph, not to paragraphs nested in text boxes."""
    parts: list[str] = []

    def visit(element: Element) -> None:
        for node in element:
            if node.tag == P:
                continue
            if node.tag == qn("w:t"):
                parts.append(node.text or "")
            elif node.tag in (qn("w:tab"), qn("w:br"), qn("w:cr")):
                parts.append(" ")
            visit(node)

    visit(paragraph)
    return "".join(parts)


def verify(before: list[str], after: list[str], ledger: Ledger) -> None:
    """``after`` must be ``before`` minus the ledger, in the same order."""
    allowance, joins = ledger.removed.copy(), ledger.joins
    position = index = 0
    while index < len(before):
        word = before[index]
        current = after[position] if position < len(after) else None
        if current == word:
            position += 1
            index += 1
        elif current and (used := _joined(before, index, current)) and used - 1 <= joins:
            joins -= used - 1
            position += 1
            index += used
        elif allowance[word] > 0:
            allowance[word] -= 1
            index += 1
        else:
            context = " ".join(before[max(0, index - 4) : index + 5])
            raise TextChangedError(f"Text changed near: “{context}”")
    if position != len(after):
        raise TextChangedError(f"Unexpected extra text: “{' '.join(after[position : position + 8])}”")


def _joined(before: list[str], index: int, word: str) -> int:
    """How many consecutive original words make up ``word`` exactly; 0 if they do not."""
    built, used = "", 0
    while index + used < len(before) and len(built) < len(word):
        built += before[index + used]
        used += 1
    return used if built == word else 0
