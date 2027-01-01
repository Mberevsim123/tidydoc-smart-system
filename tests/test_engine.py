import io
import re

import pytest
from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn

from app.engine.integrity import Ledger, TextChangedError, verify
from app.engine.layout import to_roman
from app.engine.pipeline import MAX_BLOCKS, DocumentTooLong
from app.spec.models import FormatSpec

from .samples import AI_PASTE, LOREM, messy_project

PROJECT = ("Times New Roman 12, double spacing, justified. Headings bold 14, chapter titles centred in capital "
           "letters. 1 inch margins. Number the pages at the bottom with roman numerals for preliminary pages. "
           "Add a table of contents, list of tables and list of figures. Full borders on tables.")  # fmt: skip


def to_bytes(document):
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


@pytest.fixture(scope="module")
def project(tidy):
    return tidy(messy_project(), PROJECT)


def test_structure_is_recognised(project):
    assert project.style_of("CHAPTER TWO") == "Heading 1"
    assert project.style_of("LITERATURE REVIEW") == "Heading 1"
    assert project.style_of("3.1 Background") == "Heading 2"
    assert project.style_of("3.2.1 Details") == "Heading 3"
    assert project.style_of("DESIGN OF A SALES") == "TidyDoc Cover"
    assert project.style_of("Table 1.1: Daily") == "Table Caption"
    assert project.style_of("Figure 1.1: How") == "Figure Caption"
    assert project.style_of("Bello, K.") == "TidyDoc Reference"
    assert project.style_of("Important: Table 1.1 shows") == "TidyDoc Body"


def test_requested_look_is_applied(project):
    body, h1 = project.doc.styles["TidyDoc Body"], project.doc.styles["Heading 1"]
    assert (body.font.name, body.font.size.pt, body.paragraph_format.line_spacing) == (
        "Times New Roman",
        12,
        2,
    )
    assert h1.font.bold and h1.font.all_caps and h1.font.size.pt == 14
    assert round(project.doc.sections[0].left_margin.cm, 2) == 2.54
    leftovers = project.doc.element.body.xpath(".//w:rPr/w:sz | .//w:rPr/w:color | .//w:p/w:r/w:rPr/w:rFonts")
    assert leftovers == []


@pytest.mark.parametrize("title", ["TABLE OF CONTENTS", "LIST OF TABLES", "LIST OF FIGURES"])
def test_every_contents_entry_points_to_the_right_page(project, title):
    entries = project.contents(title)
    assert len(entries) == {"TABLE OF CONTENTS": 28}.get(title, 5)
    offset = next(i for i, p in enumerate(project.pages) if "1.1 Background" in p and "...." not in p)
    for text, number in entries:
        index = (
            offset + int(number) - 1
            if number.isdigit()
            else [to_roman(i + 1) for i in range(20)].index(number)
        )
        assert re.sub(r"\s", "", text).lower() in re.sub(r"\s", "", project.pages[index]).lower()


def test_stale_contents_list_is_replaced(project):
    text = "\n".join(project.pages)
    assert text.count("TABLE OF CONTENTS") == 1 and "........ 9\nCHAPTER" not in text


def test_page_numbers_restart_and_cover_is_clean(project):
    last = [p.strip().splitlines()[-1].strip() for p in project.pages]
    assert last[0] == "DECEMBER, 2026"
    assert last[1:7] == ["ii", "iii", "iv", "v", "vi", "1"]


def test_wide_pictures_are_shrunk_to_fit(project):
    section = project.doc.sections[-1]
    room = section.page_width - section.left_margin - section.right_margin
    assert all(s.width <= room for s in project.doc.inline_shapes)


def test_formatting_twice_changes_nothing(project, tidy):
    again = tidy(project.result.docx, PROJECT)
    assert again.pages == project.pages


def test_ai_paste_is_cleaned(tidy):
    r = tidy(AI_PASTE, "Arial 11, page numbers bottom centre")
    text = "\n".join(p.text for p in r.doc.paragraphs)
    assert not re.search(r"\*\*|^#|`|^---|^\|", text, flags=re.M)
    assert "2 * 3 * 4 = 24" in text and "snake_case_names" in text and "https://example.com/r" in text
    assert r.doc.tables[0].cell(1, 2).text == "12%"
    bold = [run.text for p in r.doc.paragraphs for run in p.runs if run.bold]
    assert "changed" in bold and "Speed:" in bold
    assert r.style_of("The Impact") == "Title" and r.style_of("2.1 Limits") == "Heading 2"


def test_plain_chat_text_without_any_marks(tidy):
    r = tidy(f"Benefits of Solar Power\n{LOREM}\n\nLower bills\n{LOREM}\n\nCleaner air\n{LOREM}")
    assert r.report.headings >= 2


def test_sentences_are_not_mistaken_for_headings(tidy):
    r = tidy("CHAPTER ONE: INTRODUCTION\n\n"
             "Chapter two reviews the literature on trade.\n\n"
             "Table 4.1 shows that sales went up.\n\n"
             "2.5 million people use mobile money in the state\n\n" + LOREM)  # fmt: skip
    for start in ("Chapter two", "Table 4.1", "2.5 million"):
        assert r.style_of(start) == "TidyDoc Body"


def test_typed_contents_without_page_numbers_does_not_swallow_headings(tidy):
    r = tidy("Table of Contents\nChapter 1\nChapter 2\n\nChapter 1\n\n" + LOREM + "\n\nChapter 2\n\n" + LOREM,
             "add a table of contents and page numbers")  # fmt: skip
    assert [e[0] for e in r.contents()] == ["Chapter 1", "Chapter 2"]


def test_empty_contents_page_before_chapter_one(tidy):
    r = tidy("Table of Contents\n\nCHAPTER 1\n\n" + LOREM, "add a table of contents")
    assert r.style_of("CHAPTER 1") == "Heading 1"


def test_word_generated_contents_field_is_replaced(tidy):
    d = Document()
    xml = (f'<w:p {nsdecls("w")}><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> TOC \\o "1-3" '
           '</w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>Old entry 77</w:t></w:r></w:p>')  # fmt: skip
    d.element.body.insert(0, parse_xml(xml))
    d.element.body.insert(1, parse_xml(f'<w:p {nsdecls("w")}><w:r><w:t>Old two 78</w:t></w:r>'
                                       '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>'))  # fmt: skip
    d.add_heading("First", 1)
    d.add_paragraph(LOREM)
    r = tidy(to_bytes(d), "page numbers")
    joined = "\n".join(r.pages)
    assert "Old entry" not in joined and [e[0] for e in r.contents()] == ["First"]


def test_header_text_survives_and_old_numbers_go(tidy):
    d = Document()
    d.sections[0].header.paragraphs[0].text = "Celdon Annual Report"
    d.sections[0].footer.paragraphs[0]._p.append(
        parse_xml(f'<w:fldSimple {nsdecls("w")} w:instr=" PAGE "><w:r><w:t>1</w:t></w:r></w:fldSimple>'))  # fmt: skip
    d.add_heading("Summary", 1)
    d.add_paragraph(LOREM)
    r = tidy(to_bytes(d), "page numbers at the top right")
    assert "Celdon Annual Report" in r.pages[0]
    assert not r.doc.sections[0].footer._element.xpath(".//w:fldSimple")


def test_landscape_section_is_respected(tidy):
    d = Document()
    d.add_paragraph(LOREM)
    section = d.add_section(WD_SECTION.NEW_PAGE)
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = section.page_height, section.page_width
    d.add_paragraph(LOREM)
    r = tidy(to_bytes(d), "Arial 12, page numbers")
    assert [s.orientation for s in r.doc.sections] == [WD_ORIENT.PORTRAIT, WD_ORIENT.LANDSCAPE]


def test_unusual_content_is_preserved(tidy):
    """Tracked changes, hyperlinks, text boxes, nested tables and symbols all keep their text."""
    d = Document()
    w = nsdecls("w")
    for xml in (
        f'<w:p {w}><w:r><w:t>Kept </w:t></w:r><w:ins w:id="9" w:author="a"><w:r><w:t>inserted words</w:t></w:r></w:ins></w:p>',
        f'<w:p {w}><w:hyperlink w:anchor="x"><w:r><w:rPr><w:sz w:val="40"/></w:rPr><w:t>linked words</w:t></w:r></w:hyperlink></w:p>',
        f'<w:p {w}><w:r><w:rPr><w:rFonts w:ascii="Symbol" w:hAnsi="Symbol"/></w:rPr><w:t>a</w:t></w:r></w:p>',
    ):
        d.element.body.insert(0, parse_xml(xml))
    outer = d.add_table(1, 1)
    outer.cell(0, 0).add_table(1, 1).cell(0, 0).text = "nested words"
    r = tidy(to_bytes(d), "Arial 12")
    body = "".join(t.text or "" for t in r.doc.element.body.iter(qn("w:t")))
    for words in ("inserted words", "linked words", "nested words"):
        assert words in body
    assert r.doc.element.body.xpath('.//w:rFonts[@w:ascii="Symbol"]')
    assert any("tracked changes" in x for x in r.report.warnings)


@pytest.mark.parametrize("content", ["", "one word", "\n\n\n", "```\ncode only\n```", "| a | b |", "###"])
def test_tiny_or_odd_input_does_not_crash(tidy, content):
    assert tidy(content, PROJECT).report.pages >= 1


def test_non_latin_text_survives(tidy):
    text = "Ẹ kú ọdún tuntun. Ụbọchị ọma. Ɗan kasuwa. 你好 مرحبا"
    assert tidy(text).doc.paragraphs[0].text == text


def test_warnings_explain_what_was_missing(tidy):
    r = tidy(LOREM, "add list of tables, roman numerals for preliminary pages")
    assert any("table captions" in x for x in r.report.warnings)
    assert any("preliminary" in x for x in r.report.warnings)


def test_fonts_we_cannot_measure_come_with_a_warning(tidy):
    text = "# One\n\n" + LOREM
    assert any(
        "Update Field" in w for w in tidy(text, "Georgia 12, page numbers, table of contents").report.warnings
    )
    assert not tidy(text, "Arial 12, page numbers, table of contents").report.warnings


def test_integrity_check_catches_lost_added_and_reordered_words():
    verify(["a", "b", "x"], ["a", "b"], ledger := _ledger("x"))
    for after in (["a"], ["a", "b", "c"], ["b", "a"]):
        with pytest.raises(TextChangedError):
            verify(["a", "b"], after, Ledger())
    assert ledger.removed["x"] == 1  # verification does not use the ledger up


def _ledger(text):
    ledger = Ledger()
    ledger.record(text)
    return ledger


def test_roman_numerals():
    assert [to_roman(n) for n in (1, 4, 9, 14, 40)] == ["i", "iv", "ix", "xiv", "xl"]


def test_bold_after_a_typed_number_still_lines_up(tidy):
    result = tidy("1. **Automate** attendance\n2. Reduce fraud\n3. Produce reports")
    items = [p for p in result.doc.paragraphs if p.text[:1].isdigit()]
    assert [p.text for p in items] == ["1.\tAutomate attendance", "2.\tReduce fraud", "3.\tProduce reports"]
    assert any(r.bold and r.text == "Automate" for r in items[0].runs)


def test_chatbot_talk_and_raw_formulas_are_pointed_out_but_kept(tidy):
    talk = "Certainly! Here is your project write-up:"
    result = tidy(f"{talk}\n\n# Energy\n\n{LOREM}\n\nThe formula is $E = mc^2$ here.\n\n{LOREM}")
    assert any(talk[:20] in w for w in result.report.warnings)
    assert any("Equation" in w for w in result.report.warnings)
    assert talk in [p.text for p in result.doc.paragraphs]  # only the author may delete words


def test_ordinary_openings_are_not_called_chatbot_talk(tidy):
    result = tidy(f"Sure-fire methods were tested at a price of $5 to $10.\n\n{LOREM}")
    assert result.report.warnings == [
        w for w in result.report.warnings if "chatbot" not in w and "formula" not in w
    ]


@pytest.mark.parametrize(
    ("typed", "expected"),
    [("The **class**es are here", "The classes are here"), ("**Note**that H**2**O", "NotethatH2O"),
     ("the `class`es and it`s", "the classes and it`s")],
)  # fmt: skip
def test_symbols_inside_words_do_not_block_the_document(tidy, typed, expected):
    text = " ".join(p.text for p in tidy(typed).doc.paragraphs)
    assert expected.replace(" ", "") in text.replace(" ", "")


def test_words_may_only_be_joined_where_a_symbol_stood():
    with pytest.raises(TextChangedError):
        verify(["the", "class", "es"], ["the", "classes"], Ledger())
    verify(["the", "class", "es"], ["the", "classes"], Ledger(joins=1))
    with pytest.raises(TextChangedError):
        verify(["the", "class", "es"], ["the", "class"], Ledger(joins=1))


def test_endless_documents_are_refused_quickly(engine):
    with pytest.raises(DocumentTooLong):
        engine.format(b"word\n\n" * (MAX_BLOCKS + 1), ".txt", FormatSpec())
