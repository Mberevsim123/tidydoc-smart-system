from pathlib import Path

from alembic import context

import app.accounts.models
import app.documents.models  # noqa: F401 - registers the tables
from app.core.config import get_settings
from app.core.database import Base, Database

url = get_settings().database_url
if url.startswith("sqlite:///"):
    Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)

with Database(url).engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()
