from __future__ import annotations

import hashlib
import hmac

from pydantic import ValidationError

from ..core.cache import Cache
from ..spec.interpreter import Interpreter
from ..spec.models import FormatSpec, Interpretation

DAY = 86_400


class CachedInterpreter:
    """Remembers what the AI service answered. The rules take two milliseconds and are never cached."""

    def __init__(self, rules: Interpreter, assisted: Interpreter, cache: Cache, secret: bytes) -> None:
        self._rules = rules
        self._assisted = assisted
        self._cache = cache
        self._secret = secret

    def interpret(self, text: str, base: FormatSpec | None = None) -> Interpretation:
        plain = self._rules.interpret(text, base)
        if not plain.not_understood:
            return plain
        key = self._key(text, base)
        if found := self._cache.get(key):
            try:
                return Interpretation.model_validate_json(found)
            except ValidationError:  # written by an older version
                self._cache.delete(key)
        reading = self._assisted.interpret(text, base)
        if reading != plain:  # equal means that the service was of no help, perhaps only for a moment
            self._cache.set(key, reading.model_dump_json(), DAY)
        return reading

    def _key(self, text: str, base: FormatSpec | None) -> str:
        about = f"{base.model_dump_json() if base else ''}\n{text}"
        return "reading:" + hmac.new(self._secret, about.encode(), hashlib.sha256).hexdigest()
