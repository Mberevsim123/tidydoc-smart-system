import io
import re

import pypdfium2 as pdfium
import pytest
from docx import Document
from pypdf import PdfReader

from app.engine.pipeline import DocumentFormatter
from app.engine.renderer import Renderer
from app.spec.interpreter import RuleInterpreter


class Formatted:
    """A formatted result with a few reading helpers for tests."""

    def __init__(self, result):
        self.result = result
        self.report = result.report
        self.doc = Document(io.BytesIO(result.docx))
        self.pages = [p.extract_text() for p in PdfReader(io.BytesIO(result.pdf)).pages]

    def style_of(self, text):
        return next(p.style.name for p in self.doc.paragraphs if p.text.strip().startswith(text))

    def footers(self):
        """What stands in the bottom inch of each page, wherever the PDF happens to store it."""
        document = pdfium.PdfDocument(self.result.pdf)
        try:
            return [page.get_textpage().get_text_bounded(top=72).strip() for page in document]
        finally:
            document.close()

    def contents(self, title="TABLE OF CONTENTS"):
        """(entry, printed page) pairs exactly as a reader sees them."""
        found, on = [], False
        for page in self.pages:
            if title in page:
                on = True
            elif on and (not re.search(r"\.{4,}", page) or "LIST OF" in page):
                break
            if on:
                found += re.findall(r"^\s*(.+?)\.{2,}\s*(\w+)\s*$", page, flags=re.M)
        return found


@pytest.fixture(scope="session")
def engine():
    return DocumentFormatter(Renderer())


@pytest.fixture(scope="session")
def tidy(engine):
    def run(content, instructions="Times New Roman 12", extension=None):
        spec = RuleInterpreter().interpret(instructions).spec
        if isinstance(content, str):
            return Formatted(engine.format(content.encode(), extension or ".txt", spec))
        return Formatted(engine.format(content, ".docx", spec))

    return run
