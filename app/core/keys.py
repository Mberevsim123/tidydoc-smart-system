"""The master keys: read from the environment, checked, and never written to a log, the database or the code."""

from __future__ import annotations

import base64
import binascii
import logging
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from .config import Settings, SettingsProblem

log = logging.getLogger("tidydoc")
KEY_BYTES = 32
MAX_VERSION = 65_535
HINT = "Create one with: python -m app.cli new-key"


class KeyProblem(SettingsProblem):
    """The server must not run with these keys. The message never contains the key itself."""


@dataclass(frozen=True, repr=False)
class MasterKeys:
    """The first key protects everything new. The others can still open what they once protected."""

    current: int
    by_version: dict[int, bytes]

    def __repr__(self) -> str:
        return f"MasterKeys(current={self.current}, versions={sorted(self.by_version)})"

    @classmethod
    def parse(cls, text: str) -> MasterKeys:
        """Reads "2:<key>,1:<key>"."""
        found: dict[int, bytes] = {}
        for part in filter(None, (p.strip() for p in text.split(","))):
            version, colon, encoded = part.partition(":")
            if not colon or not version.isascii() or not version.isdigit():
                raise KeyProblem("TIDYDOC_MASTER_KEYS must look like 1:<key>. " + HINT)
            number = int(version)
            if not 1 <= number <= MAX_VERSION or number in found:
                raise KeyProblem("Every master key needs its own number, starting from 1.")
            found[number] = cls._decode(number, encoded)
        if not found:
            raise KeyProblem("TIDYDOC_MASTER_KEYS is not set. " + HINT)
        if len(set(found.values())) != len(found):
            raise KeyProblem("The same master key is listed twice under different numbers.")
        return cls(next(iter(found)), found)

    @staticmethod
    def _decode(number: int, encoded: str) -> bytes:
        try:
            key = base64.b64decode(encoded, altchars=b"-_", validate=True)
        except (binascii.Error, ValueError):
            key = b""
        # 32 random bytes practically never repeat this much; typed words, zeros and patterns do.
        if len(key) != KEY_BYTES or len(set(key)) < 20 or encoded.rstrip("=").isalpha():
            raise KeyProblem(f"Master key {number} is too weak or damaged. " + HINT)
        return key

    @staticmethod
    def generate(version: int = 1) -> str:
        while True:
            entry = f"{version}:{base64.urlsafe_b64encode(secrets.token_bytes(KEY_BYTES)).decode()}"
            try:
                MasterKeys.parse(entry)
            except KeyProblem:  # a random key that happens to look weak: draw again
                continue
            return entry


def load_keys(settings: Settings) -> MasterKeys:
    given = settings.master_keys.get_secret_value()
    if given or settings.production:
        return MasterKeys.parse(given)
    return MasterKeys.parse(_development_key(settings.storage_dir.parent / "development.key"))


def _development_key(path: Path) -> str:
    """So that the app starts with one command on a laptop. Production never gets here."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        # Created complete and in one step, so that two processes starting together agree on one key.
        draft = path.with_name(f"{path.name}.{secrets.token_hex(4)}")
        descriptor = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as file:
            file.write(MasterKeys.generate())
        try:
            os.link(draft, path)
            log.warning("development only: created an encryption key in %s", path)
        finally:
            draft.unlink()
    except FileExistsError:
        pass
    return path.read_text().strip()
