import random
import time
from datetime import date, datetime
from decimal import Decimal

import pytest
from email_validator import validate_email

from app.core.errors import AppError
from app.data.engine.kinds import KINDS, EmailKind, Kind, PhoneKind
from app.data.engine.reader import EMPTY_ROW, TITLE_ROW, list_sheets, read_table
from app.data.engine.schema import detect_schema
from app.data.engine.table import MAX_COLUMNS, UnreadableTable
from app.data.engine.values import is_empty, read_amount, read_date, read_shorthand, squeeze
from app.data.validation import check_data_upload

from .messy import csv_bytes, customers, rezip, workbook


def column(table, name):
    return table.by_name(name).tolist()


# ---- nothing is damaged on the way in ---------------------------------------------------------------------


def test_csv_values_survive_exactly():
    table = read_table(csv_bytes("ID,Account,Code,Note", "007,0123456789,NA,  two  spaces ",
                                 "008,12345678901234567890,1e5,\"a, \"\"b\"\"\nc\""), ".csv")  # fmt: skip
    assert column(table, "ID") == ["007", "008"]
    assert column(table, "Account") == ["0123456789", "12345678901234567890"]
    assert column(table, "Code") == ["NA", "1e5"]
    assert column(table, "Note") == ["  two  spaces ", 'a, "b"\nc']


def test_excel_values_become_faithful_text():
    def formats(_, sheet):
        sheet["A2"].number_format = "00000000000"

    table = read_table(workbook(
        ["Phone", "Price", "When", "Moment", "Flag", "Big", "Text"],
        [8031234567, 0.1, date(2026, 4, 3), datetime(2026, 4, 3, 14, 30), True, 1234567890123456789, "0803"],
        [8031234567, 5000.0, date(2026, 4, 13), None, False, 12, " x "], change=formats), ".xlsx")  # fmt: skip
    assert table.frame.to_numpy().tolist() == [
        [
            "08031234567",
            "0.1",
            "2026-04-03",
            "2026-04-03 14:30:00",
            "TRUE",
            "1234567890123457000",
            "0803",
        ],  # Excel itself keeps 15 digits only
        ["8031234567", "5000", "2026-04-13", "", "FALSE", "12", " x "],
    ]
    assert table.notes.long_numbers == 1


@pytest.mark.parametrize("delimiter", [",", ";", "\t", "|"])
def test_delimiters_are_recognised(delimiter):
    rows = [["Name", "Town"], ["Amina", "Jos"], ["Bola", "Ife; Ilesa" if delimiter != ";" else "Ife"]]
    assert read_table(csv_bytes(*(delimiter.join(r) for r in rows)), ".csv").frame.shape == (2, 2)


@pytest.mark.parametrize(("encoding", "guessed"), [("utf-8", False), ("utf-8-sig", False), ("utf-16", False),
                                                   ("cp1252", True)])  # fmt: skip
def test_encodings(encoding, guessed):
    content = csv_bytes("Name,City", *["José,Café Zoé", "Renée,São Tomé"] * 20, encoding=encoding)
    table = read_table(content, ".csv")
    assert column(table, "Name")[:2] == ["José", "Renée"] and table.notes.encoding_guessed == guessed


def test_naira_sign_and_names_with_marks_survive():
    table = read_table(csv_bytes("Name,Amount", "Ṣọlá Ọ̀ṣun,₦5000"), ".csv")
    assert table.frame.iloc[0].tolist() == ["Ṣọlá Ọ̀ṣun", "₦5000"]


# ---- finding the table -----------------------------------------------------------------------------------------


def test_titles_blank_rows_and_odd_headers():
    content = csv_bytes("ADAMU STORES LTD", "Sales for March", "", "Item,Qty,,Qty,", "Rice,5,x,6,", ",,,,", "Beans,2,,3,",
                        ",,,,")  # fmt: skip
    table = read_table(content, ".csv")
    assert table.names() == ["Item", "Qty", "Column 3", "Qty (2)"]
    assert [(s.number, s.reason) for s in table.skipped] == [(1, TITLE_ROW), (2, TITLE_ROW), (3, EMPTY_ROW),
                                                             (6, EMPTY_ROW)]  # fmt: skip
    assert table.source_rows.tolist() == [5, 7] and table.frame.index.tolist() == [0, 1]
    table = read_table(csv_bytes("Item,,Qty", "Rice,,5"), ".csv")
    assert table.names() == ["Item", "Qty"] and table.notes.empty_columns == 1


def test_every_row_of_the_file_is_accounted_for():
    lines = ["My list", "", "Name,Phone", *["Amina,0803", "", "Bola,0805"] * 10]
    table = read_table(csv_bytes(*lines), ".csv")
    numbers = table.source_rows.tolist() + [s.number for s in table.skipped]
    assert sorted(numbers + [3]) == list(range(1, len(lines) + 1))  # 3 is the header


def test_a_file_without_header_loses_no_row():
    content = csv_bytes("1,Amina,08031234567", "2,Bola,08051234567")
    table = read_table(content, ".csv")
    assert not table.notes.has_header and len(table.frame) == 2 and table.names()[0] == "Column 1"
    words = csv_bytes("Amina,Jos", "Bola,Ife")
    assert (
        len(read_table(words, ".csv").frame) == 1
    )  # looks like a header, so the user can say that it is not
    assert len(read_table(words, ".csv", has_header=False).frame) == 2
    assert len(read_table(content, ".csv", has_header=True).frame) == 1


def test_uneven_rows_keep_their_extra_values():
    table = read_table(csv_bytes("A,B", "1,2,3", "4"), ".csv")
    assert (
        table.frame.to_numpy().tolist() == [["1", "2", "3"], ["4", "", ""]] and table.notes.uneven_rows == 1
    )


def test_sheets_formulas_and_merged_cells_are_reported():
    def change(book, sheet):
        sheet["C2"] = "=A2*2"
        sheet.merge_cells("A5:B5")
        book.create_sheet("Second").append(["Town"])
        book["Second"].append(["Jos"])
        book.create_sheet("Secret").sheet_state = "hidden"

    content = workbook(["Qty", "Price", "Total"], [1, 2], [3, 4], title="First", change=change)
    assert [(s.name, s.hidden) for s in list_sheets(content, ".xlsx")] == [("First", False), ("Second", False),
                                                                          ("Secret", True)]  # fmt: skip
    notes = read_table(content, ".xlsx").notes
    assert (notes.formulas, notes.formulas_without_value, notes.merged_ranges) == (1, 1, 1)
    assert column(read_table(content, ".xlsx", sheet="Second"), "Town") == ["Jos"]
    with pytest.raises(UnreadableTable, match="not in the workbook"):
        read_table(content, ".xlsx", sheet="Nope")


def test_rows_far_down_a_sheet_are_found():
    def change(_, sheet):
        sheet["A90000"] = "last"

    table = read_table(workbook(["Name"], ["first"], change=change), ".xlsx")
    assert column(table, "Name") == ["first", "last"] and table.source_rows.tolist() == [2, 90000]


# ---- hostile files ------------------------------------------------------------------------------------------------


GOOD = workbook(["Name"], ["Amina"])


def in_sheet(change):
    return rezip(GOOD, lambda name, data: change(data) if name == "xl/worksheets/sheet1.xml" else data)


DOCTYPE = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a SYSTEM "file:///etc/passwd">]>'


@pytest.mark.parametrize(("content", "extension"), [
    (b"  ", ".csv"), (b"a,b\x00c", ".csv"), (GOOD, ".csv"), (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 99, ".xlsx"),
    (b"not a zip", ".xlsx"), (b"a,b", ".xls"), (GOOD[:-50], ".xlsx"),
    (rezip(GOOD, extra={"xl/vbaProject.bin": b"x"}), ".xlsx"), (rezip(GOOD, extra={"../../x": b"x"}), ".xlsx"),
    (rezip(GOOD, extra={"xl/media/pad.bin": b"\0" * (201 * 1024 * 1024)}), ".xlsx"),
    (in_sheet(lambda d: DOCTYPE + d), ".xlsx"),
    (in_sheet(lambda d: b"\xff\xfe" + (DOCTYPE + d).decode().encode("utf-16-le")), ".xlsx"),
    (in_sheet(lambda d: b"<!--" + b"x" * (1 << 20) + b"-->" + DOCTYPE + d), ".xlsx"),
    (in_sheet(lambda d: d.decode().encode("cp037")), ".xlsx"),
])  # fmt: skip
def test_hostile_or_wrong_files_are_refused(content, extension):
    with pytest.raises(AppError) as caught:
        check_data_upload(content, extension)
    assert type(caught.value) is AppError


def test_good_files_are_accepted():
    check_data_upload(GOOD, ".xlsx")
    check_data_upload("Name\nAmina".encode("utf-16"), ".csv")


@pytest.mark.parametrize("content", [
    csv_bytes("a,b", *["1,2"] * 200_002), csv_bytes(",".join("x" * (MAX_COLUMNS + 1))), csv_bytes("a", "x" * 40_000),
    csv_bytes('a,"never closed', *["1,2"] * 50_000), csv_bytes("", "", ","),
])  # fmt: skip
def test_endless_or_empty_tables_are_refused(content):
    with pytest.raises(UnreadableTable):
        read_table(content, ".csv")


def test_damaged_sheets_are_refused_without_repeating_them():
    for broken in (in_sheet(lambda d: d[:-40]), in_sheet(lambda d: d.replace(b"<row", b"<row r='zz'", 1)),
                   in_sheet(lambda d: b"<x/>"), rezip(GOOD, lambda n, d: b"<x/>" if n == "xl/workbook.xml" else d)):  # fmt: skip
        with pytest.raises(UnreadableTable) as caught:
            read_table(broken, ".xlsx")
        assert "Amina" not in str(caught.value)


@pytest.mark.parametrize("text", [
    "1," * 16_000, "1/" * 16_000, " " * 32_000 + "x", "₦" * 32_000, "a@" * 16_000, "jan " * 8_000, "(" * 32_000,
    "0" * 32_000, "a.b-" * 8_000, "+" + "1 " * 16_000, "\u200b" * 32_000, "A-" * 16_000, "1.1e+" * 6_000,
])  # fmt: skip
def test_crafted_cells_cannot_slow_the_server_down(text):
    started = time.perf_counter()
    table = read_table(
        csv_bytes("Phone,Email,Date,Amount,ID,Note", *[",".join([f'"{text}"'] * 6)] * 3), ".csv"
    )
    from app.data.engine.quality import measure

    measure(table.frame, detect_schema(table))
    assert time.perf_counter() - started < 2


# ---- single values ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("text", "value", "sign"), [
    ("₦5,000", "5000", "₦"), ("5000.00", "5000.00", None), ("NGN 5,000", "5000", "NGN"), ("N250", "250", "N"),
    ("(1,200.50)", "-1200.50", None), ("-₦30", "-30", "₦"), ("0.10", "0.10", None), ("5,000 naira", "5000", "naira"),
    ("12345678901234567890.01", "12345678901234567890.01", None),
])  # fmt: skip
def test_amounts_are_read_exactly(text, value, sign):
    amount = read_amount(text)
    assert amount.value == Decimal(value) and amount.sign == sign


@pytest.mark.parametrize(
    "text", ["5k", "5,00", "1,2345", "12.5.1", "₦", "", "abc", "1e5", "₦5 naira", "5 000", "٥٠٠"]
)
def test_unclear_amounts_are_not_guessed(text):
    assert read_amount(text) is None


def test_shorthand_is_noticed():
    assert [read_shorthand(t) for t in ("5k", "₦2.5m", "3 million", "5000")] == [
        5000,
        2_500_000,
        3_000_000,
        None,
    ]


@pytest.mark.parametrize(("text", "day", "month"), [
    ("03/04/2026", date(2026, 4, 3), date(2026, 3, 4)), ("13/04/2026", date(2026, 4, 13), None),
    ("04/13/2026", None, date(2026, 4, 13)), ("2026-04-03", date(2026, 4, 3), date(2026, 4, 3)),
    ("3rd April 2026", date(2026, 4, 3), date(2026, 4, 3)), ("Apr 3, 2026", date(2026, 4, 3), date(2026, 4, 3)),
    ("31/02/2026", None, None), ("29/02/2024", date(2024, 2, 29), None), ("31 February 2026", None, None),
    ("46115", date(2026, 4, 3), date(2026, 4, 3)), ("3-4-26", date(2026, 4, 3), date(2026, 3, 4)),
    ("5/5/2026", date(2026, 5, 5), date(2026, 5, 5)),
])  # fmt: skip
def test_dates_keep_both_readings(text, day, month):
    reading = read_date(text)
    assert (reading.day_first, reading.month_first) == (day, month)
    assert reading.ambiguous == (day is not None and month is not None and day != month)


@pytest.mark.parametrize("text", ["April 2026", "3 April", "April", "May", "12", "1/2", "hello", "1.2.3.4", "99999",
                                  "marketing 2026"])  # fmt: skip
def test_incomplete_dates_are_never_filled_in(text):
    assert read_date(text) is None


def test_words_that_mean_empty():
    assert all(is_empty(t) for t in ("", "  ", "N/A", "nil", "-", "NULL", "\u200b", "#N/A"))
    assert not any(is_empty(t) for t in ("0", "no", "Nathan", "#REF!"))
    assert squeeze(" a \u00a0 b\u200b ") == "a b"


def test_shortcuts_never_accept_what_the_libraries_refuse():
    pick = random.Random(7)
    accepted = 0
    for _ in range(12_000):
        number = f"{pick.choice(['0', '234', '+234', ''])}{pick.choice('789')}{pick.choice('01')}{pick.randrange(10**8):08}"
        if PhoneKind._PLAIN.fullmatch(number):
            accepted += 1
            assert PhoneKind.parse(number), number
    assert accepted > 9_000
    for _ in range(3_000):
        name = "".join(pick.choice("ab1._-") for _ in range(pick.randint(1, 8)))
        address = f"{name}@{pick.choice(['gmail', 'x-y', 'a1', '-a', 'test'])}.{pick.choice(['com', 'ng', 'com.ng', 'c'])}"
        if EmailKind._PLAIN.fullmatch(address):
            validate_email(address, check_deliverability=False)


@pytest.mark.parametrize(
    "phone", ["09181234567", "09001234567", "0803123456", "080312345678", "12345", "8.03E+09"]
)
def test_numbers_that_cannot_exist_are_invalid(phone):
    assert not KINDS[Kind.PHONE].is_valid(phone)


# ---- what each column holds ---------------------------------------------------------------------------------------------


def test_kinds_of_a_customer_list():
    rows = list(customers(300))
    schema = detect_schema(read_table(workbook(*rows), ".xlsx"))
    assert [c.kind for c in schema.columns] == [Kind.IDENTIFIER, Kind.TEXT, Kind.PHONE, Kind.EMAIL, Kind.STATE,
                                                Kind.DATE, Kind.MONEY]  # fmt: skip
    assert [c.name for c in schema.columns if c.unique] == ["Customer ID"]


@pytest.mark.parametrize(("name", "values", "kind"), [
    ("Mobile", ["8031234567", "08051234567"], Kind.PHONE), ("Contact", ["08031234567", "+2348051234567"], Kind.PHONE),
    ("Account No", ["0123456789", "2012345678"], Kind.IDENTIFIER), ("Matric No", ["NSU/CSC/001", "NSU/CSC/002"], Kind.IDENTIFIER),
    ("Qty", ["5", "12", "-3"], Kind.NUMBER), ("Year", ["2024", "2025"], Kind.NUMBER), ("DOB", ["46115", "46116"], Kind.DATE),
    ("Qty", ["46115", "46116"], Kind.NUMBER), ("Amount", ["5k", "5000"], Kind.MONEY), ("x", ["₦50", "60"], Kind.MONEY),
    ("Notes", ["paid in May", "called"], Kind.TEXT), ("Middle name", ["", "nil"], Kind.EMPTY),
    ("Address", ["12 Main Road", "5 Kano Street"], Kind.TEXT), ("Phone", ["ask her", "at home"], Kind.TEXT),
    ("dateOfBirth", ["46115"], Kind.DATE), ("BVN", ["22123456789", "22123456780"], Kind.IDENTIFIER),
])  # fmt: skip
def test_kind_of_one_column(name, values, kind):
    table = read_table(csv_bytes(f"{name},Other", *(f"{v},x" for v in values)), ".csv", has_header=True)
    assert detect_schema(table).columns[0].kind == kind
