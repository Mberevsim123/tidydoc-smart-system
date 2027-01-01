import io
import json
import random
import re
import time
import zipfile

import pytest
from docx import Document
from docx.enum.text import WD_COLOR_INDEX
from PIL import Image

from app.letters.engine.arranger import arrange
from app.letters.engine.composer import LetterComposer, WordsChanged, _check_words, matching_close, words
from app.letters.engine.letterhead import BadLetterhead, Letterhead, clean_logo, open_letterhead
from app.letters.engine.template import LetterTemplate, Look, templates

FULL = {
    "sender_address": "12 Ahmadu Bello Way\nJos\nPlateau State", "date": "5 March 2027",
    "recipient": "The Manager\nABC Limited\n3 Broad Street\nLagos", "salutation": "Dear Sir/Madam,",
    "subject": "Request for a statement of account", "body": "I write to ask for my statement.\n\nThank you for your help.",
    "name": "Amina Bello", "position": "Trader", "contact": "08031234567", "to": "All staff", "from": "The Director",
    "our_ref": "ABC/1", "your_ref": "X/2", "reference": "M/7", "copies": "The Auditor", "enclosures": "Receipt",
}  # fmt: skip


def compose(key="formal", head=None, look=None, **fields):
    template = templates()[key]
    look = template.look.model_copy(update=look or {})
    letter = LetterComposer().compose(template, fields, look, head)
    return letter, Document(io.BytesIO(letter.docx))


def full(key, **changes):
    return {f.key: FULL.get(f.key, "") for f in templates()[key].fields} | changes


def lines(document):
    return [p.text for p in document.paragraphs if p.text]


def picture(size=(300, 200), form="PNG", colour="navy"):
    target = io.BytesIO()
    Image.new("RGB", size, colour).save(target, form)
    return target.getvalue()


# ---- the five types ------------------------------------------------------------------------------------


def test_the_five_types_are_there():
    assert list(templates()) == ["formal", "informal", "application", "memo", "letterhead"]


def test_a_formal_letter_follows_the_nigerian_order():
    letter, document = compose(**full("formal"))
    assert lines(document) == [
        "12 Ahmadu Bello Way", "Jos", "Plateau State", "5 March 2027", "The Manager", "ABC Limited", "3 Broad Street",
        "Lagos", "Dear Sir/Madam,", "Request for a statement of account", "I write to ask for my statement.",
        "Thank you for your help.", "Yours faithfully,", "Amina Bello", "Trader", "Copies to: The Auditor", "Enclosed: Receipt",
    ]  # fmt: skip
    by_text = {p.text: p for p in document.paragraphs}
    half = document.sections[0].page_width / 4
    assert (
        by_text["Jos"].paragraph_format.left_indent > half
        and by_text["Yours faithfully,"].paragraph_format.left_indent > half
    )
    assert by_text["ABC Limited"].paragraph_format.left_indent == 0
    subject = by_text["Request for a statement of account"].runs[0]
    assert (
        subject.bold and subject.font.all_caps and letter.blanks == [] and letter.close == "Yours faithfully,"
    )


@pytest.mark.parametrize("key", list(templates()))
def test_every_type_holds_all_words_and_no_blank(key):
    letter, document = compose(key, **full(key))
    assert letter.blanks == [] and "[" not in " ".join(lines(document))


@pytest.mark.parametrize("key", list(templates()))
def test_missing_details_become_marked_blanks_and_nothing_is_invented(key):
    template = templates()[key]
    letter, document = compose(key)
    required = {f.label for f in template.fields if f.required} | {
        f.label for f in template.fields if f.key == "close"
    }
    assert set(letter.blanks) == required
    runs = [r for p in document.element.body.iter() if p.tag.endswith("}r") for r in [p]]
    marked = [
        r
        for p in _all_paragraphs(document)
        for r in p.runs
        if r.font.highlight_color == WD_COLOR_INDEX.YELLOW
    ]
    assert {r.text.strip("[]") for r in marked} == required and runs
    rest = " ".join(
        r.text
        for p in _all_paragraphs(document)
        for r in p.runs
        if r not in marked and not r.font.highlight_color
    )
    fixed = {"INTERNAL", "MEMORANDUM", "To", "From", "Date", "Subject"}
    assert set(words(rest)) <= fixed


def _all_paragraphs(document):
    yield from document.paragraphs
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                yield from cell.paragraphs


def test_a_memo():
    _, document = compose("memo", **full("memo", copies=""))
    rows = [[c.text for c in row.cells] for row in document.tables[0].rows]
    assert rows == [["To:", "All staff"], ["From:", "The Director"], ["Date:", "5 March 2027"], ["Ref:", "M/7"],
                    ["Subject:", FULL["subject"]]]  # fmt: skip
    assert lines(document)[0] == "INTERNAL MEMORANDUM"
    narrow, wide = (column.width for column in document.tables[0].columns)
    assert wide > 3 * narrow  # Word and LibreOffice place the values by these widths


def test_the_user_can_change_the_conventions():
    look = {"sender_side": "left", "close_side": "left", "subject_capitals": False, "font": "Arial", "size": 11,
            "paragraphs": "indented"}  # fmt: skip
    _, document = compose(**full("formal", close="Best regards,"), look=look)
    assert "Best regards," in lines(document) and "Yours faithfully," not in lines(document)
    assert all(not p.paragraph_format.left_indent for p in document.paragraphs)
    assert {r.font.name for p in document.paragraphs for r in p.runs} == {"Arial"}
    first = next(p for p in document.paragraphs if p.text.startswith("I write"))
    assert first.paragraph_format.first_line_indent > 0


@pytest.mark.parametrize(("salutation", "close"), [
    ("Dear Sir,", "Yours faithfully,"), ("Dear Sir/Madam", "Yours faithfully,"), ("DEAR SIR OR MADAM:", "Yours faithfully,"),
    ("Dear Ma'am,", "Yours faithfully,"), ("Dear Mr Okafor,", "Yours sincerely,"), ("Dear Sir James,", "Yours sincerely,"),
    ("Dear Amina,", "Yours sincerely,"), ("", ""),
])  # fmt: skip
def test_the_close_matches_the_greeting(salutation, close):
    assert matching_close(salutation) == close


def test_a_new_type_is_only_data():
    data = json.loads(json.dumps({
        "key": "notice", "order": 9, "title": "Notice", "about": "", "letterhead": "none",
        "fields": [{"key": "headline", "label": "Headline", "required": True}, {"key": "body", "label": "Text"}],
        "layout": [{"kind": "heading", "words": "PUBLIC NOTICE"}, {"kind": "text", "field": "headline", "bold": True},
                   {"kind": "body"}],
    }))  # fmt: skip
    template = LetterTemplate.model_validate(data)
    made = LetterComposer().compose(template, {"headline": "Water", "body": "No water today."}, template.look)
    assert lines(Document(io.BytesIO(made.docx))) == ["PUBLIC NOTICE", "Water", "No water today."]
    data["layout"].pop(1)
    with pytest.raises(ValueError, match="headline"):
        LetterTemplate.model_validate(data)


def test_lists_bold_and_line_breaks_in_the_message():
    body = "Please send:\n- the **signed** form\n2) two pictures\n\nAddress:\n5 Main Road\nJos"
    _, document = compose(**full("formal", body=body))
    text = lines(document)
    assert "•\tthe signed form" in text and "2)\ttwo pictures" in text and "5 Main Road" in text
    assert any(r.bold and r.text == "signed" for p in document.paragraphs for r in p.runs)


def test_lost_words_stop_the_letter():
    with pytest.raises(WordsChanged):
        _check_words(Document(), templates()["formal"], {"body": "something"})


def test_odd_characters_do_no_harm():
    body = "Zero\x00 width\u200b, bell\x07, ₦5,000, é, 你好, مرحبا, 🙂 <w:p/> & ]]>"
    _, document = compose(**full("formal", body=body))
    assert any("₦5,000, é, 你好, مرحبا, 🙂 <w:p/> & ]]>" in line for line in lines(document))


# ---- sorting pasted text -----------------------------------------------------------------------------------


PASTED = """12 Ahmadu Bello Way,
Jos, Plateau State.

5th March, 2027

The Manager,
ABC Limited,
Lagos.

Dear Sir,

**RE: REQUEST FOR A STATEMENT**

I write to ask for my statement.

Thank you.

It is urgent.

Yours faithfully,

Amina Bello
Trader
cc: The Auditor"""


def test_a_pasted_letter_is_sorted():
    assert arrange(PASTED, templates()["formal"]) == {
        "sender_address": "12 Ahmadu Bello Way,\nJos, Plateau State.", "date": "5th March, 2027",
        "recipient": "The Manager,\nABC Limited,\nLagos.", "salutation": "Dear Sir,", "subject": "REQUEST FOR A STATEMENT",
        "body": "I write to ask for my statement.\n\nThank you.\n\nIt is urgent.", "close": "Yours faithfully,",
        "name": "Amina Bello", "position": "Trader", "copies": "The Auditor",
    }  # fmt: skip


def test_a_pasted_memo_is_sorted():
    text = "MEMORANDUM\nTO: All staff\nFROM: The Director\nDATE: 5/3/2027\nREF: M/7\nSUBJECT: New hours\n\nWe open at 8.\n\nTo: be clear"
    assert arrange(text, templates()["memo"]) == {"to": "All staff", "from": "The Director", "date": "5/3/2027", "reference": "M/7",
                                                  "subject": "New hours", "body": "We open at 8.\n\nTo: be clear"}  # fmt: skip


def test_plain_words_stay_the_message():
    text = "I need leave from Monday.\nMy brother is getting married."
    assert arrange(text, templates()["formal"]) == {"body": text}


@pytest.mark.parametrize("key", list(templates()))
@pytest.mark.parametrize("seed", range(30))
def test_sorting_never_loses_or_invents_a_word(key, seed):
    pick = random.Random(seed)
    pool = [*PASTED.split("\n"), "", "", "Dear Mr Okafor,", "Ref: 12/B", "Regards", "hello there", "3/4/2026", "TO: Bola", "- a list",
            "MEMO", "Thanks", "From: me", "NOTICE OF MEETING", "Enclosed: two forms", "The Registrar"]  # fmt: skip
    text = "\n".join(pick.choice(pool) for _ in range(pick.randrange(1, 30)))
    labels = re.compile(r"(?im)^\W*(?:date|to|from|your ref|our ref|ref|cc|enclosed|re|subject) ?:")
    sorted_words = words("\n".join(arrange(text, templates()[key]).values()))
    missing = words(text) - sorted_words
    allowed = words(" ".join(labels.findall(text)))
    if key == "memo":
        allowed += words(" ".join(line for line in text.split("\n") if line == "MEMO"))
    assert not missing - allowed and not sorted_words - words(text)


def test_hostile_text_is_sorted_quickly():
    began = time.process_time()  # our own work only, however busy the computer is
    for text in ("dear " * 20_000, "\n" * 100_000, "Dear x\n" * 20_000, "yours " * 20_000, "1 " * 50_000, "date:" * 20_000,
                 "**" * 50_000, "a" * 100_000 + "\nDear Sir\n" + "regards\n" * 9000):  # fmt: skip
        arrange(text, templates()["formal"])
        compose(**full("formal", body="\n".join(text[:50_000].split("\n")[:1_500])))
    assert time.process_time() - began < 30


# ---- letterheads ------------------------------------------------------------------------------------------------


HEAD = Letterhead("Bello Stores Ltd", "4 Market Road\nJos", "0803 123 4567", "info@example.com", "AA2200")


def header_text(document):
    header = document.sections[0].first_page_header
    return " ".join(t.text for t in header._element.iter() if t.tag.endswith("}t") and t.text)


@pytest.mark.parametrize("logo", [None, clean_logo(picture()), clean_logo(picture((900, 100), "JPEG"))])
def test_a_letterhead_from_details(logo):
    head = Letterhead(HEAD.name, HEAD.address, HEAD.phone, HEAD.email, HEAD.colour, logo)
    _, document = compose("letterhead", head, **full("letterhead"))
    for words_ in ("Bello Stores Ltd", "4 Market Road", "0803 123 4567", "info@example.com"):
        assert words_ in header_text(document)
    assert document.sections[0].different_first_page_header_footer
    assert len(
        [
            p
            for p in zipfile.ZipFile(io.BytesIO(compose("letterhead", head)[0].docx)).namelist()
            if "media" in p
        ]
    ) == bool(logo)


def test_on_a_letterhead_the_own_address_is_left_out():
    _, document = compose("formal", HEAD, **full("formal"))
    assert "12 Ahmadu Bello Way" not in lines(document) and lines(document)[0] == "5 March 2027"


def own_word_file(header="Bello Stores Ltd", footer="RC 12345", body="A secret old letter"):
    document = Document()
    document.core_properties.author = "Old Author"
    section = document.sections[0]
    section.header.paragraphs[0].text = header
    section.footer.paragraphs[0].text = footer
    document.add_paragraph(body)
    document.add_picture(io.BytesIO(picture()))
    document.add_section()
    document.add_paragraph("More secrets")
    target = io.BytesIO()
    document.save(target)
    return target.getvalue()


def test_an_uploaded_word_letterhead_keeps_header_and_footer_only():
    letter, document = compose("letterhead", Letterhead(word_file=own_word_file()), **full("letterhead"))
    section = document.sections[0]
    assert (
        section.header.paragraphs[0].text == "Bello Stores Ltd"
        and section.footer.paragraphs[0].text == "RC 12345"
    )
    assert len(document.sections) == 1 and lines(document)[0] == "Our ref: ABC/1"
    package = zipfile.ZipFile(io.BytesIO(letter.docx))
    everything = b"".join(package.read(n) for n in package.namelist())
    for old in (b"secret", b"Old Author"):
        assert old not in everything
    assert not [n for n in package.namelist() if "media" in n or "thumbnail" in n]


def test_a_word_file_without_header_is_explained():
    with pytest.raises(BadLetterhead, match="no header"):
        open_letterhead(own_word_file("", ""))
    with pytest.raises(BadLetterhead):
        open_letterhead(b"nothing")


def test_logos_are_written_again():
    source = Image.new("RGB", (3000, 1500), "red")
    target = io.BytesIO()
    source.save(target, "JPEG", comment=b"hidden words")
    made = clean_logo(target.getvalue() + b"<script>")
    assert (
        b"hidden" not in made and b"script" not in made and Image.open(io.BytesIO(made)).size == (1000, 500)
    )
    for bad in (b"", b"GIF89a", b"<svg/>", picture()[:60]):
        with pytest.raises(BadLetterhead):
            clean_logo(bad)


def test_looks_are_limited():
    for bad in ({"size": 200}, {"font": "Comic Sans"}, {"spacing": 9}, {"colour": "x"}):
        with pytest.raises(ValueError):
            Look.model_validate(bad)
