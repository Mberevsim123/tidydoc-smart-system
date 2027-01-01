"""AES-256-GCM for files and for short texts in the database. All cryptography comes from `cryptography`.

A sealed file looks like this:

    magic (4) | master key version (2) | nonce (12) | sealed data key (48) | nonce prefix (7) | chunk | chunk | ...

Each file has its own random data key. Every chunk carries its position and whether it is the last one, so chunks
cannot be changed, reordered, removed or added. The identity (owner, job and file name) is authenticated too, so one
file cannot stand in for another.
"""

from __future__ import annotations

import base64
import binascii
import os
import struct
from collections.abc import Iterator
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .keys import KEY_BYTES, MasterKeys

CHUNK = 256 * 1024
NONCE = 12
TAG = 16


class SealBroken(Exception):
    """Changed, swapped, cut short, or sealed with a key we do not have."""


def _subkeys(keys: MasterKeys, purpose: bytes) -> dict[int, AESGCM]:
    """One master key never does two jobs: each purpose gets its own key derived from it."""
    return {
        version: AESGCM(HKDF(SHA256(), KEY_BYTES, salt=None, info=b"tidydoc/1/" + purpose).derive(key))
        for version, key in keys.by_version.items()
    }


def derive_secret(keys: MasterKeys, purpose: bytes) -> bytes:
    """For hashing names (such as email addresses) that must not be readable or guessable elsewhere."""
    return HKDF(SHA256(), KEY_BYTES, salt=None, info=b"tidydoc/1/" + purpose).derive(
        keys.by_version[keys.current]
    )


class FileCipher:
    MAGIC = b"TDE1"
    _HEAD = struct.Struct(f">4sH{NONCE}s{KEY_BYTES + TAG}s7s")

    def __init__(self, keys: MasterKeys) -> None:
        self.current = keys.current
        self._wrapping = _subkeys(keys, b"files")

    def seal(self, source: BinaryIO, target: BinaryIO, identity: str) -> None:
        data_key, prefix = AESGCM.generate_key(256), os.urandom(7)
        target.write(self._head(data_key, prefix, identity))
        cipher, position = AESGCM(data_key), 0
        chunk = source.read(CHUNK)
        while True:
            following = source.read(CHUNK) if len(chunk) == CHUNK else b""
            last = not following
            target.write(cipher.encrypt(self._nonce(prefix, position, last), chunk, self._about(identity)))
            if last:
                return
            chunk, position = following, position + 1

    def open(self, source: BinaryIO, identity: str) -> Iterator[bytes]:
        """Yields verified chunks. Only a full run without SealBroken proves that nothing is missing."""
        data_key, prefix = self._read_head(source, identity)
        cipher, position = AESGCM(data_key), 0
        chunk = source.read(CHUNK + TAG)
        while True:
            following = source.read(CHUNK + TAG) if len(chunk) == CHUNK + TAG else b""
            try:
                yield cipher.decrypt(
                    self._nonce(prefix, position, not following), chunk, self._about(identity)
                )
            except InvalidTag:
                raise SealBroken("content") from None
            if not following:
                return
            chunk, position = following, position + 1

    def version_of(self, source: BinaryIO) -> int:
        head = source.read(self._HEAD.size)
        if len(head) != self._HEAD.size or head[:4] != self.MAGIC:
            raise SealBroken("header")
        return self._HEAD.unpack(head)[1]

    def reseal(self, source: BinaryIO, target: BinaryIO, identity: str) -> None:
        """Protects the data key with the current master key. The content itself is copied as it is."""
        data_key, prefix = self._read_head(source, identity)
        target.write(self._head(data_key, prefix, identity))
        while chunk := source.read(CHUNK):
            target.write(chunk)

    def _head(self, data_key: bytes, prefix: bytes, identity: str) -> bytes:
        nonce = os.urandom(NONCE)
        sealed = self._wrapping[self.current].encrypt(nonce, data_key, self._about(identity))
        return self._HEAD.pack(self.MAGIC, self.current, nonce, sealed, prefix)

    def _read_head(self, source: BinaryIO, identity: str) -> tuple[bytes, bytes]:
        head = source.read(self._HEAD.size)
        if len(head) != self._HEAD.size or head[:4] != self.MAGIC:
            raise SealBroken("header")
        _, version, nonce, sealed, prefix = self._HEAD.unpack(head)
        if version not in self._wrapping:
            raise SealBroken("unknown key version")
        try:
            return self._wrapping[version].decrypt(nonce, sealed, self._about(identity)), prefix
        except InvalidTag:
            raise SealBroken("key or identity") from None

    def _about(self, identity: str) -> bytes:
        return self.MAGIC + identity.encode()

    @staticmethod
    def _nonce(prefix: bytes, position: int, last: bool) -> bytes:
        return prefix + struct.pack(">IB", position, last)


class TextCipher:
    """For single values in the database. ``purpose`` names the column, so values cannot move between columns."""

    def __init__(self, keys: MasterKeys) -> None:
        self._current = keys.current
        self._ciphers = _subkeys(keys, b"text")

    def seal(self, text: str, purpose: str) -> str:
        nonce = os.urandom(NONCE)
        sealed = self._ciphers[self._current].encrypt(nonce, text.encode(), purpose.encode())
        return f"{self._current}.{base64.b64encode(nonce + sealed).decode()}"

    def open(self, token: str, purpose: str) -> str:
        version, _, body = token.partition(".")
        cipher = self._ciphers.get(int(version)) if version.isascii() and version.isdigit() else None
        if cipher is None:
            raise SealBroken("unknown key version")
        try:
            raw = base64.b64decode(body, validate=True)
            return cipher.decrypt(raw[:NONCE], raw[NONCE:], purpose.encode()).decode()
        except (InvalidTag, binascii.Error, ValueError):
            raise SealBroken("text") from None

    def is_current(self, token: str) -> bool:
        return token.startswith(f"{self._current}.")
