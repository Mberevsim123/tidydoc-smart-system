"""Applies the look. All formatting lives in named Word styles, so the author can still change
the whole document from Word's style gallery afterwards."""

from __future__ import annotations

import re

from docx.document import Document as WordDocument
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.opc.packuri import PackURI
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.parts.numbering import NumberingPart
from docx.shared import Cm, Pt, RGBColor
from docx.styles.style import ParagraphStyle
from lxml.etree import _Element as Element

from ..spec.models import Align, Borders, FormatSpec, LetterCase
from .ooxml import PPR, RPR, P, R, T, child, drop, has_drawing, insert_in_ppr, make, runs
from .structure import TYPED_MARKER, Block, Role

ALIGN = {
    Align.LEFT: WD_ALIGN_PARAGRAPH.LEFT, Align.CENTER: WD_ALIGN_PARAGRAPH.CENTER,
    Align.RIGHT: WD_ALIGN_PARAGRAPH.RIGHT, Align.JUSTIFY: WD_ALIGN_PARAGRAPH.JUSTIFY,
}  # fmt: skip
SYMBOL_FONTS = re.compile(r"symbol|wingdings|webdings|math", re.I)
KEPT_CHARACTER_STYLES = {"Strong", "Emphasis", "Hyperlink", "FootnoteReference", "EndnoteReference"}
W = qn("w:p")[: -len("p")]

BODY, LIST, REFERENCE = "TidyDoc Body", "TidyDoc List", "TidyDoc Reference"
COVER, QUOTE, CODE, FIGURE = "TidyDoc Cover", "TidyDoc Quote", "TidyDoc Code", "TidyDoc Figure"
TABLE_TEXT, TABLE_CAPTION, FIGURE_CAPTION = "TidyDoc Table Text", "Table Caption", "Figure Caption"
CONTENTS_HEADING = "TidyDoc Contents Heading"

ROLE_STYLE = {
    Role.BODY: BODY, Role.LIST: LIST, Role.REFERENCE: REFERENCE, Role.COVER: COVER, Role.TITLE: "Title",
    Role.QUOTE: QUOTE, Role.CODE: CODE, Role.FIGURE: FIGURE, Role.TABLE_CAPTION: TABLE_CAPTION,
    Role.FIGURE_CAPTION: FIGURE_CAPTION,
}  # fmt: skip


class StyleBook:
    """Creates or redefines the named styles from a specification."""

    def __init__(self, document: WordDocument, spec: FormatSpec) -> None:
        self._styles = document.styles
        self._spec = spec

    def build(self) -> None:
        body = self._spec.body
        self._define("Normal", base=None, line=1.0, after=0)
        common = {"line": body.line_spacing, "after": body.space_after}
        self._define(BODY, align=body.align, indent=body.first_line_indent, **common)
        self._define(LIST, align=body.align, **common)
        # Items of one list sit together; the gap comes after the last one.
        insert_in_ppr(self._styles[LIST].element.pPr, make("w:contextualSpacing"), ("jc", "outlineLvl"))
        hanging = 1.27 if self._spec.hanging_references else 0
        self._define(REFERENCE, left=hanging, indent=-hanging, **common)
        self._define(COVER, after=body.space_after)
        self._define(QUOTE, align=body.align, left=1.27, right=1.27, **common)
        self._define(CODE, font="Courier New", size=max(8, body.size - 2), left=0.6)
        self._define(FIGURE, align=Align.CENTER, before=6, after=6, keep_next=True)
        self._define(TABLE_TEXT, size=self._spec.tables.size or max(8, min(body.size, 11)), before=1, after=1)
        self._define(TABLE_CAPTION, bold=True, before=8, after=4, keep_next=True)
        self._define(FIGURE_CAPTION, bold=True, align=Align.CENTER, before=2, after=10)
        self._define("Title", size=self._spec.h1.size + 2, bold=True, align=Align.CENTER, after=14)
        for level in (1, 2, 3):
            self._heading(f"Heading {level}", level, outline=True)
        self._heading(CONTENTS_HEADING, 1, outline=False)
        for level in (1, 2, 3):
            self._define(f"toc {level}", left=(level - 1) * 0.6, after=3)
        self._define("table of figures", after=3)

    def id(self, name: str) -> str:
        return self._styles[name].style_id

    def _heading(self, name: str, level: int, outline: bool) -> None:
        h = self._spec.heading(level)
        style = self._define(name, font=h.font, size=h.size, color=h.color, align=h.align, bold=h.bold,
                             italic=h.italic, before=0 if level == 1 else 10, after=6 if level > 1 else 10,
                             line=min(self._spec.body.line_spacing, 1.5), keep_next=True)  # fmt: skip
        style.font.underline = h.underline
        style.font.all_caps = h.case is LetterCase.UPPER
        if outline:
            style.element.get_or_add_pPr().append(make("w:outlineLvl", val=level - 1))

    def _define(self, name: str, *, base: str | None = "Normal", font: str | None = None,
                size: float | None = None, color: str | None = None, bold: bool = False, italic: bool = False,
                align: Align = Align.LEFT, line: float = 1.0, before: float = 0, after: float = 0,
                left: float = 0, right: float = 0, indent: float = 0, keep_next: bool = False,
                ) -> ParagraphStyle:  # fmt: skip
        body = self._spec.body
        try:
            style = self._styles[name]
        except KeyError:
            style = self._styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
            style.quick_style = True
        element = style.element
        kept_numbering = element.find(f"{PPR}/{qn('w:numPr')}")
        drop(element, ["w:pPr", "w:rPr", "w:link"])
        if kept_numbering is not None:
            element.get_or_add_pPr().append(kept_numbering)
        style.base_style = self._styles[base] if base else None
        # Always state bold and italic so an inherited setting cannot leak in.
        style.font.bold, style.font.italic = bold, italic
        style.font.size = Pt(size or body.size)
        style.font.color.rgb = RGBColor.from_string(color or body.color)
        _set_font(element.get_or_add_rPr(), font or body.font)
        layout = style.paragraph_format
        layout.alignment = ALIGN[align]
        layout.space_before, layout.space_after = Pt(before), Pt(after)
        layout.line_spacing_rule = WD_LINE_SPACING.MULTIPLE
        layout.line_spacing = line
        layout.left_indent, layout.right_indent = Cm(left), Cm(right)
        layout.first_line_indent = Cm(indent)
        layout.keep_with_next = keep_next
        layout.widow_control = True
        return style


class Styler:
    """Strips accidental formatting from every block and attaches the right style."""

    def __init__(self, document: WordDocument, spec: FormatSpec, book: StyleBook) -> None:
        self._document = document
        self._spec = spec
        self._ids = {role: book.id(name) for role, name in ROLE_STYLE.items()}
        self._heading_ids = [book.id(f"Heading {n}") for n in (1, 2, 3)]
        self._table_text = book.id(TABLE_TEXT)
        self._bullets: str | None = None
        self._after_table = False
        self._style_numbering = {
            s.style_id: s.element.find(f"{PPR}/{qn('w:numPr')}") for s in document.styles
            if s.element.find(f"{PPR}/{qn('w:numPr')}") is not None
        }  # fmt: skip

    def apply(self, block: Block, bullet: bool = False) -> None:
        if block.role is Role.TABLE:
            self._table(block.element)
            self._after_table = True
            return
        keep_alignment = block.role is Role.COVER
        heading = block.role in (Role.HEADING, Role.TITLE)
        style = self._heading_ids[block.level - 1] if block.role is Role.HEADING else self._ids[block.role]
        self._paragraph(block.element, style, heading=heading, keep_alignment=keep_alignment)
        if block.role is Role.LIST:
            self._list(block, bullet)
        if block.role is Role.COVER and child(block.element.pPr, "w:jc") is None:
            block.element.pPr.jc_val = WD_ALIGN_PARAGRAPH.CENTER
        if self._after_table and block.role in (Role.BODY, Role.LIST, Role.QUOTE):
            block.element.pPr.spacing_before = Pt(10)
        self._after_table = False
        if has_drawing(block.element):
            self._fit_drawings(block.element)

    # ---- paragraphs and runs -----------------------------------------------------------------

    def _paragraph(self, p: Element, style: str, *, heading: bool = False, keep_alignment: bool = False,
                   keep_colour: bool = False) -> None:  # fmt: skip
        ppr = p.get_or_add_pPr()
        old = child(ppr, "w:pStyle")
        inherited = self._style_numbering.get(old.get(qn("w:val"))) if old is not None else None
        if inherited is not None and not heading and child(ppr, "w:numPr") is None:
            number = ppr.get_or_add_numPr()
            for node in inherited:
                number.append(make(node.tag.replace(W, "w:"), val=node.get(qn("w:val"))))
        unwanted = ["w:spacing", "w:ind", "w:shd", "w:pBdr", "w:tabs", "w:outlineLvl", "w:rPr", "w:keepNext",
                    "w:keepLines", "w:contextualSpacing", "w:framePr", "w:pageBreakBefore"]  # fmt: skip
        if not keep_alignment:
            unwanted.append("w:jc")
        if heading:
            # Typed numbers stay as text; automatic numbering of a mis-styled heading is kept.
            unwanted = [u for u in unwanted if u != "w:numPr"]
        drop(ppr, unwanted)
        ppr.style = style
        for run in runs(p):
            self._run(run, heading, keep_colour)

    def _run(self, run: Element, heading: bool, keep_colour: bool) -> None:
        rpr = run.find(RPR)
        if rpr is None:
            return
        unwanted = {"sz", "szCs", "highlight", "shd", "spacing", "w", "kern", "position", "bdr", "outline",
                    "shadow", "emboss", "imprint", "effect", "fitText", "snapToGrid"}  # fmt: skip
        if not keep_colour:
            unwanted.add("color")
        if heading:
            unwanted |= {"b", "bCs", "i", "iCs", "u", "caps", "smallCaps"}
        for node in list(rpr):
            name = node.tag.replace(W, "")
            symbol = name == "rFonts" and any(SYMBOL_FONTS.search(v) for v in node.attrib.values())
            style = name == "rStyle" and node.get(qn("w:val")) not in KEPT_CHARACTER_STYLES
            # "Not bold" written on a run would override the style, so it goes too.
            off = name in ("b", "bCs", "i", "iCs") and node.get(qn("w:val")) in ("0", "false")
            foreign = not node.tag.startswith(W)  # decorative effects from newer Word versions
            if name in unwanted or (name == "rFonts" and not symbol) or style or off or foreign:
                rpr.remove(node)
        if len(rpr) == 0:
            run.remove(rpr)

    # ---- lists ---------------------------------------------------------------------------------

    def _list(self, block: Block, bullet: bool) -> None:
        ppr = block.element.get_or_add_pPr()
        if bullet:
            self._bullets = self._bullets or create_bullet_list(self._document)
            number = ppr.get_or_add_numPr()
            number.append(make("w:ilvl", val=block.level))
            number.append(make("w:numId", val=self._bullets))
        elif child(ppr, "w:numPr") is None:
            # Numbers the author typed stay as typed; only the indent is made neat.
            self._tab_after_marker(block.element)
            ppr.ind_left, ppr.first_line_indent = Cm(1.27), Cm(-0.9)

    @staticmethod
    def _tab_after_marker(paragraph: Element) -> None:
        first = next((t for t in paragraph.iter(T) if (t.text or "").strip()), None)
        # The marker may be a run of its own ("1. " before a bold word), so stand in for what follows.
        match = TYPED_MARKER.match(f"{first.text}x") if first is not None else None
        if not match:
            return
        text = first.text
        run = first.getparent()
        first.text = text[: match.end()].strip()
        tail = OxmlElement("w:t")
        tail.text = text[match.end() :]
        tail.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        position = run.index(first)
        run.insert(position + 1, OxmlElement("w:tab"))
        run.insert(position + 2, tail)

    # ---- tables --------------------------------------------------------------------------------

    def _table(self, table: Element) -> None:
        shaded = any(c.get(qn("w:fill"), "auto").lower() not in ("auto", "ffffff")
                     for c in table.iter(qn("w:shd")))  # fmt: skip
        for paragraph in table.iter(P):
            self._paragraph(paragraph, self._table_text, keep_alignment=True, keep_colour=shaded)
            if has_drawing(paragraph):
                self._fit_drawings(paragraph)
        properties = table.tblPr
        drop(properties, ["w:tblW", "w:tblInd", "w:tblLayout", "w:jc"])
        _insert_ordered(properties, make("w:jc", val="center"))
        _insert_ordered(properties, make("w:tblW", w="5000", type="pct"))
        spec = self._spec.tables
        if spec.borders is not Borders.KEEP:
            drop(properties, ["w:tblBorders"])
            value = "single" if spec.borders is Borders.FULL else "nil"
            borders = OxmlElement("w:tblBorders")
            for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
                borders.append(make(f"w:{side}", val=value, sz="4", space="0", color="000000"))
            _insert_ordered(properties, borders)
            for cell in table.iter(qn("w:tcPr")):
                drop(cell, ["w:tcBorders"])
        rows = [r for r in table if r.tag == qn("w:tr")]
        for index, row in enumerate(rows):
            row_properties = row.get_or_add_trPr()
            drop(row_properties, ["w:cantSplit", "w:tblHeader"])
            row_properties.append(OxmlElement("w:cantSplit"))
            if index == 0 and len(rows) > 1:
                row_properties.append(OxmlElement("w:tblHeader"))
        if spec.bold_header and rows:
            for run in rows[0].iter(R):
                run.get_or_add_rPr().get_or_add_b()

    # ---- pictures --------------------------------------------------------------------------------

    def _fit_drawings(self, paragraph: Element) -> None:
        """Shrinks pictures that would run off the page; never enlarges them."""
        section = self._document.sections[-1]
        # A hair under the text width: an exact fit can be pushed sideways by rounding.
        limit = int((section.page_width - section.left_margin - section.right_margin) * 0.99)
        for inline in paragraph.iter(qn("wp:inline")):
            for side in ("distL", "distR"):
                if inline.get(side) is None:  # some layout engines assume a gap, which pushes it off-centre
                    inline.set(side, "0")
            extent = inline.find(qn("wp:extent"))
            width = int(extent.get("cx"))
            if width <= limit:
                continue
            for node in [extent, *inline.iter(qn("a:ext"))]:
                if node.get("cx") and node.get("cy"):
                    scale = limit / width
                    node.set("cx", str(int(int(node.get("cx")) * scale)))
                    node.set("cy", str(int(int(node.get("cy")) * scale)))


def _set_font(rpr: Element, name: str) -> None:
    fonts = rpr.get_or_add_rFonts()
    fonts.attrib.clear()
    for script in ("ascii", "hAnsi", "eastAsia", "cs"):
        fonts.set(qn(f"w:{script}"), name)


_TABLE_ORDER = ["tblStyle", "tblpPr", "tblOverlap", "bidiVisual", "tblStyleRowBandSize", "tblStyleColBandSize",
                "tblW", "jc", "tblCellSpacing", "tblInd", "tblBorders", "shd", "tblLayout", "tblCellMar",
                "tblLook", "tblCaption", "tblDescription", "tblPrChange"]  # fmt: skip


def _insert_ordered(properties: Element, node: Element) -> None:
    rank = {name: i for i, name in enumerate(_TABLE_ORDER)}
    mine = rank[node.tag.replace(W, "")]
    for index, existing in enumerate(properties):
        if rank.get(existing.tag.replace(W, ""), -1) > mine:
            properties.insert(index, node)
            return
    properties.append(node)


def create_bullet_list(document: WordDocument) -> str:
    """Adds a real Word bullet list and returns its id."""
    numbering = _numbering(document)
    used = [int(n.get(qn("w:abstractNumId"))) for n in numbering.iter(qn("w:abstractNum"))]
    abstract_id = max(used, default=-1) + 1
    levels = "".join(
        f'<w:lvl w:ilvl="{i}"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="{mark}"/>'
        f'<w:lvlJc w:val="left"/><w:pPr><w:ind w:left="{720 + 360 * i}" w:hanging="360"/></w:pPr></w:lvl>'
        for i, mark in enumerate("•–•")
    )
    abstract = parse_xml(
        f'<w:abstractNum {nsdecls("w")} w:abstractNumId="{abstract_id}">'
        f'<w:multiLevelType w:val="hybridMultilevel"/>{levels}</w:abstractNum>'
    )
    first_number = numbering.find(qn("w:num"))
    if first_number is None:
        numbering.append(abstract)
    else:
        first_number.addprevious(abstract)
    return str(numbering.add_num(abstract_id).numId)


def _numbering(document: WordDocument) -> Element:
    try:
        return document.part.part_related_by(RELATIONSHIP_TYPE.NUMBERING).element
    except KeyError:
        part = NumberingPart(
            PackURI("/word/numbering.xml"),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml",
            parse_xml(f"<w:numbering {nsdecls('w')}/>"), document.part.package,
        )  # fmt: skip
        document.part.relate_to(part, RELATIONSHIP_TYPE.NUMBERING)
        return part.element
