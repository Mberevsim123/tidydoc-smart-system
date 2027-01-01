"""Small helpers over WordprocessingML so that no other module deals with raw XML plumbing."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator

from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from lxml.etree import _Element as Element

GENERATED_TAG = "tidydoc-generated"
BOOKMARK_PREFIX = "_Toc9"
WORD = re.compile(r"[^\W_]+", re.UNICODE)

P, TBL, R, T, SDT = qn("w:p"), qn("w:tbl"), qn("w:r"), qn("w:t"), qn("w:sdt")
PPR, RPR, SECT = qn("w:pPr"), qn("w:rPr"), qn("w:sectPr")
_TEXTBOX = qn("w:txbxContent")
_BREAKS = {qn("w:br"), qn("w:cr")}
_TAB = qn("w:tab")
_DRAWINGS = (qn("w:drawing"), qn("w:pict"), qn("w:object"))
# What must stay after an element inserted near the end of w:pPr (schema order).
_PPR_TAIL = (qn("w:divId"), qn("w:cnfStyle"), RPR, SECT, qn("w:pPrChange"))


def make(tag: str, **attrs: str) -> Element:
    element = OxmlElement(tag)
    for key, value in attrs.items():
        element.set(qn(f"w:{key}"), str(value))
    return element


def blocks(container: Element) -> Iterator[Element]:
    """Paragraphs and tables in reading order, looking inside content controls."""
    for child in list(container):
        if child.tag in (P, TBL):
            yield child
        elif child.tag == SDT and not is_generated(child):
            content = child.find(qn("w:sdtContent"))
            if content is not None:
                yield from blocks(content)


def is_generated(sdt: Element) -> bool:
    tag = sdt.find(f"{qn('w:sdtPr')}/{qn('w:tag')}")
    return tag is not None and tag.get(qn("w:val")) == GENERATED_TAG


def _walk(element: Element) -> Iterator[Element]:
    """Descendants, without entering text boxes (they hold paragraphs of their own)."""
    for child in element:
        yield child
        if child.tag != _TEXTBOX:
            yield from _walk(child)


def runs(paragraph: Element) -> list[Element]:
    return [e for e in _walk(paragraph) if e.tag == R]


def text_of(paragraph: Element) -> str:
    parts = []
    for element in _walk(paragraph):
        if element.tag == T:
            parts.append(element.text or "")
        elif element.tag in _BREAKS:
            parts.append("\n")
        elif element.tag == _TAB and element.getparent().tag == R:
            parts.append("\t")
    return "".join(parts)


def has_drawing(element: Element) -> bool:
    return any(next(element.iter(tag), None) is not None for tag in _DRAWINGS)


def has_page_break(paragraph: Element) -> bool:
    return any(b.get(qn("w:type")) == "page" for b in paragraph.iter(qn("w:br")))


def child(parent: Element, tag: str) -> Element | None:
    return parent.find(qn(tag))


def drop(parent: Element | None, tags: Iterable[str]) -> None:
    if parent is None:
        return
    wanted = {qn(t) for t in tags}
    for element in [c for c in parent if c.tag in wanted]:
        parent.remove(element)


def remove(element: Element) -> None:
    parent = element.getparent()
    if parent is not None:
        parent.remove(element)


def set_outline_level(paragraph: Element, level: int | None) -> None:
    ppr = paragraph.get_or_add_pPr()
    drop(ppr, ["w:outlineLvl"])
    if level is None:
        return
    node = make("w:outlineLvl", val=level)
    for index, existing in enumerate(ppr):
        if existing.tag in _PPR_TAIL:
            ppr.insert(index, node)
            return
    ppr.append(node)


def new_paragraph(text: str = "", style_id: str | None = None) -> Element:
    paragraph = OxmlElement("w:p")
    if style_id:
        paragraph.get_or_add_pPr().append(make("w:pStyle", val=style_id))
    for index, part in enumerate(text.split("\t")):
        if index:
            run = OxmlElement("w:r")
            run.append(OxmlElement("w:tab"))
            paragraph.append(run)
        if part:
            paragraph.append(new_run(part))
    return paragraph


def new_run(text: str) -> Element:
    run = OxmlElement("w:r")
    node = OxmlElement("w:t")
    node.text = text
    node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    run.append(node)
    return run


def field_char(kind: str) -> Element:
    run = OxmlElement("w:r")
    run.append(make("w:fldChar", fldCharType=kind))
    return run


def field_code(code: str) -> Element:
    run = OxmlElement("w:r")
    node = OxmlElement("w:instrText")
    node.text = f" {code} "
    node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    run.append(node)
    return run


def words(text: str) -> list[str]:
    return WORD.findall(text)


def insert_in_ppr(ppr: Element, node: Element, before: tuple[str, ...]) -> None:
    """Inserts ``node`` ahead of any of the named siblings, keeping the order Word requires."""
    followers = {qn(f"w:{name}") for name in before} | set(_PPR_TAIL)
    for index, existing in enumerate(ppr):
        if existing.tag in followers:
            ppr.insert(index, node)
            return
    ppr.append(node)
