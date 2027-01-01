import csv
import io
import random
import time

import pandas as pd
import pytest

from app.data.engine.changes import ChangeGroup, DoesNotBalance, How, reconcile
from app.data.engine.checks import GENERAL_CHECKS
from app.data.engine.findings import Fix
from app.data.engine.reader import read_table
from app.data.engine.schema import detect_schema
from app.data.engine.session import CleaningSession, NoSuchThing
from app.data.engine.values import read_amount

from .messy import customers


def to_csv(header, rows):
    target = io.StringIO()
    csv.writer(target).writerows([header, *rows])
    return target.getvalue().encode()


def start(header, *rows):
    table = read_table(to_csv(header, rows), ".csv", has_header=True)
    return CleaningSession(table, detect_schema(table))


def one_column(name, values):
    """A session about one column, with a second one that keeps the rows different."""
    return start(
        [name, "Note"],
        *([v, f"note {'abcdefghijklmnopqrstuvwxyz'[i % 26]}{i}x"] for i, v in enumerate(values)),
    )


def result(session, name):
    column = next(c.id for c in session.schema.columns if c.name == name)
    return session.current[column].tolist()


def proposals(review, name=None, check=None):
    """{old: new} of all suggestions."""
    return {old: new for f in review.suggested if not f.removes_rows and check in (None, f.check)
            for old, new in zip(f.cells["old"], f.cells["new"], strict=True)}  # fmt: skip


def unknown(review, check):
    return [old for f in review.unknown if f.check == check for old in f.cells["old"]]


# ---- what is certain is fixed ------------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "before", "after"), [
    ("Town", [" Jos ", "New  Bussa", "Ife\u200b", "A\u00a0B"], ["Jos", "New Bussa", "Ife", "A B"]),
    ("Address", ["1 Main Rd \r\n  Jos", "2 X Rd"], ["1 Main Rd\nJos", "2 X Rd"]),
    ("Phone", ["08031234567", "+2348051234567", "234 806 123 4567", "8071234567", "0809-123-4567"],
     ["08031234567", "08051234567", "08061234567", "08071234567", "08091234567"]),
    ("Phone", ["+2348031234567", "+2348051234567"], ["+2348031234567", "+2348051234567"]),  # already uniform
    ("Phone", ["08031234567", "08051234567", "+447911123456"], ["+2348031234567", "+2348051234567", "+447911123456"]),
    ("Amount", ["₦5,000", "5000.00", "NGN 6,000", "(1,200)", "-₦30"], ["5000", "5000.00", "6000", "-1200", "-30"]),
    ("Amount", ["₦5,000", "₦6,000"], ["₦5,000", "₦6,000"]),
    ("Amount", ["$5,000", "5000", "₦70"], ["$5,000", "5000", "₦70"]),  # dropping the sign would lose the currency
    ("Date", ["13/04/2026", "2026-04-15", "03/04/2026", "3rd May 2026"],
     ["2026-04-13", "2026-04-15", "2026-04-03", "2026-05-03"]),
    ("Date", ["04/13/2026", "04/03/2026", "2026-01-02"], ["2026-04-13", "2026-04-03", "2026-01-02"]),
    ("Date", ["13/04/2026", "03/04/2026"], ["13/04/2026", "03/04/2026"]),
    ("Date", ["13/04/2026 2:30 pm", "2026-04-15"], ["2026-04-13 14:30:00", "2026-04-15"]),
    ("State", ["Lagos", "lagos", "LAGOS", "Lagos", "Nassarawa", "Abuja", "FCT", "FCT"],
     ["Lagos", "Lagos", "Lagos", "Lagos", "Nasarawa", "FCT", "FCT", "FCT"]),
    ("Dept", ["Sales"] * 5 + ["SALES", "sales ", "HR", "HR", "Hr"], ["Sales"] * 7 + ["HR"] * 3),
    ("Email", ["Amina.B@Gmail.com", "b@x.com"], ["Amina.B@Gmail.com", "b@x.com"]),
    ("Phone", ["08031234567", "N/A", "-", "nil"], ["08031234567", "", "", ""]),
])  # fmt: skip
def test_safe_fixes(name, before, after):
    session = one_column(name, before)
    review = session.run()
    assert result(session, name) == after
    assert all(g.how is How.AUTOMATIC for g in review.fixed)


# ---- what is doubtful waits for the user -----------------------------------------------------------------------


@pytest.mark.parametrize(("name", "values", "expected"), [
    ("Amount", ["5000", "5k", "₦2.5m", "70"], {"5k": "5000", "₦2.5m": "2500000"}),
    ("Amount", ["5000", "-", "nil", "60"], {"-": "", "nil": ""}),
    ("Date", ["03/04/2026", "05/06/2026"], {"03/04/2026": "2026-04-03", "05/06/2026": "2026-06-05"}),
    ("Date", ["13/04/2026", "46115", "14/04/2026"], {"46115": "2026-04-03"}),
    ("DOB", ["13/04/88", "1990-02-01"], {"13/04/88": "1988-04-13"}),
    ("Email", ["a@gmial.com", "b@gmail", "c @yahoo.com", "d@yahoo.con", "e@mycompany.ng"],
     {"a@gmial.com": "a@gmail.com", "b@gmail": "b@gmail.com", "c @yahoo.com": "c@yahoo.com", "d@yahoo.con": "d@yahoo.com"}),
    ("Phone", ["8031234567", "8051234567", "08061234567"], {"8031234567": "08031234567", "8051234567": "08051234567"}),
    ("Phone", ["08061234567", "8.031234567E+09"], {"8.031234567E+09": "08031234567"}),
    ("Full Name", ["Amina Bello", "Chinedu Okafor", "MUSA O'BRIEN", "tunde eze", "Bola Ade"],
     {"MUSA O'BRIEN": "Musa O'Brien", "tunde eze": "Tunde Eze"}),
    ("Dept", ["Marketing"] * 9 + ["Marketting"] + ["Finance"] * 5, {"Marketting": "Marketing"}),
    ("State", ["Lagos", "Kano", "Kadun", "Oyo"], {"Kadun": "Kaduna"}),
    ("Town", ["JosÃ© Town", "Jos", "Ife"], {"JosÃ© Town": "José Town"}),
    ("Allergy", ["Nuts", "None", "Milk"], {"None": ""}),
])  # fmt: skip
def test_suggestions(name, values, expected):
    session = one_column(name, values)
    review = session.run()
    assert proposals(review) == expected
    for old in expected:
        assert old in result(session, name), "a suggestion must not change anything by itself"


def test_similar_words_that_are_both_right_are_left_alone():
    values = ["Grade 1"] * 20 + ["Grade 2"] * 2 + ["Male"] * 20 + ["Female"] * 3
    assert proposals(one_column("Group", values).run()) == {}


# ---- what nobody can know is flagged and kept ------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "values", "check", "flagged"), [
    ("Phone", ["08031234567", "0803123", "8.03E+09", "08051234567"], "impossible", ["0803123", "8.03E+09"]),
    ("Date", ["13/04/2026", "31/02/2026", "soon"], "impossible", ["31/02/2026", "soon"]),
    ("Amount", ["50", "#REF!", "5,00", "70", "80"], "impossible", ["#REF!", "5,00"]),
    ("Email", ["a@x.com", "no email"], "impossible", ["no email"]),
    ("Account No", ["0123456789", "2.03E+10"], "impossible", ["2.03E+10"]),
    ("Date", ["13/04/2026", "04/13/2026", "03/04/2026"], "open_dates", ["03/04/2026"]),
    ("Town", ["Jos", "", "Ife"], "missing", [""]),
    ("Qty", [str(n) for n in range(40, 70)] + ["9000"], "unusual", ["9000"]),
])  # fmt: skip
def test_unknowns(name, values, check, flagged):
    session = one_column(name, values)
    review = session.run()
    assert unknown(review, check) == flagged and not proposals(review)
    assert result(session, name) == values


def test_lopsided_prices_are_not_all_unusual():
    values = [str(int(100 * 1.15**n)) for n in range(60)]
    assert unknown(one_column("Price", values).run(), "unusual") == []


# ---- rows -----------------------------------------------------------------------------------------------------------------


def removals(review):
    return {f.key: f.cells.index.tolist() for f in review.suggested if f.removes_rows}


def test_copies_with_their_own_number_go_but_sales_and_money_stay():
    people = [[str(n), f"Person {chr(65 + n)}"] for n in range(20)]
    session = start(["Customer ID", "Name"], *people, ["2", "person c "], ["30", "Musa"])
    review = session.run()
    assert session.current.index.tolist() == [*range(20), 21] and review.after.overall == 100
    session = start(["Item", "Qty"], ["Rice", "5"], ["Rice", "5"])
    assert removals(session.run()) == {"repeated_rows||": [1]} and len(session.current) == 2
    session = start(["Customer ID", "Balance"], *([str(n), str(50 + n)] for n in range(20)), ["2", "52"])
    assert removals(session.run()) == {"repeated_rows||": [20]} and len(session.current) == 21


def test_one_number_on_different_rows_is_flagged():
    session = start(
        ["Staff ID", "Name"], *([str(n), f"Person {chr(65 + n)}"] for n in range(20)), ["3", "Somebody"]
    )
    assert unknown(session.run(), "repeated_rows") == ["3", "3"]


def test_look_alikes_are_only_suggested():
    session = start(["Full Name", "Phone", "Town"],
                    ["Amina Bello", "08031234567", "Jos"], ["Bello Amina", "+2348031234567", "Jos"],
                    ["Chinedu Okafor", "08051234567", "Enugu"], ["Chinedu Okafor", "08051234568", "Enugu"],
                    ["Chinedu Okafo", "08061234567", "Enugu"], ["Musa Eze", "08031234567", "Kano"])  # fmt: skip
    review = session.run()
    assert removals(review) == {"look_alikes||": [1, 3, 4]} and len(session.current) == 6
    session = start(["Name", "Phone"], ["Chinedu Okafor", "08051234567"], ["Chinedu Okafor", "08054234567"])
    assert removals(session.run()) == {"look_alikes||": [1]}


def test_total_rows_are_noticed_and_checked():
    session = start(["Item", "Amount"], ["Rice", "50"], ["Beans", "₦1,000"], ["Yam", "70"], ["Oil", "80"], ["Salt", "5"],
                    ["TOTAL", "1205"])  # fmt: skip
    review = session.run()
    assert removals(review) == {"total_rows||sum": [5]}
    session.accept("total_rows||sum")
    assert len(session.current) == 5


# ---- decisions ------------------------------------------------------------------------------------------------------------


def test_accept_one_then_the_rest_then_nothing_is_left():
    session = one_column("Email", ["a@gmial.com", "b@gmial.com", "c@x.com"])
    (idea,) = session.run().suggested
    group = session.accept(idea.key, [1])
    assert group.how is How.APPROVED and result(session, "Email")[:2] == ["a@gmial.com", "b@gmail.com"]
    session.accept(idea.key)
    assert session.run().suggested == [] and result(session, "Email")[0] == "a@gmail.com"
    with pytest.raises(NoSuchThing):
        session.accept(idea.key)


def test_declined_suggestions_stay_away_until_the_value_changes():
    session = one_column("Email", ["a@gmial.com", "b@gmial.com"])
    (idea,) = session.run().suggested
    session.decline(idea.key, [0])
    (left,) = session.run().suggested
    assert left.cells.index.tolist() == [1]
    session.write(0, "c0", "z@gmial.com")
    assert session.run().suggested[0].cells.index.tolist() == [0, 1]


def test_typed_values_are_logged_and_raise_the_score():
    session = one_column("Phone", ["08031234567", "0803123"])
    before = session.run().after.overall
    session.write(1, "c0", "08051234567")
    review = session.run()
    assert review.after.overall == 100 > before and review.fixed[-1].how is How.TYPED
    for row, column, value in ((9, "c0", "x"), (0, "c9", "x"), (0, "c0", "08031234567")):
        with pytest.raises(NoSuchThing):
            session.write(row, column, value)


def test_only_rows_of_the_suggestion_can_be_accepted():
    session = one_column("Email", ["a@gmial.com", "b@x.com"])
    (idea,) = session.run().suggested
    for rows in ([1], [], [0, 1]):
        with pytest.raises(NoSuchThing):
            session.accept(idea.key, rows)


def test_undo_restores_the_cells_and_is_not_repeated():
    session = one_column("State", [" lagos ", "Lagos", "Lagos", "Kano"])
    review = session.run()
    assert [g.check for g in review.fixed] == ["spaces", "same_style"]
    session.undo(review.fixed[0].id)  # the capitals were fixed on top of it, so they go back too
    assert result(session, "State")[0] == " lagos " and session.groups == []
    session.run()
    assert "spaces" not in [g.check for g in session.groups]
    with pytest.raises(NoSuchThing):
        session.undo(99)


def test_undo_brings_rows_back():
    session = start(
        ["Customer ID", "Name"], *([str(n), f"Person {chr(65 + n)}"] for n in range(20)), ["2", "Person C"]
    )
    session.undo(session.run().fixed[0].id)
    review = session.run()
    assert len(session.current) == 21 and review.after.uniqueness < 100


# ---- promises that must hold for any file ----------------------------------------------------------------------------------


def messy_session(seed, rows=60):
    header, *body = customers(rows, seed)
    pick = random.Random(seed)
    body += [list(r) for r in pick.sample(body, 4)]
    for _ in range(12):
        row = pick.choice(body)
        row[pick.randrange(len(row))] = pick.choice(
            ["N/A", "  x ", "#REF!", "5k", "JosÃ©", "-", "03/04/2026", "46115", ""]
        )
    return start(header, *body)


@pytest.mark.parametrize("seed", range(12))
def test_everything_is_logged_and_cleaning_twice_changes_nothing(seed):
    session = messy_session(seed)
    untouched = session.original.copy()
    review = session.run()
    pd.testing.assert_frame_equal(session.original, untouched)
    assert review.after.overall >= review.before.overall
    now = session.current
    same = now == session.original.loc[now.index]
    for column in now.columns:
        logged = set().union(*(g.cells.index for g in review.fixed if g.column == column))
        assert set(now.index[~same[column]]) <= logged
    groups = len(session.groups)
    assert len(session.run().fixed) == groups
    # The clean file, uploaded as if it were new, has nothing left to fix.
    names = [c.name for c in session.schema.columns]
    again = start(names, *now.to_numpy().tolist())
    assert again.run().fixed == [], [(g.check, g.reason, g.column, g.cells) for g in again.groups]


@pytest.mark.parametrize("seed", range(6))
def test_random_decisions_always_balance_and_undoing_all_gives_the_original(seed):
    session, pick = messy_session(seed, 40), random.Random(seed)
    review = session.run()
    for _ in range(12):
        what = pick.random()
        if review.suggested and what < 0.5:
            idea = pick.choice(review.suggested)
            rows = pick.sample(idea.cells.index.tolist(), 1) if pick.random() < 0.5 else None
            (session.accept if pick.random() < 0.7 else session.decline)(idea.key, rows)
        elif session.groups and what < 0.75:
            session.undo(pick.choice(session.groups).id)
        else:
            session.write(pick.choice(session.current.index.tolist()), "c1", f"typed {pick.random()}")
        review = session.run()  # raises if the books do not balance
    while session.groups:
        session.undo(session.groups[-1].id)
    pd.testing.assert_frame_equal(session.current, session.original)


def test_amounts_keep_their_exact_value():
    session = messy_session(3)
    column = next(c.id for c in session.schema.columns if c.name == "Balance")
    session.run()
    for row, value in session.current[column].items():
        before, after = read_amount(session.original.at[row, column]), read_amount(value)
        assert (before and before.value) == (after and after.value)


def test_a_clean_file_is_not_touched():
    rows = [[f"C-{n:03}", f"Person {chr(65 + n)}", f"0803123456{n}", f"p{n}@x.com", "Lagos", f"{13 + n}/04/2026", f"₦{n + 1},000"]
            for n in range(9)]  # fmt: skip
    review = start(["Customer ID", "Name", "Phone", "Email", "State", "Joined", "Balance"], *rows).run()
    assert (review.fixed, review.suggested, review.unknown) == ([], [], []) and review.after.overall == 100


def test_hostile_cells_do_not_slow_it_down():
    long = 20_000
    nasty = ["9" * long, "a@" * (long // 2), "total " * (long // 6), "1," * (long // 2), " " * long + "x", "name's'" * 3000,
             "1e" + "9" * long, "+234" * (long // 4), "N" * long, "1/" * (long // 2), "Ã" * long, "(" * long]  # fmt: skip
    header = ["Full Name", "Phone", "Email", "Date", "Amount", "State", "Dept", "Qty"]
    good = ["Amina Bello", "08031234567", "a@x.com", "13/04/2026", "₦50", "Lagos", "Sales", "5"]
    bodies = [
        [f"{text}{n}" if (n + c) % 3 == 0 else good[c] for c in range(8)] for n, text in enumerate(nasty * 4)
    ]
    session = start(header, *bodies, *[good] * 60)
    began = time.perf_counter()
    session.run()
    assert time.perf_counter() - began < 20


# ---- the books -----------------------------------------------------------------------------------------------------------------


def books():
    session = start(["Customer ID", "Amount"], ["1", "₦5,000"], ["2", "60"], ["3", "70"])
    session.run()
    return session.original, session.current.copy(), list(session.groups), session.schema


def test_honest_books_balance():
    original, current, groups, schema = books()
    assert len(groups) == 1
    reconcile(original, current, groups, schema)


def cells(rows, **columns):
    return pd.DataFrame(columns, index=rows, dtype="str")


@pytest.mark.parametrize("cheat", [
    "changed cell", "lost row", "extra row", "missing entry", "wrong old value", "money changed", "money row removed",
    "unknown row", "lost column", "removed twice",
])  # fmt: skip
def test_cooked_books_do_not(cheat):
    original, current, groups, schema = books()
    if cheat == "changed cell":
        current.iloc[1, 1] = "61"
    elif cheat == "lost row":
        current = current.iloc[:2]
    elif cheat == "extra row":
        current.loc[9] = ["9", "9"]
    elif cheat == "missing entry":
        groups = []
    elif cheat == "wrong old value":
        groups.append(ChangeGroup(9, "x", "x", How.APPROVED, cells([1], old=["61"], new=["60"]), "c1"))
    elif cheat == "money changed":
        current.iloc[1, 1] = "600"
        groups.append(ChangeGroup(9, "x", "x", How.AUTOMATIC, cells([1], old=["60"], new=["600"]), "c1"))
    elif cheat == "money row removed":
        current = current.iloc[:2]
        groups.append(ChangeGroup(9, "x", "x", How.AUTOMATIC, cells([2], old=[""])))
    elif cheat == "unknown row":
        groups.append(ChangeGroup(9, "x", "x", How.APPROVED, cells([99], old=[""])))
    elif cheat == "lost column":
        current = current[["c0"]]
    elif cheat == "removed twice":
        current = current.iloc[:2]
        groups += [ChangeGroup(n, "x", "x", How.APPROVED, cells([2], old=[""])) for n in (8, 9)]
    with pytest.raises(DoesNotBalance) as caught:
        reconcile(original, current, groups, schema)
    assert "60" not in str(caught.value)


def test_every_check_has_its_own_name():
    names = [check.name for check in GENERAL_CHECKS]
    assert len(set(names)) == len(names) and all(isinstance(f, Fix) for f in Fix)
