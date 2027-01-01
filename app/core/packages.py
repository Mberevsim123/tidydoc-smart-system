"""Checks shared by every upload that is really a zip file (.docx, .xlsx)."""

from __future__ import annotations

import zipfile
from dataclasses import dataclass

from .errors import AppError

OLD_OFFICE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


@dataclass(frozen=True)
class PackageLimits:
    files: int = 3000
    unpacked: int = 250 * 1024 * 1024
    xml_part: int = 60 * 1024 * 1024


@dataclass(frozen=True)
class PackageWording:
    too_large: str
    damaged: str
    macros: str


def check_package(
    package: zipfile.ZipFile, main_type: str, limits: PackageLimits, say: PackageWording
) -> None:
    entries = package.infolist()
    if len(entries) > limits.files or sum(e.file_size for e in entries) > limits.unpacked:
        raise AppError(say.too_large)
    names = [e.filename for e in entries]
    if len(set(names)) != len(names) or any(n.startswith(("/", "\\")) or ".." in n.split("/") for n in names):
        raise AppError(say.damaged)
    if any("vbaproject" in n.lower() or "/activex/" in n.lower() for n in names):
        raise AppError(say.macros)
    if main_type not in package.read("[Content_Types].xml").decode("utf-8", "replace"):
        raise AppError(say.damaged)
