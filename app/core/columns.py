"""Database columns that are encrypted on the way in and decrypted on the way out."""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator

from .crypto import SealBroken, TextCipher
from .errors import Refused

log = logging.getLogger("tidydoc.security")


class EncryptedText(TypeDecorator):
    """``purpose`` is authenticated with the value. Changing it later makes old values unreadable."""

    impl = Text
    cache_ok = True

    def __init__(self, purpose: str) -> None:
        super().__init__()
        self.purpose = purpose

    def process_bind_param(self, value: Any, dialect: Any) -> str | None:
        return None if value is None else self._cipher(dialect).seal(self._dump(value), self.purpose)

    def process_result_value(self, value: str | None, dialect: Any) -> Any:
        if value is None:
            return None
        try:
            return self._load(self._cipher(dialect).open(value, self.purpose))
        except SealBroken as error:
            log.warning("database value refused: column=%s reason=%s", self.purpose, error)
            raise Refused from None

    @staticmethod
    def _cipher(dialect: Any) -> TextCipher:
        return dialect.text_cipher  # placed there by Database, so that two apps never share a key by accident

    def _dump(self, value: Any) -> str:
        return value

    def _load(self, text: str) -> Any:
        return text


class EncryptedJson(EncryptedText):
    cache_ok = True

    def _dump(self, value: Any) -> str:
        return json.dumps(value, ensure_ascii=False)

    def _load(self, text: str) -> Any:
        return json.loads(text)
