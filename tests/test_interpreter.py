import time

import pytest
from pydantic import ValidationError

from app.spec.interpreter import RuleInterpreter
from app.spec.models import Align, BodySpec, Borders, FormatSpec, LetterCase, Paper

read = RuleInterpreter().interpret


def test_the_headline_example():
    r = read(
        "Times New Roman 12, double spacing, justified, chapter titles bold and centred, "
        "number the pages at the bottom, add a table of contents."
    )
    s = r.spec
    assert (s.body.font, s.body.size, s.body.line_spacing) == ("Times New Roman", 12, 2)
    assert s.body.align is Align.JUSTIFY
    assert s.h1.bold and s.h1.align is Align.CENTER and s.h2.align is Align.LEFT
    assert s.numbering.enabled and not s.numbering.in_header and s.contents
    assert r.not_understood == []
    assert not s.numbering.roman_prelims  # 'Times New Roman' is not a Roman numeral


@pytest.mark.parametrize(
    ("text", "path", "expected"),
    [
        ("Arial 11", "body.font", "Arial"),
        ("font size 11 for body, 14 for headings", "h2.size", 14),
        ("font size 11 for body, 14 for headings", "body.size", 11),
        ("1.5 line spacing", "body.line_spacing", 1.5),
        ("line spacing of 1.5", "body.line_spacing", 1.5),
        ("one and a half spacing", "body.line_spacing", 1.5),
        ("1 inch margins", "page.left", 2.54),
        ("margins of 2.5cm on all sides", "page.top", 2.5),
        ("left margin 1.5 inches, other things normal", "page.left", 3.81),
        ("margins: left 4cm, right 2.5cm", "page.left", 4),
        ("margins: left 4cm, right 2.5cm", "page.right", 2.5),
        ("top and bottom margins 3 cm", "page.bottom", 3),
        ("headings in capital letters", "h1.case", LetterCase.UPPER),
        ("subheadings italic, not bold", "h2.italic", True),
        ("subheadings italic, not bold", "h2.bold", False),
        ("headings dark blue", "h3.color", "1F3864"),
        ("headings bold, justified", "body.align", Align.JUSTIFY),
        ("page numbers at the top right", "numbering.in_header", True),
        ("page numbers at the top right", "numbering.align", Align.RIGHT),
        ("number pages bottom centre", "numbering.align", Align.CENTER),
        ("roman numerals for preliminary pages", "numbering.roman_prelims", True),
        ("page numbers at the bottom but not on the cover page", "numbering.hide_on_first", True),
        ("no page numbers", "numbering.enabled", False),
        ("don't add a table of contents", "contents", False),
        ("list of tables and list of figures", "list_of_figures", True),
        ("A4 paper, landscape", "page.landscape", True),
        ("letter size", "page.paper", Paper.LETTER),
        ("full borders on all tables", "tables.borders", Borders.FULL),
        ("indent the first line by 1.27cm", "body.first_line_indent", 1.27),
        ("each chapter starts on a new page", "chapter_new_page", True),
        ("left margin 1.5 inch, others 1 inch", "page.left", 3.81),
        ("left margin 1.5 inch, others 1 inch", "page.right", 2.54),
        ("left margin 4cm and all other margins 2cm", "page.left", 4),
        ("left margin 4cm and all other margins 2cm", "page.top", 2),
        ("tables with full borders and bold headers", "tables.bold_header", True),
        ("Left margin 1.5 inch. Other margins 1 inch.", "page.left", 3.81),
        ("APA 7th edition", "body.line_spacing", 2),
        ("APA 7th edition", "h1.align", Align.CENTER),
        ("APA format, Arial 11", "body.font", "Arial"),
        ("cover page without number", "numbering.hide_on_first", True),
        ("no space between paragraphs", "body.space_after", 0),
    ],
)
def test_phrases(text, path, expected):
    value = read(text).spec
    for key in path.split("."):
        value = getattr(value, key)
    assert value == expected


def test_corrections_build_on_the_previous_spec():
    first = read("Arial 11, headings 14").spec
    second = read("make the headings bigger", first).spec
    assert second.h2.size == 16 and second.body.font == "Arial" and second.body.size == 11


def test_unsupported_requests_are_reported_not_ignored():
    r = read("Arial 12, add a watermark that says draft")
    assert any("watermark" in x for x in r.not_understood)


def test_impossible_values_are_reported():
    r = read("font size 500")
    assert r.spec.body.size == 12 and r.not_understood


@pytest.mark.parametrize("bad", ['Arial"/><w:x', "", "A" * 60])
def test_font_names_cannot_carry_markup(bad):
    with pytest.raises(ValidationError):
        BodySpec(font=bad)


@pytest.mark.parametrize(
    ("text", "path", "expected"),
    [
        ("don't justify the text", "body.align", Align.LEFT),
        ("headings should not be bold", "h2.bold", False),
        ("don't make the headings bold", "h1.bold", False),
        ("do not centre the chapter titles", "h1.align", Align.LEFT),
        ("increase the line spacing", "body.size", 12),
        ("increase the line spacing", "body.line_spacing", 1.65),
        ("increase the line spacing to 2", "body.line_spacing", 2),
        ("increase the line spacing to 2", "body.size", 12),
        ("reduce the space between paragraphs", "body.space_after", 0),
        ("increase the margins to 3cm", "page.left", 3),
        ("increase the font size to 14", "body.size", 14),
        ("make the headings 4 points bigger", "h2.size", 18),
        ("increase the font size by 1", "body.size", 13),
        ("make the text smaller", "body.size", 10),
        ("size 14 for chapter titles and 11 for everything else", "body.size", 11),
        ("capitalize the chapter titles", "h1.case", LetterCase.UPPER),
        ("preliminary pages in roman figures", "numbering.roman_prelims", True),
        ("page number should start from chapter one", "numbering.roman_prelims", True),
        ("single spacing for tables, double spacing for the body", "body.line_spacing", 2),
        ("i want the whole work in TNR 12, justify everything", "body.align", Align.JUSTIFY),
    ],
)
def test_everyday_wording_is_fully_understood(text, path, expected):
    test_phrases(text, path, expected)
    assert read(text).not_understood == []


@pytest.mark.parametrize(
    "text",
    [
        "abstract in single spacing",
        "captions size 10",
        "footnotes in Arial 9",
        "make the margins bigger",
        "make the page numbers bigger",
        "make the pictures smaller",
        "tables in double spacing",
        "don't use double spacing",
        "don't use Arial",
        "references in blue",
    ],
)
def test_a_request_is_never_applied_to_the_wrong_thing(text):
    """Better to say "not yet" than to restyle the whole document by mistake."""
    reading = read(text)
    untouched = FormatSpec()
    assert (reading.spec.body, reading.spec.page) == (untouched.body, untouched.page)
    assert reading.not_understood


def test_a_part_we_cannot_style_does_not_block_the_rest():
    reading = read("abstract in single spacing and body in double spacing, Arial 11")
    assert (reading.spec.body.line_spacing, reading.spec.body.font) == (2, "Arial")
    assert reading.not_understood == ["abstract in single spacing"]


@pytest.mark.parametrize("word", ["table ", "single table ", "don't ", "not the ", "spacing ", "1 ", "a"])
def test_crafted_input_cannot_slow_the_server_down(word):
    started = time.perf_counter()
    read((word * 2000)[:2000])
    assert time.perf_counter() - started < 0.5
