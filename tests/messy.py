"""Made-up, deliberately messy tables used across the data tests. No real person appears here."""

import io
import random
import zipfile

from openpyxl import Workbook

FIRST = ["Amina", "Chinedu", "Bola", "Zainab", "Emeka", "Funke", "Musa", "Ngozi", "Tunde", "Halima"]
LAST = ["Bello", "Okafor", "Adeyemi", "Ibrahim", "Eze", "Lawal", "Danjuma", "Obi", "Yusuf", "Balogun"]
STATES = ["Lagos", "Kano", "Nasarawa", "Rivers", "Enugu", "Kaduna", "Oyo", "FCT"]


def csv_bytes(*lines, encoding="utf-8"):
    return "\r\n".join(lines).encode(encoding)


def workbook(*rows, title="Sheet1", change=None):
    book = Workbook()
    sheet = book.active
    sheet.title = title
    for row in rows:
        sheet.append(row)
    if change:
        change(book, sheet)
    target = io.BytesIO()
    book.save(target)
    return target.getvalue()


def rezip(content, change=None, extra=None):
    """The same workbook with some parts altered or added."""
    target = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(content)) as old,
        zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as new,
    ):
        for item in old.infolist():
            data = old.read(item)
            new.writestr(item.filename, change(item.filename, data) if change else data)
        for name, data in (extra or {}).items():
            new.writestr(name, data)
    return target.getvalue()


def customers(rows, seed=1):
    """Header and rows of a customer list with the usual troubles."""
    pick = random.Random(seed)
    yield ["Customer ID", "Full Name", "Phone", "Email", "State", "Date Joined", "Balance"]
    for number in range(1, rows + 1):
        first, last = pick.choice(FIRST), pick.choice(LAST)
        digits = f"{pick.choice(['803', '806', '701', '812', '905'])}{pick.randrange(10**7):07}"
        phone = pick.choice([f"0{digits}"] * 6 + [f"234{digits}", f"+234{digits}", digits, "N/A", ""])
        email = f"{first}.{last}{number}@{pick.choice(['gmail.com'] * 9 + ['gmial.com', 'gmail'])}".lower()
        state = pick.choice(STATES)
        day, month, year = pick.randint(1, 28), pick.randint(1, 12), pick.randint(2018, 2026)
        joined = pick.choice(
            [f"{day:02}/{month:02}/{year}"] * 5 + [f"{year}-{month:02}-{day:02}", "31/02/2024", ""]
        )
        amount = pick.randrange(500_000)
        balance = pick.choice([str(amount)] * 5 + [f"₦{amount:,}", f"{amount / 1000:.0f}k"])
        yield [f"CUS-{number:05}", pick.choice([f"{first} {last}"] * 5 + [f" {first}  {last.upper()} "]), phone, email,
               pick.choice([state] * 6 + [state.upper(), f"{state} "]), joined, balance]  # fmt: skip
