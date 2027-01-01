"""Turns plain-language instructions into a :class:`FormatSpec`.

``RuleInterpreter`` needs no network or API key and always gives the same answer for the same
words. ``AssistedInterpreter`` asks a language model only about the leftovers; its answer passes
through the same strict model, and it never sees the document itself.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Protocol

from .models import Align, Borders, FormatSpec, Interpretation, LetterCase, Paper


class Interpreter(Protocol):
    def interpret(self, text: str, base: FormatSpec | None = None) -> Interpretation: ...


FONTS = {
    "times new roman": "Times New Roman", "times": "Times New Roman", "tnr": "Times New Roman",
    "arial": "Arial", "calibri": "Calibri", "cambria": "Cambria", "georgia": "Georgia",
    "garamond": "Garamond", "verdana": "Verdana", "tahoma": "Tahoma", "helvetica": "Helvetica",
    "courier new": "Courier New", "courier": "Courier New", "book antiqua": "Book Antiqua",
    "century gothic": "Century Gothic", "trebuchet ms": "Trebuchet MS", "trebuchet": "Trebuchet MS",
    "bookman old style": "Bookman Old Style", "aptos": "Aptos", "roboto": "Roboto",
}  # fmt: skip
COLORS = {
    "black": "000000", "blue": "1F4E9E", "dark blue": "1F3864", "navy blue": "1F3864",
    "navy": "1F3864", "red": "C00000", "green": "2E7D32", "dark green": "1B5E20",
    "grey": "595959", "gray": "595959", "purple": "5B2C83", "brown": "6B3E1E", "orange": "C55A11",
}  # fmt: skip
SPACING = {"single": 1.0, "double": 2.0, "one and a half": 1.5, "one and half": 1.5}
ALIGNMENTS = {
    "justif": Align.JUSTIFY, "cent": Align.CENTER, "left": Align.LEFT, "right": Align.RIGHT,
}  # fmt: skip

NUM = r"(\d+(?:\.\d+)?)"
UNIT = r"\s*(cm|centimet(?:er|re)s?|mm|millimet(?:er|re)s?|inch(?:es)?|in\b|\")"
NO = r"(?:no|without|remove|skip|don'?t (?:add|include|put|number)|do not (?:add|include|put|number))"

SCOPES: tuple[tuple[str, str], ...] = (
    ("h3", r"\b(?:sub[- ]?sub[- ]?(?:headings?|titles?)|heading 3|level 3 headings?|h3)\b"),
    ("h2", r"\b(?:sub[- ]?(?:headings?|titles?)|section (?:headings?|titles?)|heading 2"
           r"|level 2 headings?|h2)\b"),
    ("h1", r"\b(?:chapter (?:headings?|titles?|names?)|chapters?|main (?:headings?|titles?)"
           r"|heading 1|level 1 headings?|h1)\b"),
    ("headings", r"\b(?:all (?:the )?)?(?:headings?|headers|titles?)\b"),
    ("tables", r"\btables?\b"),
    ("body", r"\b(?:body(?: text)?|paragraphs?|main text|normal text|contents?|text|everything(?: else)?"
             r"|(?:the )?rest|(?:whole |entire )?(?:document|work|project)|write[- ]?up)\b"),
)  # fmt: skip
FILLER = {
    "a",
    "an",
    "the",
    "and",
    "or",
    "of",
    "for",
    "to",
    "in",
    "on",
    "at",
    "with",
    "use",
    "using",
    "make",
    "be",
    "is",
    "are",
    "should",
    "must",
    "have",
    "has",
    "it",
    "its",
    "this",
    "that",
    "i",
    "want",
    "need",
    "please",
    "set",
    "put",
    "add",
    "include",
    "insert",
    "give",
    "me",
    "my",
    "all",
    "each",
    "every",
    "also",
    "then",
    "size",
    "font",
    "fonts",
    "sized",
    "pt",
    "pts",
    "point",
    "points",
    "style",
    "styles",
    "format",
    "formatted",
    "formatting",
    "only",
    "same",
    "as",
    "by",
    "from",
    "into",
    "paper",
    "page",
    "pages",
    "face",
    "typeface",
    "color",
    "colour",
    "colored",
    "coloured",
    "line",
    "lines",
    "spacing",
    "spaced",
    "align",
    "aligned",
    "alignment",
    "apply",
    "keep",
    "will",
    "would",
    "like",
    "just",
    "let",
    "can",
    "you",
    "your",
    "everything",
    "document",
    "text",
    "whole",
    "written",
    "letters",
    "change",
    "throughout",
    "entire",
    "kindly",
    "start",
}
# Parts that cannot be styled on their own yet. Naming one must never restyle the whole document.
SPECIFIC_PARTS = (r"\b(?:abstract|dedications?|acknowledge?ments?|declarations?|certifications?|references?"
                  r"|bibliography|captions?|footnotes?|footers?|quot(?:es?|ations?)|(?:cover|title) page"
                  r"|appendi(?:x|ces)|logo|pictures?|images?|equations?|bullets?|lists)\b")  # fmt: skip
GROW = r"(?:bigger|larger|increas\w*|more|wider)"
SHRINK = r"(?:smaller|reduc\w*|decreas\w*|less|narrower)"
NEVER = r"(?:don'?t|do not|not|never|avoid|shouldn'?t|mustn'?t)"
NOT = r"\b(?:don'?t|do not|not|no|un|never|without|remove|shouldn'?t|mustn'?t)[ -]?(?:(?:be|make|use|it|them|the) ){0,3}"


JOINS = re.compile(r"(,|\b(?:and|but|while|then)\b)")
EMPHASIS = (("bold", "bold(?:ed|en)?"), ("italic", r"itali\w+"), ("underline", r"underlin\w*"))
CAPITALS = r"(?:all )?(?:capital(?:s|i[sz]ed?)?(?: letters?)?|upper ?case|(?:all |block )caps|caps)"


@dataclass
class _Draft:
    """Mutable working copy used while one instruction is being read."""

    data: dict
    understood: list[str] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    named_sides: set[str] = field(default_factory=set)

    def set(self, path: str, value: object, label: str | None = None) -> None:
        *parents, leaf = path.split(".")
        node = self.data
        for key in parents:
            node = node[key]
        node[leaf] = value
        if label and label not in self.understood:
            self.understood.append(label)

    def get(self, path: str) -> object:
        node: object = self.data
        for key in path.split("."):
            node = node[key]  # type: ignore[index]
        return node


SCOPE_LABEL = {"h1": "Main headings", "h2": "Subheadings", "h3": "Sub-subheadings",
               "headings": "Headings", "body": "Text", "tables": "Tables"}  # fmt: skip


def _cm(value: str, unit: str | None) -> float:
    number = float(value)
    unit = (unit or "").lower()
    if unit.startswith(("in", '"')):
        return round(number * 2.54, 2)
    if unit.startswith("m"):
        return round(number / 10, 2)
    return number


def _points(number: float) -> str:
    return f"{number:g} pt"


# Named styles are just shorthand: they expand to ordinary instructions.
NAMED_STYLES = {
    r"\bapa(?: ?7(?:th)?)?(?: ?(?:ed(?:ition|n)?\.?))?(?: (?:format|style))?(?! ref)": (
        "times new roman 12; double spacing; text left aligned; 1 inch margins; a4 paper;"
        "indent the first line by 1.27cm; no space between paragraphs; page numbers top right;"
        "headings 12 black bold; main headings centred; sub-subheadings italic;"
    ),
}


class RuleInterpreter:
    """Reads instructions sentence by sentence.

    Each rule *consumes* the words it understood. Whatever survives is reported back to the user,
    so an unsupported request is never silently ignored.
    """

    def interpret(self, text: str, base: FormatSpec | None = None) -> Interpretation:
        draft = _Draft((base or FormatSpec()).model_dump())
        leftovers: list[str] = []
        for pattern, meaning in NAMED_STYLES.items():
            # The named style goes first so the user's own words can override it.
            text, found = re.subn(pattern, " , ", text, flags=re.IGNORECASE)
            text = f"{meaning}\n{text}" if found else text
        for sentence in self._sentences(text):
            rest = self._document_rules(sentence, draft)
            leftovers += draft.unsupported + self._scoped_rules(rest, draft)
            draft.unsupported.clear()
        return Interpretation(
            spec=FormatSpec.model_validate(draft.data),
            understood=draft.understood,
            not_understood=leftovers,
        )

    @staticmethod
    def _sentences(text: str) -> Iterable[str]:
        text = text.lower().replace("\u2019", "'").replace("\u201d", '"').replace("\u201c", '"')
        for part in re.split(r"[;\n!?•]+|\.(?!\d)", text):
            if part.strip():
                yield " ".join(part.split())

    # ---- whole-document settings -------------------------------------------------------------

    def _document_rules(self, sentence: str, draft: _Draft) -> str:
        for rule in (self._relative, self._colors, self._margins, self._lists, self._numbering,
                     self._specific_parts, self._page, self._line_spacing, self._indents, self._tables, self._chapters):  # fmt: skip
            sentence = rule(sentence, draft)
        return sentence

    @staticmethod
    def _take(pattern: str, sentence: str, action: Callable[[re.Match[str]], bool | None]) -> str:
        """Run ``action`` on each match and blank the words out unless it returns False."""

        def replace(match: re.Match[str]) -> str:
            return match.group(0) if action(match) is False else " , "

        return re.sub(pattern, replace, sentence)

    @staticmethod
    def _each_clause(
        s: str, patterns: tuple[str, ...], action: Callable[[str], object], unless: str | None = None
    ) -> str:
        """Runs ``action`` on every clause that contains all ``patterns``, and blanks the clause out.

        Separate searches, not one clever pattern: crafted input must not be able to slow the server down.
        """
        parts = JOINS.split(s)
        for index in range(0, len(parts), 2):
            clause = parts[index]
            if all(re.search(p, clause) for p in patterns) and not (unless and re.search(unless, clause)):
                action(" ".join(clause.split()))
                parts[index] = " , "
        return "".join(parts)

    def _relative(self, s: str, d: _Draft) -> str:
        """ "Increase the line spacing": a change to something other than the text size."""

        def step(path: str, by: float, low: float, high: float, label: str) -> Callable[[str], None]:
            def act(clause: str) -> None:
                sign = 1 if re.search(rf"\b{GROW}\b", clause) else -1
                value = min(high, max(low, float(str(d.get(path))) + sign * by))
                d.set(path, value, f"{label} {value:g}")

            return act

        change = rf"\b(?:{GROW}|{SHRINK})\b"
        gap = r"\bspac(?:e|ing) (?:between|after) (?:the )?paragraphs?\b"
        spacing = r"\bspacing\b"
        exact = r"\d|\b(?:single|double|half)\b"
        s = self._each_clause(s, (change, gap), step("body.space_after", 6, 0, 72, "Space after paragraphs (pt)"),
                              unless=exact)  # fmt: skip
        s = self._each_clause(s, (change, spacing), step("body.line_spacing", 0.5, 1, 3, "Line spacing"),
                              unless=exact)  # fmt: skip
        nouns = r"\b(?:margins?|page numbers?|borders?|indent\w*|pictures?|images?|figures?)\b"
        s = self._each_clause(s, (change, nouns), d.unsupported.append, unless=exact)
        # "Increase the line spacing to 2": the figure says it all, so the verb can go.
        parts = JOINS.split(s)
        for index in range(0, len(parts), 2):
            if re.search(rf"{spacing}|\bmargins?\b", parts[index]):
                parts[index] = re.sub(change, " ", parts[index])
        return "".join(parts)

    def _specific_parts(self, s: str, d: _Draft) -> str:
        table, spaced = r"\btables?\b", r"\bspac(?:ed|ing)\b"
        s = self._each_clause(s, (table, spaced, r"\bsingle\b"),
                              lambda _: d.understood.append("Tables: single spacing"))  # fmt: skip
        for patterns in ((table, spaced), (rf"\b{NEVER}\b", spaced), (SPECIFIC_PARTS,)):
            s = self._each_clause(s, patterns, d.unsupported.append)
        return s

    def _colors(self, s: str, d: _Draft) -> str:
        def black_and_white(_: re.Match[str]) -> None:
            d.set("body.color", "000000", "Black and white")
            for level in ("h1", "h2", "h3"):
                d.set(f"{level}.color", None)

        return self._take(r"\bblack (?:and|&) white\b|\bb ?& ?w\b|\bno colou?rs?\b",
                          s, black_and_white)  # fmt: skip

    def _margins(self, s: str, d: _Draft) -> str:
        sides = ("top", "bottom", "left", "right")
        explicit = d.named_sides

        def one(match: re.Match[str]) -> bool | None:
            named = [x for x in sides if x in match.group(0)]
            explicit.update(named)
            # A general "margins 1 inch" must not undo "left margin 1.5 inch" beside it.
            named = named or [x for x in sides if x not in explicit]
            value = _cm(*[g for g in match.groups() if g is not None][:2])
            if not 0 <= value <= 10:
                return False
            for side in named:
                d.set(f"page.{side}", value)
            d.understood.append(f"{' & '.join(named).capitalize() if len(named) < 4 else 'All'}"
                                f" margins {value:g} cm")  # fmt: skip
            return None

        side = r"(?:top|bottom|left|right)"
        group = rf"(?:{side}(?:\s*(?:,|and|&)\s*(?:the )?{side})*)"
        s = self._take(rf"\b{group}\s*margins?\s*(?:of|to|at|is|are|should be|=|:)*\s*{NUM}{UNIT}?",
                       s, lambda m: one(m))  # fmt: skip
        s = self._take(rf"{NUM}{UNIT}?\s*(?:on |for |at )?(?:the )?{group}\s*margins?", s, one)
        # "margins: 4cm left, 2.5cm right" / "margins left 4cm, right 2.5cm"
        if "margin" in s:
            s = self._take(rf"\b{side}\s*(?:of|to|is|=|:)*\s*{NUM}{UNIT}", s, one)
            s = self._take(rf"{NUM}{UNIT}\s*(?:on |at |from )?(?:the )?{side}\b", s, one)
        if explicit:
            s = self._take(rf"\b(?:the )?(?:all )?(?:others?|rest)(?: (?:sides|margins|ones))?"
                           rf"\s*(?:of|to|is|are|at|=|:)*\s*{NUM}{UNIT}", s, one)  # fmt: skip
        s = self._take(rf"\bmargins?\s*(?:of|to|at|is|are|all|round|around|should be|=|:|\s)*"
                       rf"{NUM}{UNIT}?(?: (?:all round|all around|on all sides))?", s, one)  # fmt: skip
        s = self._take(rf"{NUM}{UNIT}?\s*(?:(?:on |for )?(?:all )?(?:the )?other |page )?margins?(?: (?:all round|all around|on all sides))?",
                       s, one)  # fmt: skip
        return re.sub(r"\bmargins?\b(?=[\s,:]*$|\s*,)", " , ", s) if d.understood else s

    def _lists(self, s: str, d: _Draft) -> str:
        items = (
            ("contents", "Table of contents", r"(?:table of contents?|contents? (?:table|page)|toc)"),
            ("list_of_tables", "List of tables", r"(?:list of tables|lot)"),
            ("list_of_figures", "List of figures", r"(?:list of figures|lof)"),
        )
        for key, label, words in items:
            s = self._take(rf"\b{NO}\s+(?:an?y? |the )?(?:automatic )?{words}\b", s,
                           lambda _, k=key, x=label: d.set(k, False, f"No {x.lower()}"))  # fmt: skip
            s = self._take(rf"\b(?:(?:automatic|auto|clickable) )?{words}\b", s,
                           lambda _, k=key, x=label: d.set(k, True, x))  # fmt: skip
        s = self._take(r"\blist of (?:tables and figures|figures and tables)\b", s, lambda _: None)  # fmt: skip
        s = self._take(r"\b(?:no|without) hanging (?:indents?)\b", s,
                       lambda _: d.set("hanging_references", False, "No hanging indent"))  # fmt: skip
        return self._take(
            r"\b(?:references? (?:with |in |using )?)?hanging (?:indents?|references?)"
            r"(?: (?:for|on|in) (?:the )?references?)?\b",
            s, lambda _: d.set("hanging_references", True, "References with hanging indent"))  # fmt: skip

    def _numbering(self, s: str, d: _Draft) -> str:
        def roman(_: re.Match[str]) -> None:
            d.set("numbering.enabled", True)
            d.set("numbering.roman_prelims", True, "Roman numerals before the first chapter")

        def hide_first(_: re.Match[str]) -> None:
            d.set("numbering.hide_on_first", True, "No number on the first page")

        def off(_: re.Match[str]) -> None:
            d.set("numbering.enabled", False, "No page numbers")

        def on(match: re.Match[str]) -> None:
            words = match.group(0)
            d.set("numbering.enabled", True)
            if re.search(r"\btop\b|header", words):
                d.set("numbering.in_header", True)
            elif re.search(r"bottom|footer", words):
                d.set("numbering.in_header", False)
            for stem, align in ALIGNMENTS.items():
                if stem != "justif" and re.search(rf"\b{stem}", words):
                    d.set("numbering.align", align)
            place = "top" if d.get("numbering.in_header") else "bottom"
            d.understood.append(f"Page numbers: {place} {Align(d.get('numbering.align')).value}")

        def from_chapter_one(_: re.Match[str]) -> None:
            d.set("numbering.enabled", True)
            d.set("numbering.roman_prelims", True, "Page 1 is chapter one, with Roman numerals before it")

        first = r"(?:the )?(?:first|cover|title) page"
        s = self._take(r"\b(?:page )?number(?:s|ing)?(?: of pages)?(?: should| must| to)? (?:start|begin)s?"
                       r" (?:from|at|on|in|with)(?: the)? (?:chapter (?:one|1)|first chapter|introduction)\b",
                       s, from_chapter_one)  # fmt: skip
        s = self._take(r"\bprelim\w*(?: pages?)?(?: should| must)?(?: be)?(?: numbered)? (?:in|with|using|use)"
                       r"(?: lower ?case)? roman(?: numerals?| numbers?| figures?)?\b", s, roman)  # fmt: skip
        s = self._take(r"\barabic (?:numerals?|numbers?)(?: (?:from|for|in) (?:the )?(?:chapters?|main body|body)"
                       r"(?: (?:one|1))?)?", s, lambda _: d.set("numbering.enabled", True))  # fmt: skip
        s = self._take(rf"\b(?:no|without|hide|remove|skip)(?: the)? (?:page )?numbers? (?:on|from) {first}"
                       rf"|\b(?:except|but not|not) (?:on )?{first}"
                       rf"|\bdon'?t number {first}|\b{first} (?:without|with no|has no)(?: a| page)? numbers?", s, hide_first)  # fmt: skip
        s = self._take(
            r"(?<!new )(?<!times )\b(?:use |with |in )?(?:lower ?case )?roman(?: numerals?| numbers?| figures?| numbering)?"
            r"(?: page numbers?)?(?: (?:for|on|in|before)(?: the)? (?:prelim\w*(?: pages?)?"
            r"|front matter|first chapter|chapter (?:one|1)|early pages))?"
            r"(?:,? (?:and |then )*(?:arabic|normal|1, ?2, ?3)(?: numerals?| numbers?)?"
            r"(?: (?:for|from|in)(?: the)? (?:rest|main body|body|chapters?(?: one| 1)?))?)?",
            s, roman)  # fmt: skip
        s = self._take(rf"\b{NO}(?: the)?(?: page)? ?(?:numbers?|numbering|pages)\b", s, off)
        place = (r"(?:[ ,]*(?:at|on|in|to|the|of|page|and|bottom|top|cent(?:er|re)d?|middle|left"
                 r"|right|footer|header|corner|hand|side)\b)*")  # fmt: skip
        return self._take(
            rf"\b(?:(?:bottom|top)[ -]?(?:cent(?:er|re)|left|right)? )?"
            rf"(?:page numbers?|page numbering|number(?:ing)?(?: of)?(?: all| each| every)?(?: the)?"
            rf" pages?|paginat\w+|numbered pages){place}", s, on)  # fmt: skip

    def _page(self, s: str, d: _Draft) -> str:
        for paper in Paper:
            s = self._take(rf"\b{paper.value.lower()}(?:[- ]?size(?:d)?)?(?: (?:paper|page|size))*\b",
                           s, lambda _, p=paper: d.set("page.paper", p, f"{p.value} paper")
                           if p is Paper.A4 or re.search("paper|size|page", _.group(0)) else False)  # fmt: skip
        s = self._take(r"\blandscape(?: (?:orientation|mode|page))?\b", s,
                       lambda _: d.set("page.landscape", True, "Landscape"))  # fmt: skip
        return self._take(r"\bportrait(?: (?:orientation|mode|page))?\b", s,
                          lambda _: d.set("page.landscape", False, "Portrait"))  # fmt: skip

    def _line_spacing(self, s: str, d: _Draft) -> str:
        def put(match: re.Match[str]) -> bool | None:
            token = next(g for g in match.groups() if g)
            value = SPACING.get(token) or float(token)
            if not 1 <= value <= 3:
                return False
            d.set("body.line_spacing", value, f"Line spacing {value:g}")
            return None

        def after(match: re.Match[str]) -> bool | None:
            value = float(match.group(1)) if match.group(1) else 0
            if value > 72:
                return False
            d.set("body.space_after", value, f"Space after paragraphs {value:g} pt")
            return None

        s = self._take(
            r"\b(?:no|remove)(?: extra)? spac(?:e|ing) (?:between|after) paragraphs?\b()", s, after
        )
        s = self._take(rf"{NUM}\s*(?:pts?|points?)?\s*spac(?:e|ing) (?:between|after) paragraphs?",
                       s, after)  # fmt: skip
        words = "|".join(SPACING)
        s = self._take(rf"\b({words})(?:[- ]?line)?[- ]?spac(?:ed?|ing)\b", s, put)
        s = self._take(rf"\b{NUM}\s*(?:lines?)?[- ]?spac(?:ed|ing)\b", s, put)
        s = self._take(rf"\b(?:line )?spacing\s*(?:of|to|at|is|should be|=|:)*\s*(?:{NUM}|({words}))"
                       rf"(?: lines?)?", s, put)  # fmt: skip
        return s

    def _indents(self, s: str, d: _Draft) -> str:
        def put(match: re.Match[str]) -> None:
            groups = match.groupdict()
            value = _cm(groups["n"], groups["u"]) if groups.get("n") else 1.27
            d.set("body.first_line_indent", min(value, 10), f"First line indent {value:g} cm")

        s = self._take(rf"\b(?:{NO})\s+(?:first[- ]line |paragraph )?indent\w*", s,
                       lambda _: d.set("body.first_line_indent", 0, "No first line indent"))  # fmt: skip
        measure = UNIT.replace("(cm", "(?P<u>cm", 1)
        return self._take(
            rf"\b(?:indent(?:ed)? (?:the )?(?:first line|paragraphs?)|(?:first[- ]line|paragraph)"
            rf" indent\w*)(?: of (?:each|every|all) paragraphs?)?"
            rf"(?:\s*(?:by|of|to|at|=|:)*\s*(?P<n>\d+(?:\.\d+)?){measure})?", s, put)  # fmt: skip

    def _tables(self, s: str, d: _Draft) -> str:
        sentence_scope = s
        edge = r"(?:borders?|grid ?lines?|lines)"
        s = self._take(rf"\b(?:no|without|remove)(?: the)? (?:table )?{edge}"
                       rf"(?: (?:on|for|from|in)(?: the| all)* tables?)?\b", s,
                       lambda _: d.set("tables.borders", Borders.NONE, "Tables without borders"))  # fmt: skip
        s = self._take(rf"\b(?:full |all |complete )?{edge} (?:on|for|around|in)(?: the| all| every)* tables?\b"
                       rf"|\b(?:all )?tables? (?:should |must )?(?:with|have|has)(?: full| all)? {edge}\b"
                       rf"|\b(?:full|all|table)(?: table)? {edge}\b|\bbordered tables?\b", s,
                       lambda _: d.set("tables.borders", Borders.FULL, "Tables with full borders"))  # fmt: skip
        if "table" in sentence_scope:
            s = self._take(r"\bbold headers?\b|\bheaders? bold\b", s, lambda _: d.set(
                "tables.bold_header", True, "Table headers bold"))  # fmt: skip
        return self._take(
            r"\bbold (?:the )?table (?:headers?|header rows?|headings?)\b"
            r"|\btable (?:headers?|header rows?|headings?)(?: in| should be| must be)? bold\b",
            s, lambda _: d.set("tables.bold_header", True, "Table headers bold"))  # fmt: skip

    def _chapters(self, s: str, d: _Draft) -> str:
        where = r"(?:start\w*|begin\w*|be|go)?\s*(?:on|in|from)?\s*(?:its own|a|their own)?\s*"
        s = self._take(rf"\b(?:each|every|all|new)?\s*(?:chapters?|main headings?)(?: should| must)?"
                       rf"\s*{where}(?:new|fresh|separate|own) pages?\b", s,
                       lambda _: d.set("chapter_new_page", True, "Chapters start on a new page"))  # fmt: skip
        return self._take(r"\bno page breaks?(?: (?:before|between) (?:chapters?|headings?))?\b", s,
                          lambda _: d.set("chapter_new_page", False, "No page break before headings"))  # fmt: skip

    # ---- settings that depend on "which part of the document?" -------------------------------

    def _scoped_rules(self, sentence: str, draft: _Draft) -> list[str]:
        leftovers: list[str] = []
        scope, named = "body", False
        for raw in re.split(r",|\band\b|\bbut\b|\bthen\b|\bwhile\b|&", sentence):
            fragment = f" {raw.strip()} "
            if not fragment.strip():
                continue
            for name, pattern in SCOPES:
                if re.search(pattern, fragment):
                    scope, named = name, True
                    fragment = re.sub(pattern, " ", fragment)
                    break
            else:
                named = False
            rest = self._attributes(fragment, scope, named, draft)
            words = [w for w in re.findall(r"[a-z0-9.\-']+", rest) if w not in FILLER]
            if words:
                leftovers.append(raw.strip())
        return leftovers

    def _attributes(self, s: str, scope: str, named: bool, d: _Draft) -> str:
        s = f" {' '.join(s.split())} "
        targets = {"headings": ("h1", "h2", "h3")}.get(scope, (scope,))
        is_heading = targets[0].startswith("h")
        label = SCOPE_LABEL[scope]

        def set_all(key: str, value: object, text: str, paths: tuple[str, ...] = targets) -> None:
            for target in paths:
                d.set(f"{target}.{key}", value)
            note = f"{label}: {text}"
            if note not in d.understood:
                d.understood.append(note)

        def font(match: re.Match[str]) -> None:
            name = FONTS[match.group(1)]
            if is_heading:
                set_all("font", name, name)
            else:
                d.set("body.font", name, name)

        if scope != "tables":
            s = self._take(rf"{NOT}(?:justif\w*|cent(?:er|re)\w*)\b", s,
                           lambda _: set_all("align", Align.LEFT, "left aligned"))  # fmt: skip
        if is_heading:
            for key, word in EMPHASIS:
                s = self._take(rf"{NOT}{word}\b", s, lambda _, k=key: set_all(k, False, f"not {k}"))  # fmt: skip
            s = self._take(rf"{NOT}(?:in )?{CAPITALS}\b", s,
                           lambda _: set_all("case", LetterCase.KEEP, "capitals as typed"))  # fmt: skip
        if re.search(rf"\b{NEVER}\b", s):
            return s  # a refusal we cannot express: applying the rest would do the opposite

        s = self._take(rf"\b({'|'.join(sorted(FONTS, key=len, reverse=True))})\b", s, font)

        def resize(match: re.Match[str]) -> bool | None:
            amount = float(match.groupdict().get("by") or 2)
            step = amount if re.search(rf"\b{GROW}\b", match.group(0)) else -amount
            for target in targets:
                current = d.get(f"{target}.size") or d.get("body.size")
                d.set(f"{target}.size", min(72, max(6, float(current) + step)))  # type: ignore[arg-type]
            d.understood.append(f"{label}: {'bigger' if step > 0 else 'smaller'}")
            return None

        def size(match: re.Match[str]) -> bool | None:
            value = float(match.group(1))
            if not 6 <= value <= 72:
                return False
            set_all("size", value, _points(value))
            return None

        change = r"(?:bigger|larger|increased?|smaller|reduced?|decreased?)"
        unit = r"(?:\s*(?:pts?|points?|sizes?))?"
        by = r"(?P<by>\d{1,2}(?:\.\d)?)"
        s = self._take(rf"\b(?:by )?{by}{unit} {change}\b", s, resize)
        s = self._take(rf"\b{change}(?: (?:the|font|size))* by {by}{unit}(?!\w)", s, resize)
        s = self._take(rf"\b{change}\b", s, resize)
        s = self._take(rf"\b{NUM}\s*(?:pts?|points?)?(?![\w%])", s, size)

        if is_heading:
            for key, word in EMPHASIS:
                s = self._take(rf"\b{word}\b", s, lambda _, k=key: set_all(k, True, k))
            s = self._take(rf"\b(?:in )?{CAPITALS}\b", s,
                           lambda _: set_all("case", LetterCase.UPPER, "capital letters"))  # fmt: skip

        if scope != "tables":
            names = "|".join(sorted(COLORS, key=len, reverse=True))
            s = self._take(rf"\b({names})\b", s,
                           lambda m: set_all("color", COLORS[m.group(1)], m.group(1)))  # fmt: skip

            def align(match: re.Match[str]) -> None:
                value = next(v for k, v in ALIGNMENTS.items() if match.group(1).startswith(k))
                if value is Align.JUSTIFY and is_heading and not named:
                    # "headings bold, justified": justification is always meant for the text
                    d.set("body.align", value, "Text: justified")
                else:
                    shown = "justified" if value is Align.JUSTIFY else f"{value.value} aligned"
                    set_all("align", value, shown)

            s = self._take(r"\b(justif\w*|cent(?:er|re)\w*|left|right)(?:[- ]?align\w*)?\b", s, align)
        return s
