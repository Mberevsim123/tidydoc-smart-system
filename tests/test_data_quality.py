"""Scores compared with answers worked out by hand."""

import random

import pandas as pd
import pytest

from app.data.engine.kinds import Kind
from app.data.engine.quality import WEIGHTS, find_defects, measure
from app.data.engine.reader import read_table
from app.data.engine.schema import ColumnProfile, Schema, detect_schema

from .messy import csv_bytes, customers


def build(**columns):
    """build(Name=(Kind.TEXT, [...]))"""
    frame = pd.DataFrame({name: pd.Series(values, dtype="str") for name, (_, values) in columns.items()})
    schema = Schema(
        tuple(ColumnProfile(n, n, kind, unique=n.endswith("ID")) for n, (kind, _) in columns.items())
    )
    return frame, schema


def parts(quality):
    return quality.completeness, quality.validity, quality.consistency, quality.uniqueness, quality.overall


def test_a_perfect_table_scores_100():
    frame, schema = build(
        Name=(Kind.TEXT, ["Amina", "Bola"]), Phone=(Kind.PHONE, ["08031234567", "08051234567"])
    )
    assert parts(measure(frame, schema)) == (100, 100, 100, 100, 100)


def test_a_small_table_by_hand():
    frame, schema = build(
        ID=(Kind.IDENTIFIER, ["1", "2", "3", "3", "5"]),  # one number used twice: 1 of 5 rows
        Name=(Kind.TEXT, ["Amina", " Bola", "", "Musa", "N/A"]),  # 1 untidy, 2 missing
        Email=(Kind.EMAIL, ["a@x.com", "b@x.com", "c@x", "d@x.com", "e@x.com"]),  # 1 invalid
        Date=(
            Kind.DATE,
            ["13/04/2026", "14/04/2026", "31/02/2026", "2026-04-15", "16/04/2026"],
        ),  # 1 invalid, 1 unlike
    )
    quality = measure(frame, schema)
    assert (quality.cells, quality.rows) == (20, 5)
    assert (quality.missing, quality.invalid, quality.inconsistent, quality.repeated) == (2, 2, 2, 1)
    # 1-2/20, 1-2/20, 1-2/20, 1-1/5 and 0.35x90 + 0.30x90 + 0.20x90 + 0.15x80 = 88.5
    assert parts(quality) == (90, 90, 90, 80, 88.5)


def test_money_and_phones_by_hand():
    frame, schema = build(
        Pay=(
            Kind.MONEY,
            ["5000", "6000", "₦7,000", "5k"],
        ),  # ₦7,000 is unlike the others, 5k is not a clear number
        Phone=(
            Kind.PHONE,
            ["08031234567", "08051234567", "8061234567", "8.03E+09"],
        ),  # lost zero; digits gone
    )
    # 8 cells: 0 missing, 2 invalid (75), 2 inconsistent (75), no repeats: 35 + 22.5 + 15 + 15
    assert parts(measure(frame, schema)) == (100, 75, 75, 100, 87.5)


def test_categories_by_hand():
    frame, schema = build(State=(Kind.CATEGORY, ["Lagos", "lagos", "LAGOS", "Lagos", "Kano", "Kano "]),
                          N=(Kind.NUMBER, ["1", "2", "3", "4", "5", "6"]))  # fmt: skip
    quality = measure(frame, schema)
    assert quality.inconsistent == 3 and quality.consistency == 75


def test_ambiguous_dates_count_only_until_the_column_settles_them():
    frame, schema = build(Date=(Kind.DATE, ["03/04/2026", "05/06/2026"]))
    assert measure(frame, schema).inconsistent == 2
    frame, schema = build(Date=(Kind.DATE, ["03/04/2026", "05/06/2026", "25/06/2026"]))
    assert measure(frame, schema).inconsistent == 0
    frame, schema = build(
        Date=(Kind.DATE, ["03/04/2026", "25/06/2026", "06/25/2026"])
    )  # both habits in one column
    assert measure(frame, schema).inconsistent == 1


def test_optional_columns_may_be_blank():
    frame, schema = build(Name=(Kind.TEXT, ["Amina", "Bola"]), Middle=(Kind.TEXT, ["", "Ade"]))
    assert measure(frame, schema).completeness == 75
    assert parts(measure(frame, schema.with_optional("Middle"))) == (100, 100, 100, 100, 100)


def test_100_is_never_shown_for_almost_perfect():
    values = [f"Person {n}" for n in range(5000)]
    frame, schema = build(Name=(Kind.TEXT, values[:-1] + [""]))
    quality = measure(frame, schema)
    assert quality.completeness == 99.9 and quality.overall == 99.9


def test_nothing_to_measure():
    assert measure(*build()) is None
    assert measure(*build(Name=(Kind.TEXT, []))) is None


def test_weights_keep_deleting_from_paying_off():
    assert sum(WEIGHTS.values()) == pytest.approx(1)
    assert WEIGHTS["completeness"] >= max(WEIGHTS.values())


# ---- deleting difficult data never helps -------------------------------------------------------------------


def exact(frame, schema, original=None, excused=()):
    """The overall score without rounding."""
    d = find_defects(frame, schema, original, excused)
    cells = d.missing.size
    shares = [d.missing.to_numpy().sum() / cells, d.invalid.to_numpy().sum() / cells,
              d.inconsistent.to_numpy().sum() / cells, d.repeated.sum() / len(d.repeated)]  # fmt: skip
    return 1 - sum(w * s for w, s in zip(WEIGHTS.values(), shares, strict=True))


@pytest.mark.parametrize("seed", range(20))
def test_random_deletions_never_raise_the_score(seed):
    pick = random.Random(seed)
    header, *rows = customers(25, seed)
    rows += pick.sample(rows, 3)  # some duplicates
    frame = pd.DataFrame(rows, columns=header, dtype="str")
    table = read_table(csv_bytes(*(",".join(f'"{v}"' for v in r) for r in [header, *rows])), ".csv")
    schema = detect_schema(table).with_optional(*pick.sample(header, 2))
    frame = table.frame
    last = exact(frame, schema, frame)
    assert last == pytest.approx(exact(frame, schema))
    for _ in range(12):
        frame = frame.copy()
        if pick.random() < 0.3 and len(frame) > 2:
            frame = frame.drop(index=pick.choice(frame.index.tolist()))
        else:
            row, column = pick.choice(frame.index.tolist()), pick.choice(frame.columns.tolist())
            frame.loc[row, column] = pick.choice(["", "N/A", " "])
        now = exact(frame, schema, table.frame)
        assert now <= last + 1e-12
        last = now


def test_deleting_everything_scores_nearly_nothing():
    frame, schema = build(Name=(Kind.TEXT, ["Amina", "Bola"]))
    assert measure(frame.iloc[:0], schema, frame).completeness == 0


def test_an_approved_duplicate_may_go_but_an_unapproved_one_may_not():
    frame, schema = build(ID=(Kind.IDENTIFIER, ["1", "2", "2"]), Name=(Kind.TEXT, ["A", "B", "B"]))
    before, without = measure(frame, schema), frame.drop(index=2)
    assert measure(without, schema, frame, excused=[2]).overall == 100
    assert measure(without, schema, frame).overall < before.overall


def test_real_corrections_do_raise_the_score():
    frame, schema = build(Email=(Kind.EMAIL, ["a@x.com", "b@x"]), Name=(Kind.TEXT, ["A", ""]))
    better = frame.copy()
    better.loc[1] = ["b@x.com", "B"]
    assert measure(better, schema, frame).overall == 100 > measure(frame, schema).overall


def test_row_order_does_not_change_the_score():
    table = read_table(csv_bytes(*(",".join(f'"{v}"' for v in r) for r in customers(200))), ".csv")
    schema = detect_schema(table)
    assert measure(table.frame.iloc[::-1], schema) == measure(table.frame, schema)
