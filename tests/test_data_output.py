import csv
import io
import json

import pytest
from openpyxl import load_workbook

from app.data.engine.profiles import PROFILES
from app.data.engine.reader import read_table
from app.data.engine.schema import detect_schema
from app.data.engine.session import CleaningSession, Decision
from app.data.engine.table import Table
from app.data.engine.training import describe, prepare
from app.data.engine.writer import Report, defuse, write_csv

from .messy import customers
from .test_data_cleaning import one_column, result, to_csv
from .test_data_profiles import BANK, statement
from .test_data_profiles import start as start_profile


def begin(rows, extension=".csv"):
    table = read_table(rows, extension)
    return table, CleaningSession(table, detect_schema(table))


def read_csv(content):
    return list(csv.reader(io.StringIO(content.decode("utf-8-sig"), newline="")))


# ---- formulas ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "=1+1", "=cmd|' /C calc'!A0", "+cmd|' /C calc'!A0", "-2+3+cmd|' /C calc'!A0", "@SUM(A1)", "\t=1+1", "\r=1+1",
    "+234 HYPERLINK", "=HYPERLINK(\"http://x\")", "-x", "+1+1+A1", "＝1+1",
])  # fmt: skip
def test_cells_that_would_run_are_defused(text):
    assert defuse(text) == f"'{text}"


@pytest.mark.parametrize(
    "text", ["-500", "-5,000.50", "-₦30", "+50", "+2348031234567", "+234 803 123 4567", "a=b", "", "(5)"]
)
def test_numbers_and_phones_are_not_damaged(text):
    assert defuse(text) == text


def test_no_cell_of_any_sheet_is_a_formula():
    rows = [
        ["=cmd()", "Name", "Note"],
        ["=1+1", "=HYPERLINK(1)", "+1+A1"],
        ["-5", "Bola", "@x"],
        ["7", " =2 ", "é₦"],
    ]
    table, session = begin(to_csv(rows[0], rows[1:]))
    report = Report(table, session, session.run())
    book = load_workbook(io.BytesIO(report.workbook()))
    assert book.sheetnames == ["Clean data", "Changes", "Still open"]
    for sheet in book:
        assert all(cell.data_type != "f" for row in sheet.iter_rows() for cell in row)
    assert [c.value for c in book["Clean data"][2]] == ["=1+1", "=HYPERLINK(1)", "+1+A1"]
    for lines in (report.data(), report.changes(), report.open_problems()):
        for row in read_csv(write_csv(lines))[1:]:
            assert not any(cell.startswith(("=", "@", "+1+")) for cell in row)


def test_excel_gets_real_numbers_and_dates_but_codes_stay_text():
    header = ["Account No", "Phone", "Amount", "Date", "Long Amount"]
    table, session = begin(to_csv(header, [["0012345678", "08031234567", "-1500.50", "2026-04-03", "1234567890123456789"],
                                           ["0012345679", "08031234568", "70", "2026-04-04", "5"]]))  # fmt: skip
    row = load_workbook(io.BytesIO(Report(table, session, session.run()).workbook()))["Clean data"][2]
    assert [c.data_type for c in row] == ["s", "s", "n", "d", "s"]
    assert row[0].value == "0012345678" and row[2].value == -1500.5 and row[4].value == "1234567890123456789"


@pytest.mark.parametrize("seed", range(3))
def test_the_downloaded_files_have_nothing_left_to_fix(seed):
    table, session = begin(to_csv(*(lambda h, *r: (h, r))(*customers(40, seed))))
    report = Report(table, session, session.run())
    for content, extension in ((report.workbook(), ".xlsx"), (write_csv(report.data()), ".csv")):
        again, second = begin(content, extension)
        assert again.names() == table.names() and len(again.frame) == len(session.current)
        assert second.run().fixed == []


def test_the_log_names_every_row_and_reason():
    content = b"Sales of May,,\r\n,,\r\nName,,Name\r\n Amina ,x,y\r\nBola,x,z\r\n"
    table, session = begin(content)
    changes = list(Report(table, session, session.run()).changes())[1:]
    assert changes[0][:4] == ["", "Column 2", "", "Column 2"] and changes[1][1:4] == [
        "Name (2)",
        "Name",
        "Name (2)",
    ]
    assert [(c[0], c[4]) for c in changes[2:4]] == [
        (1, "Row left out: title above the table"),
        (2, "Row left out: empty row"),
    ]
    assert changes[4][:4] == [4, "Name", " Amina ", "Amina"]


# ---- many decisions, kept and brought back ------------------------------------------------------------------


def test_decisions_are_applied_together_and_single_rows_come_first():
    session = one_column("Email", ["a@gmial.com", "b@gmial.com", "c@gmial.com", "d@gmial.com", "bad"])
    (idea,) = session.run().suggested
    missed = session.decide([
        Decision("accept", idea.key), Decision("decline", idea.key, (1,)), Decision("write", "", (2,), "c0", "z@x.com"),
        Decision("accept", "gone||"), Decision("write", "", (99,), "c0", "q"), Decision("accept", "impossible|c0|", (4,)),
        Decision("undo", group=77),
    ])  # fmt: skip
    review = session.run()
    assert missed == 4 and result(session, "Email") == [
        "a@gmail.com",
        "b@gmial.com",
        "z@x.com",
        "d@gmail.com",
        "bad",
    ]
    assert review.suggested == []


def test_bank_decisions_that_would_change_money_do_nothing():
    session = start_profile("bank", BANK, *statement())
    session.run()
    assert (
        session.decide([Decision("write", "", (0,), "c5", "1"), Decision("accept", "repeated_rows||")]) == 2
    )
    assert session.groups == []


def test_a_session_survives_being_stored():
    table, session = begin(to_csv(*(lambda h, *r: (h, r))(*customers(60, 5))))
    review = session.run()
    session.decide([Decision("accept", review.suggested[0].key), Decision("decline", review.suggested[-1].key),
                    Decision("undo", group=review.fixed[0].id)])  # fmt: skip
    one = session.run()
    saved = json.loads(json.dumps([table.to_json(), session.to_json()]))
    back = Table.from_json(saved[0])
    again = CleaningSession(back, detect_schema(back))
    again.restore(saved[1])
    two = again.run()
    assert again.current.equals(session.current) and again.to_json() == session.to_json()
    assert two.after == one.after and [f.key for f in two.suggested] == [f.key for f in one.suggested]
    assert (
        back.source_rows.equals(table.source_rows)
        and back.skipped == table.skipped
        and back.notes == table.notes
    )


# ---- AI training ------------------------------------------------------------------------------------------------


def training(header, *rows, leave_out=(), target=None):
    table, session = begin(to_csv(header, rows))
    ids = {c.name: c.id for c in session.schema.columns}
    return prepare(session.current, session.schema, {ids[n] for n in leave_out}, ids.get(target))


def test_training_data_has_plain_names_types_and_an_honest_report():
    made = training(["Full Name", "Amount (₦)", "Date Joined", "Same", "Paid?", "2026"],
                    *([f"P{chr(65 + n)} X", f"₦{n + 1},000", f"{13 + n}/04/2026", "x", "yes" if n else "no", str(n)]
                      for n in range(12)), ["PZ X", "", "31/02/2026", "x", "yes", "5"],
                    leave_out=["Full Name"], target="Paid?")  # fmt: skip
    assert made.header == ["amount_naira", "date_joined", "same", "paid", "c_2026"]
    assert made.frame.iloc[0].tolist() == ["1000", "2026-04-13", "x", "no", "0"]
    assert made.frame.iloc[12].tolist() == ["", "31/02/2026", "x", "yes", "5"]  # not filled, not hidden
    columns = {c["name"]: c for c in made.report["columns"]}
    assert columns["amount_naira"]["missing"] == 1 and columns["amount_naira"]["unit"] == "NGN"
    assert columns["date_joined"]["odd"] == 1 and columns["same"]["constant"]
    assert (
        made.report["target"]["classes"] == [["yes", 12], ["no", 1]] and made.report["target"]["unbalanced"]
    )
    text = describe(made.report)
    assert "Left out by you: Full Name" in text and "31/02" not in text


def test_mixed_currencies_are_not_mixed():
    made = training(["Price", "N"], ["$5", "a"], ["₦5", "b"], ["$7", "c"])
    assert (
        made.frame.iloc[:, 0].tolist() == ["$5", "₦5", "$7"]
        and made.report["columns"][0]["unit"] == "mixed currencies"
    )


def test_personal_columns_are_recognised():
    header = ["Name", "Phone", "BVN", "Town"]
    made = training(
        header, ["Amina", "08031234567", "22123456789", "Jos"], ["Bola", "08051234567", "22123456780", "Ife"]
    )
    assert [c["personal"] for c in made.report["columns"]] == [True, True, True, False]


def test_every_profile_can_be_stored_and_restored():
    for profile in PROFILES.values():
        table = read_table(to_csv(BANK, statement()), ".csv")
        session = CleaningSession(table, profile.fit(detect_schema(table)), profile.checks)
        session.run()
        again = CleaningSession(table, session.schema, profile.checks)
        again.restore(json.loads(json.dumps(session.to_json())))
        assert again.current.equals(session.current)
