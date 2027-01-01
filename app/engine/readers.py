"""Turn any supported input into one in-memory Word document."""

from __future__ import annotations

import io
import re
from typing import Protocol

from docx import Document
from docx.document import Document as WordDocument
from docx.oxml.ns import qn

from .ooxml import new_paragraph

SPECIAL = re.compile(r"^\s*(?:#{1,6}\s|[-*•●▪◦‣]\s|\d+(?:\.\d+)*[.)]?\s|[a-z][.)]\s|>|\||`{3}|-{3,}$)", re.I)
WRAPPED_LINE = 60  # shorter lines are treated as deliberate line breaks


class Reader(Protocol):
    plain_text: bool

    def read(self, content: bytes) -> WordDocument: ...


class DocxReader:
    plain_text = False

    def read(self, content: bytes) -> WordDocument:
        return Document(io.BytesIO(content))


class TextReader:
    """Plain text or Markdown. Markup is left in place: the cleaner handles it for all inputs."""

    plain_text = True

    def read(self, content: bytes) -> WordDocument:
        document = Document()
        for zoom in document.settings.element.iter(qn("w:zoom")):
            zoom.set(qn("w:percent"), "100")  # missing from the library's blank template
        section = document.element.body[-1]  # w:sectPr always closes the body
        for line in self._paragraphs(decode(content)):
            section.addprevious(new_paragraph(line))
        return document

    def _paragraphs(self, text: str) -> list[str]:
        result: list[str] = []
        open_paragraph = in_code = False
        for line in self._tabs_to_tables(text.splitlines()):
            fence = line.lstrip().startswith("```")
            if not line.strip():
                open_paragraph = False
                if in_code:
                    result.append("")
                continue
            previous = result[-1] if result else ""
            joins = (open_paragraph and not in_code and not SPECIAL.match(line)
                     and len(previous.rsplit("\n", 1)[-1]) >= WRAPPED_LINE
                     and not re.match(r"^\s*[#|>]", previous))  # fmt: skip
            if joins:
                result[-1] = f"{previous.rstrip()} {line.strip()}"
            else:
                result.append(line.rstrip())
            in_code ^= fence
            open_paragraph = True
        return result

    @staticmethod
    def _tabs_to_tables(lines: list[str]) -> list[str]:
        """Tables copied out of a web page arrive as tab-separated lines."""
        output: list[str] = []
        index = 0
        while index < len(lines):
            tabs = lines[index].strip("\n").count("\t") if lines[index].strip() else 0
            end = index
            while tabs and end < len(lines) and lines[end].count("\t") == tabs:
                end += 1
            dotted = any("..." in x or "…" in x for x in lines[index:end])
            if end - index >= 2 and not dotted and not lines[index].startswith("\t"):
                rows = ["|" + "|".join(c.strip().replace("|", "\\|") for c in x.split("\t")) + "|"
                        for x in lines[index:end]]  # fmt: skip
                output += [rows[0], "|" + "---|" * (tabs + 1), *rows[1:], ""]
                index = end
            else:
                output.append(lines[index])
                index += 1
        return output


def decode(content: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16" if content[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8"):
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = content.decode("cp1252", errors="replace")
    # Control characters are not allowed in XML.
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", text)


def reader_for(extension: str) -> Reader:
    return DocxReader() if extension == ".docx" else TextReader()
