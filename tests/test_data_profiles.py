import random
import time
from datetime import date

import pytest

from app.data.engine.changes import ChangeGroup, DoesNotBalance, How, reconcile
from app.data.engine.checks import Check, Context
from app.data.engine.findings import Fix
from app.data.engine.kinds import Kind
from app.data.engine.privacy import CardDataRefused, refuse_card_secrets, shown
from app.data.engine.profiles import PROFILES, DataProfile, Role, suggest_profile
from app.data.engine.reader import read_table
from app.data.engine.schema import ColumnProfile, detect_schema, hint
from app.data.engine.session import CleaningSession, Locked, NoSuchThing
from app.data.engine.values import read_amount

from .test_data_cleaning import cells, removals, result, to_csv, unknown


def table_of(header, *rows):
    return read_table(to_csv(header, rows), ".csv", has_header=True)


def start(profile, header, *rows):
    table = table_of(header, *rows)
    chosen = PROFILES[profile]
    return CleaningSession(table, chosen.fit(detect_schema(table)), chosen.checks)


def flagged_rows(review, check):
    return sorted(row for f in review.unknown if f.check == check for row in f.cells.index)


# ---- choosing a profile ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("expected", "header"), [
    ("customers", "Customer ID,Full Name,Phone,Email,State,Balance"),
    ("customers", "Name,Phone,Email,Address,State"),
    ("customers", "client_name,phoneNumber,Address"),
    ("applicants", "Name,Phone,Email,Qualification,Year of Graduation,Institution"),
    ("applicants", "Applicant No,Surname,Start Date,End Date"),
    ("bank", "Date,Description,Debit,Credit,Balance"),
    ("bank", "Transaction Date,Narration,Withdrawal,Deposit,Balance"),
    ("bank", "Value Date,Narration,Amount,Balance"),
    ("staff", "Staff ID,Name,Department,Basic Salary,Net Pay,Account No"),
    ("staff", "Employee,Designation,Gross"),
    ("products", "SKU,Item,Unit,Price,Qty"),
    ("products", "Product Code,Description,Selling Price,Stock"),
    ("general", "Name,Phone"),
    ("general", "Town,Rainfall,Year"),
])  # fmt: skip
def test_the_profile_is_suggested_from_the_column_names(expected, header):
    names = header.split(",")
    schema = detect_schema(table_of(names, ["x"] * len(names), ["y"] * len(names)))
    assert suggest_profile(schema).key == expected


def test_a_new_profile_needs_one_class_and_no_engine_change():
    class WardCheck(Check):
        name = "ward"

        def find(self, context):
            for column in context.named(hint("ward")):
                values = context.filled(column)
                yield from self.flag("Unknown ward", values[~values.isin(["A", "B"])], column.id)

    class Hospital(DataProfile):
        key, title = "hospital", "Hospital"
        roles = (Role(hint("patient"), speaks=3), Role(hint("allergy"), optional=True))
        extra_checks = (WardCheck(),)

    table = table_of(["Patient", "Ward", "Allergy"], ["Amina", "A", ""], ["Bola", "Z", ""])
    schema = detect_schema(table)
    assert Hospital().likeness(schema) == 3
    review = CleaningSession(table, Hospital().fit(schema), Hospital().checks).run()
    assert unknown(review, "ward") == ["Z"] and unknown(review, "missing") == []


# ---- bank ---------------------------------------------------------------------------------------------------

BANK = ["Date", "Narration", "Account No", "Debit", "Credit", "Balance"]


def statement(rows=30, seed=1):
    pick, balance, out = random.Random(seed), 100_000, []
    for n in range(rows):
        debit = pick.choice([0, pick.randrange(1, 5000)])
        credit = 0 if debit else pick.randrange(1, 9000)
        balance += credit - debit
        out.append(
            [
                f"2026-04-{n % 28 + 1:02}",
                f"POS {n}x",
                "0123456789",
                str(debit or ""),
                str(credit or ""),
                str(balance),
            ]
        )
    return out


def test_a_right_statement_has_nothing_to_report_in_either_order():
    for rows in (statement(), statement()[::-1]):
        review = start("bank", BANK, *rows).run()
        assert (review.fixed, review.suggested, review.unknown) == (
            [],
            [],
            [],
        ) and review.after.overall == 100


@pytest.mark.parametrize("newest_first", [False, True])
@pytest.mark.parametrize("column", [3, 5])
def test_one_wrong_amount_or_balance_is_one_flag(column, newest_first):
    rows = statement()
    row = next(n for n in range(10, 20) if rows[n][3])
    rows[row][column] = str(int(rows[row][column]) + 7)
    rows = rows[::-1] if newest_first else rows
    session = start("bank", BANK, *rows)
    review = session.run()
    assert flagged_rows(review, "running_balance") == [29 - row if newest_first else row]
    assert review.after.overall < 100 and review.suggested == []


def test_balances_are_followed_for_each_account_and_across_gaps():
    one, two = statement(10, 1), statement(10, 2)
    for row in two:
        row[2] = "9876543210"
    one[4][5] = ""  # a missing balance is missing, but the chain goes on
    mixed = [row for pair in zip(one, two, strict=True) for row in pair]
    assert flagged_rows(start("bank", BANK, *mixed).run(), "running_balance") == []


def test_sides_marked_with_cr_and_dr_are_understood():
    header = ["Date", "Narration", "Debit", "Credit", "Balance"]
    rows = [["2026-04-01", "a", "", "500.00", "500.00 CR"], ["2026-04-02", "b", "700.00", "", "200.00 DR"],
            ["2026-04-03", "c", "", "1,250.50", "1,050.50CR"]]  # fmt: skip
    session = start("bank", header, *rows)
    assert session.run().unknown == [] and result(session, "Balance") == [r[4] for r in rows]


def test_a_long_statement_where_nothing_agrees_is_still_quick():
    rows = [[f"2026-04-{n % 28 + 1:02}", f"POS {n}x", "1", "5", "", str(n * n + 7)] for n in range(4000)]
    session = start("bank", BANK, *rows)
    began = time.perf_counter()
    (found,) = [list(c.find(Context(session.current, session.original, session.schema)))
                for c in session._checks if c.name == "running_balance"]  # fmt: skip
    assert len(found[0].cells) > 3900 and time.perf_counter() - began < 5


def hostile_statement(seed):
    pick, rows = random.Random(seed), statement(40, seed)
    for _ in range(25):
        row, column = pick.choice(rows), pick.randrange(6)
        row[column] = pick.choice([f" {row[column]} ", "5k", "N/A", "-", "nil", "#REF!", "₦5,000", "(1,200)", "5000.00",
                                   "2.03E+10", "JosÃ©", "123456789", "TOTAL", "03/04/2026", "+50", "NGN 70"])  # fmt: skip
    rows += [list(r) for r in pick.sample(rows, 5)] + [["", "TOTAL", "", "9", "9", "9"]]
    return rows


@pytest.mark.parametrize("seed", range(8))
def test_no_bank_value_or_row_ever_changes(seed):
    session = start("bank", BANK, *hostile_statement(seed))
    review = session.run()
    for idea in review.suggested:
        assert idea.column == "c0" and not idea.removes_rows  # dates only
        session.accept(idea.key)
    session.run()
    assert len(session.current) == len(session.original)

    def meaning(text):
        amount = read_amount(text)
        blank = text.strip().lower() in ("", "n/a", "-", "nil")
        return None if blank else amount.value if amount else text.strip()

    for name in ("c3", "c4", "c5"):
        assert session.current[name].map(meaning).tolist() == session.original[name].map(meaning).tolist()
    account = session.current["c2"].tolist()
    assert account == [
        ("" if v.strip() in ("N/A", "-", "nil") else v.strip()) for v in session.original["c2"]
    ]


def test_not_even_the_user_can_change_or_remove_bank_data():
    rows = statement()
    session = start("bank", BANK, *rows, rows[-1])
    review = session.run()
    assert flagged_rows(review, "repeated_rows") == [30]
    with pytest.raises(Locked):
        session.write(0, "c5", "9")
    with pytest.raises(NoSuchThing):
        session.accept("repeated_rows||")
    for how in How:
        for forged in (ChangeGroup(9, "x", "x", how, cells([0], old=[rows[0][5]], new=["9"]), "c5"),
                       ChangeGroup(9, "x", "x", how, cells([0], old=[""]))):  # fmt: skip
            current = session.original.copy()
            if forged.column:
                current.loc[0, "c5"] = "9"
            else:
                current = current.iloc[1:]
            with pytest.raises(DoesNotBalance):
                reconcile(session.original, current, [forged], session.schema)


def test_an_account_number_without_its_zero_is_another_account():
    session = start("bank", BANK, *statement())
    current = session.original.copy()
    current.loc[0, "c2"] = "123456789"
    group = ChangeGroup(1, "x", "x", How.AUTOMATIC, cells([0], old=["0123456789"], new=["123456789"]), "c2")
    with pytest.raises(DoesNotBalance):
        reconcile(session.original, current, [group], session.schema)


# ---- customers -----------------------------------------------------------------------------------------------


def test_customers():
    header = ["Customer Name", "Phone", "Other Phone", "Address", "State"]
    review = start("customers", header,
                   ["Amina Bello", "08031234567", "", "12 Ahmadu Bello Way, Kaduna", "Kaduna"],
                   ["08051234567", "08051234567", "", "5 Lagos Street, Kano", "Lagos"],
                   ["Bola Ade", "08061234567", "", "b@x.com", "Oyo"]).run()  # fmt: skip
    assert flagged_rows(review, "odd_text") == [1, 2] and flagged_rows(review, "address_state") == [1]
    assert unknown(review, "missing") == []  # a second phone number is not required


# ---- applicants --------------------------------------------------------------------------------------------------


def test_applicants():
    header = ["Applicant ID", "Name", "DOB", "Qualification", "Graduation Year", "Start Date", "End Date"]
    session = start("applicants", header,
                    ["A-001", "Amina Bello", "1990-05-01", "B.Sc.", "2012", "2013-01-01", "2016-01-01"],
                    ["A-001", "Amina Bello", "1990-05-01", "BSc", "2012", "2015-06-01", "Present"],
                    ["A-001", "Amina Bello", "1990-05-01", "BSc", "2012", "2015-01-01", "2018-01-01"],
                    ["A-002", "Chinedu Obi", "1995-05-01", "BSC", "1996", "2020-01-01", "2019-01-01"],
                    ["A-003", "Musa Eze", "2035-05-01", "HND", "20155", "2019-01-01", "2020-01-01"])  # fmt: skip
    review = session.run()
    assert result(session, "Qualification") == ["BSc", "BSc", "BSc", "BSc", "HND"]
    assert flagged_rows(review, "overlapping_periods") == [2]
    assert flagged_rows(review, "ends_before_start") == [3]
    assert flagged_rows(review, "likely_year") == [3, 4] and flagged_rows(review, "birth_dates") == [4]
    assert flagged_rows(review, "impossible") == []  # "Present" is a fine end


def test_numbered_periods_belong_together():
    header = ["Applicant", "Start Date 1", "End Date 1", "Start Date 2", "End Date 2"]
    review = start("applicants", header, ["Amina", "2015-01-01", "2017-01-01", "2018-01-01", "2017-06-01"],
                   ["Bola", "2015-01-01", "2019-01-01", "2018-01-01", "2020-06-01"],
                   ["Musa", "2015-01-01", "2017-01-01", "2017-01-01", "2020-01-01"]).run()  # fmt: skip
    assert {(f.check, f.column, *f.cells.index) for f in review.unknown} == {
        ("ends_before_start", "c4", 0), ("overlapping_periods", "c3", 1)}  # fmt: skip


def test_dates_that_could_be_swapped_prove_nothing():
    review = start("applicants", ["Applicant", "Start Date", "End Date"], ["Amina", "05/06/2020", "06/05/2020"],
                   ["Bola", "01/02/2020", "02/01/2020"]).run()  # fmt: skip
    assert flagged_rows(review, "ends_before_start") == []


# ---- staff ---------------------------------------------------------------------------------------------------------------


def test_staff():
    header = [
        "Staff ID",
        "Name",
        "DOB",
        "Date Employed",
        "Exit Date",
        "Gross",
        "Deductions",
        "Net",
        "Account No",
    ]
    review = start("staff", header,
                   ["S-01", "Amina Bello", "1990-01-01", "2015-01-01", "", "100", "20", "80", "0123456789"],
                   ["S-02", "Bola Ade", "2010-01-01", "2015-01-01", "", "100", "20", "70", "0123456789"],
                   ["S-03", "Musa Eze", "1990-01-01", "2015-01-01", "2014-01-01", "100", "-20", "80", "0123456780"],
                   ["S-04", "Ngozi Obi", "1990-01-01", "2015-01-01", "", "100", "5", "120", "0123456781"]).run()  # fmt: skip
    assert flagged_rows(review, "pay_adds_up") == [1, 3] and flagged_rows(review, "birth_dates") == [1]
    assert flagged_rows(review, "ends_before_start") == [2] and flagged_rows(review, "shared_value") == [0, 1]
    assert flagged_rows(review, "not_negative") == [2]
    assert unknown(review, "missing") == [] and review.suggested == []


# ---- products ---------------------------------------------------------------------------------------------------------------


def test_products():
    header = ["Product Code", "Item", "Unit", "Price", "Quantity"]
    session = start("products", header, ["P-1", "Rice", "kg", "500", "10"], ["P-2", "Beans", "Kgs", "600", "-4"],
                    ["P-2", "Yam", "pcs", "-70", "7"], ["P-4", "Oil", "kg", "80", "9"],
                    ["P-5", "Milk", "Pack", "90", "3"])  # fmt: skip
    review = session.run()
    assert result(session, "Unit") == ["kg", "kg", "pcs", "kg", "Pack"]
    assert flagged_rows(review, "not_negative") == [1, 2] and flagged_rows(review, "shared_value") == [1, 2]


# ---- the score ------------------------------------------------------------------------------------------------------------------


def test_deleting_a_value_cannot_hide_a_fault():
    rows = statement()
    rows[12][5] = "1"
    session = start("bank", BANK, *rows)
    before = session.run().after.overall
    damaged = session.current.copy()
    for column in ("c3", "c4", "c5"):
        trial = damaged.copy()
        trial.loc[11:13, column] = ""
        session._frame = trial
        assert session.measure().overall <= before


@pytest.mark.parametrize("profile", list(PROFILES))
@pytest.mark.parametrize("seed", range(3))
def test_any_profile_survives_any_file_and_is_stable(profile, seed):
    header = ["ID", "Name", "Phone", "DOB", "Start Date", "End Date", "Graduation Year", "Gross", "Net", "Debit", "Balance",
              "Unit", "Qty", "State", "Address", "Qualification"]  # fmt: skip
    pick = random.Random(seed)
    junk = ["", "N/A", "5k", "31/02/2026", "03/04/2026", "2026-04-13", "Present", "kg", "KGS", "B.Sc", "BSc", "-5", "₦1,000",
            "Lagos", "2015", "46115", "#REF!", "08031234567", " x ", "9" * 40, "0", "(5)", "500 DR"]  # fmt: skip
    session = start(profile, header, *([pick.choice(junk) for _ in header] for _ in range(50)))
    session.run()
    done = len(session.groups)
    assert len(session.run().fixed) == done
    assert all(f.fix is not Fix.SAFE for f in session.run().suggested)


# ---- what the screen may show, and what may not be stored ---------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "kind", "text", "expected"), [
    ("Account No", Kind.IDENTIFIER, "0123456789", "••••••6789"),
    ("account_number", Kind.NUMBER, "01 2345 6789", "•• •••• 6789"),
    ("BVN", Kind.IDENTIFIER, "22123456789", "•••••••6789"),
    ("NIN", Kind.IDENTIFIER, "123", "•••"),
    ("Card Number", Kind.IDENTIFIER, "4111-1111-1111-1111", "••••-••••-••••-1111"),
    ("Account Name", Kind.TEXT, "Amina Bello", "Amina Bello"),
    ("Account Balance", Kind.MONEY, "1234567890", "1234567890"),
    ("Narration", Kind.TEXT, "TRF TO 0123456789 rent 2026", "TRF TO ••••••6789 rent 2026"),
    ("Phone", Kind.PHONE, "08031234567", "08031234567"),
])  # fmt: skip
def test_secret_numbers_are_masked(name, kind, text, expected):
    assert shown(text, ColumnProfile("c0", name, kind)) == expected


@pytest.mark.parametrize(("header", "row", "refused"), [
    (["Card Number", "CVV"], ["4111 1111 1111 1111", "123"], True),
    (["Payment", "Security Code"], ["4111111111111111", "1234"], True),
    (["Card No", "cvc2"], ["4111111111111110", "123"], True),  # Excel spoils the last digit
    (["Notes", "Name"], ["4111 1111 1111 1111 CVV: 123", "Amina"], True),
    (["Card Number", "Name"], ["4111111111111111", "Amina"], False),
    (["Card Number", "CVV"], ["**** **** **** 1111", "123"], False),
    (["Card Number", "CVV"], ["4111111111111111", ""], False),
    (["Phone", "PIN"], ["08031234567", "1234"], False),
])  # fmt: skip
def test_cards_with_security_codes_are_refused(header, row, refused):
    table = table_of(header, row, ["x", "y"])
    if not refused:
        return refuse_card_secrets(table)
    with pytest.raises(CardDataRefused) as caught:
        refuse_card_secrets(table)
    assert "1111" not in str(caught.value)


def test_years_are_judged_against_today():
    year = date.today().year
    header = ["Applicant", "Graduation Year"]
    rows = [["Amina", str(year + 3)], ["Bola", str(year + 30)], ["Musa", "1900"]]
    assert flagged_rows(start("applicants", header, *rows).run(), "likely_year") == [1, 2]
    assert removals(start("applicants", header, *rows).run()) == {}
