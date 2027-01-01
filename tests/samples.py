"""Deliberately messy documents used across the tests."""

import io

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Pt, RGBColor
from PIL import Image

LOREM = ("The study examines how small businesses in Keffi record daily sales and why many of them lose "
         "track of credit given to customers. Interviews were held with traders in the main market, and "
         "their records were compared with the stock that was actually on the shelves. ")  # fmt: skip

AI_PASTE = """# The Impact of Mobile Money on Small Traders

## 1. Introduction

Mobile money has **changed** how traders *receive* payments. It is `fast` and __cheap__.

- **Speed:** money arrives in seconds
- Safety: less cash in the shop
  - fewer robberies
* Records are kept automatically

---

## 2. Findings

| Year | Users | Growth |
|------|------:|--------|
| 2024 | 1,200 | **12%** |
| 2025 | 1,900 | 58% |

1. Traders prefer transfers
2. Customers want receipts

### 2.1 Limits

2 * 3 * 4 = 24, and snake_case_names stay as they are. See [the report](https://example.com/r).

> Cash is not dead yet.

## References

Musa, A. (2025). *Payments in Nigeria*. Keffi Press.
"""


def picture(width: int = 1600, height: int = 700) -> io.BytesIO:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (70, 130, 120)).save(buffer, format="PNG")
    buffer.seek(0)
    return buffer


def messy_project(chapters: int = 5, paragraphs: int = 4) -> bytes:
    """A project typed by many hands: mixed fonts, blank lines, stale contents list, AI leftovers."""
    d = Document()

    def line(text="", font="Calibri", size=11, bold=False, color=None, align=None):
        p = d.add_paragraph()
        r = p.add_run(text)
        r.font.name, r.font.size, r.bold = font, Pt(size), bold
        if color:
            r.font.color.rgb = RGBColor(*color)
        p.alignment = align
        return p

    centre = WD_ALIGN_PARAGRAPH.CENTER
    line("DESIGN OF A SALES RECORD SYSTEM FOR SMALL BUSINESSES", "Arial", 20, True, (200, 0, 0), centre)
    line()
    line("BY", align=centre)
    line("A. STUDENT", "Verdana", 15, align=centre)
    line("DECEMBER, 2026", align=centre)
    for name in ("DEDICATION", "ABSTRACT"):
        line(name, "Arial", 13, True)
        line(LOREM, "Georgia", 10)
    line("TABLE OF CONTENTS", bold=True)
    line("Dedication ........ ii")
    line("CHAPTER ONE ........ 9")
    line("1.1 Background to the Study\t9")
    numbers = ("ONE", "TWO", "THREE", "FOUR", "FIVE", "SIX", "SEVEN", "EIGHT", "NINE", "TEN")
    titles = ("INTRODUCTION", "LITERATURE REVIEW", "METHODOLOGY", "RESULTS", "CONCLUSION")
    for c in range(1, chapters + 1):
        line()
        line(f"CHAPTER {numbers[c - 1]}", "Arial", 16, True, (0, 0, 180))
        line(titles[(c - 1) % 5], "Arial", 9)
        line(f"{c}.1 Background to the Study", "Comic Sans MS", 12)
        for n in range(paragraphs):
            line(f"{LOREM * 2} Paragraph {c}-{n}.", ("Calibri", "Arial", "Cambria")[n % 3], 10 + n % 4)
            if n % 2:
                line()
        line(f"{c}.2 Scope", bold=True)
        line(f"**Important:** Table {c}.1 shows the sales for each day.")
        line(f"Table {c}.1: Daily sales in chapter {c}", size=8)
        t = d.add_table(rows=3, cols=3)
        for i, cell in enumerate(x for row in t.rows for x in row.cells):
            cell.text = ("Day", "Cash", "Credit")[i] if i < 3 else str(c * i)
        line(f"{c}.2.1 Details of the scope", "Arial", 12)
        line(LOREM)
        d.add_paragraph().add_run().add_picture(picture(), width=Inches(9))
        line(f"Figure {c}.1: How records move", size=9)
        d.add_paragraph("First point", style="List Bullet")
        d.add_paragraph("Second point", style="List Bullet")
    line("REFERENCES", bold=True)
    line(
        "Bello, K. (2024). Small business records in Nasarawa State. Journal of Trade, 4(2), 11-29. Available from the library."
    )
    line("Musa, A. (2025). Payments in Nigeria. Keffi Press.")
    buffer = io.BytesIO()
    d.save(buffer)
    return buffer.getvalue()
