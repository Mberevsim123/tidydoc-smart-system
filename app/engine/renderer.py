"""Drives LibreOffice to lay the document out, giving true page numbers, a PDF and previews."""

from __future__ import annotations

import io
import os
import re
import shutil
import signal
import subprocess  # noqa: S404
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium
from pypdf import PdfReader


class RenderError(Exception):
    pass


@dataclass(frozen=True)
class OutlineEntry:
    text: str
    page: int  # 0-based


class Renderer:
    _EXPORT = 'pdf:writer_pdf_Export:{"ExportBookmarks":{"type":"boolean","value":"true"}}'

    def __init__(self, timeout: int = 120, program: str | None = None) -> None:
        self._timeout = timeout
        self._program = program or shutil.which("soffice") or shutil.which("libreoffice") or "soffice"

    def to_pdf(self, docx: bytes) -> bytes:
        """Runs in a throw-away profile so that jobs cannot see or affect each other."""
        with tempfile.TemporaryDirectory(prefix="tidydoc-") as folder:
            source = Path(folder) / "document.docx"
            source.write_bytes(docx)
            command = [self._program, f"-env:UserInstallation=file://{folder}/profile", "--headless",
                       "--norestore", "--nolockcheck", "--convert-to", self._EXPORT, "--outdir", folder,
                       str(source)]  # fmt: skip
            environment = {"PATH": os.environ.get("PATH", ""), "HOME": folder, "LANG": "C.UTF-8"}
            process = subprocess.Popen(  # noqa: S603 - fixed argument list, no shell
                command,
                env=environment,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
            try:
                _, errors = process.communicate(timeout=self._timeout)
            except subprocess.TimeoutExpired as error:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate()
                raise RenderError("Laying out the document took too long") from error
            except BaseException:  # the worker's own time limit: never leave LibreOffice running behind
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
                raise
            target = source.with_suffix(".pdf")
            if not target.exists():
                raise RenderError(f"LibreOffice produced no PDF: {errors.decode(errors='replace')[:300]}")
            return target.read_bytes()

    @staticmethod
    def outline(pdf: bytes) -> list[OutlineEntry]:
        reader = PdfReader(io.BytesIO(pdf))
        entries: list[OutlineEntry] = []

        def visit(items: list) -> None:
            for item in items:
                if isinstance(item, list):
                    visit(item)
                else:
                    page = reader.get_destination_page_number(item)
                    entries.append(OutlineEntry(re.sub(r"\s+", " ", str(item.title)).strip(), page or 0))

        visit(reader.outline)
        return entries

    @staticmethod
    def page_count(pdf: bytes) -> int:
        return len(PdfReader(io.BytesIO(pdf)).pages)

    @staticmethod
    def page_image(pdf: bytes, page: int, width: int = 900) -> bytes:
        document = pdfium.PdfDocument(pdf)
        try:
            sheet = document[page]
            image = sheet.render(scale=width / sheet.get_width()).to_pil()
            buffer = io.BytesIO()
            image.save(buffer, format="PNG", optimize=True)
            return buffer.getvalue()
        finally:
            document.close()
