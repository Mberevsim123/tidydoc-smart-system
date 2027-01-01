from pathlib import Path

from alembic import context

import app.accounts.models
import app.core.audit
import app.data.models
import app.documents.models
import app.letters.models  # noqa: F401 - registers the tables
from app.core.config import get_settings
from app.core.database import Base, Database

url = get_settings().database_url
if url.startswith("sqlite:///"):
    Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)

engine = Database(url).engine
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()
    if engine.dialect.name == "sqlite":
        # SQLite's side file would otherwise keep what a migration has just encrypted or removed.
        connection.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
engine.dispose()
