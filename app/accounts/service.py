from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..core.database import now
from ..core.errors import AppError, Conflict, NotSignedIn
from .models import LoginSession, User

_hasher = PasswordHasher()
_DUMMY_HASH = _hasher.hash("no such account")
MIN_PASSWORD = 10
COMMON_PASSWORDS = {
    "password", "password1", "password123", "1234567890", "12345678910", "qwertyuiop", "iloveyou123",
    "nigeria123", "1111111111", "0123456789", "abcdefghij",
}  # fmt: skip


class AccountService:
    def __init__(self, session: Session, session_days: int = 14) -> None:
        self._db = session
        self._lifetime = timedelta(days=session_days)

    def register(self, email: str, name: str, password: str) -> User:
        self._check_strength(password, email)
        user = User(email=self._normalise(email), name=name.strip(), password_hash=_hasher.hash(password))
        self._db.add(user)
        try:
            self._db.commit()
        except IntegrityError as error:
            self._db.rollback()
            raise Conflict("An account with this email already exists. Please sign in.") from error
        return user

    def authenticate(self, email: str, password: str) -> User:
        user = self._db.scalar(select(User).where(User.email == self._normalise(email)))
        # Always do the same work, so timing does not reveal which emails have accounts.
        valid = self._matches(user.password_hash if user else _DUMMY_HASH, password)
        if not user or not valid or not user.is_active:
            raise NotSignedIn("The email or password is not correct.")
        if _hasher.check_needs_rehash(user.password_hash):
            user.password_hash = _hasher.hash(password)
            self._db.commit()
        return user

    def open_session(self, user: User) -> str:
        token = secrets.token_urlsafe(32)
        self._db.execute(delete(LoginSession).where(LoginSession.expires_at < now()))
        self._db.add(
            LoginSession(token_hash=self._digest(token), user_id=user.id, expires_at=now() + self._lifetime)
        )
        self._db.commit()
        return token

    def user_for(self, token: str | None) -> User:
        if token:
            found = self._db.execute(
                select(User, LoginSession).join(LoginSession, LoginSession.user_id == User.id)
                .where(LoginSession.token_hash == self._digest(token))
            ).first()  # fmt: skip
            if found and found[0].is_active and found[1].expires_at > now():
                return found[0]
        raise NotSignedIn("Please sign in to continue.")

    def close_session(self, token: str | None) -> None:
        if token:
            self._db.execute(delete(LoginSession).where(LoginSession.token_hash == self._digest(token)))
            self._db.commit()

    def change_password(self, user: User, current: str, new: str) -> None:
        """Signs every device out, including any that should not have been signed in."""
        self.confirm_password(user, current)
        self.set_password(user, new)

    def set_password(self, user: User, new: str) -> None:
        self._check_strength(new, user.email)
        user.password_hash = _hasher.hash(new)
        self._db.execute(delete(LoginSession).where(LoginSession.user_id == user.id))
        self._db.commit()

    def confirm_password(self, user: User, password: str) -> None:
        if not self._matches(user.password_hash, password):
            raise AppError("Your current password is not correct.")

    @staticmethod
    def _matches(stored: str, password: str) -> bool:
        try:
            return _hasher.verify(stored, password)
        except (VerificationError, InvalidHashError):
            return False

    @staticmethod
    def _check_strength(password: str, email: str) -> None:
        lowered = password.lower()
        if lowered in COMMON_PASSWORDS or len(set(password)) < 5 or lowered == email.lower():
            raise AppError("That password is too easy to guess. Try three or four random words.")

    @staticmethod
    def _normalise(email: str) -> str:
        return email.strip().lower()

    @staticmethod
    def _digest(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()
