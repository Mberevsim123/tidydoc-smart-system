from collections.abc import Iterator
from datetime import UTC, datetime

from fastapi import Request
from sqlalchemy import DateTime, Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.types import TypeDecorator

from .crypto import TextCipher


class Base(DeclarativeBase):
    pass


class UtcDateTime(TypeDecorator):
    """Keeps dates timezone-aware on databases that forget the zone (SQLite)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_result_value(self, value, dialect):  # noqa: ANN001, ANN201
        return value.replace(tzinfo=UTC) if value and value.tzinfo is None else value


def now() -> datetime:
    return datetime.now(UTC)


class Database:
    def __init__(self, url: str, texts: TextCipher | None = None) -> None:
        """``texts`` opens the encrypted columns. Leave it out where none are used."""
        sqlite = url.startswith("sqlite")
        self.engine: Engine = create_engine(
            url,
            pool_pre_ping=True,
            hide_parameters=True,  # errors must not repeat what a user typed
            connect_args={"check_same_thread": False, "timeout": 15} if sqlite else {},
        )
        self.engine.dialect.text_cipher = texts
        if sqlite:

            @event.listens_for(self.engine, "connect")
            def _prepare(connection, _):  # noqa: ANN001, ANN202
                connection.execute("PRAGMA foreign_keys=ON")
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute("PRAGMA secure_delete=ON")  # deleted data is overwritten, not just hidden

        self.session = sessionmaker(self.engine, expire_on_commit=False)


def get_session(request: Request) -> Iterator[Session]:
    with request.app.state.database.session() as session:
        yield session
