"""encrypt document names and reports; note which files are encrypted"""

import sqlalchemy as sa
from alembic import op

from app.core.config import get_settings
from app.core.crypto import TextCipher
from app.core.keys import load_keys

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

PURPOSES = {"name": "job.name", "report": "documents.report"}
documents = sa.table("documents", sa.column("id"), sa.column("name", sa.Text), sa.column("report", sa.Text))


def _rewrite(change) -> None:  # noqa: ANN001
    connection = op.get_bind()
    for job_id, *values in connection.execute(sa.select(documents)).all():
        changed = {
            column: None if value in (None, "null") else change(value, purpose)
            for (column, purpose), value in zip(PURPOSES.items(), values, strict=True)
        }
        connection.execute(sa.update(documents).where(documents.c.id == job_id).values(**changed))


def upgrade() -> None:
    cipher = TextCipher(load_keys(get_settings()))  # first, so that a missing key stops us before any change
    with op.batch_alter_table("documents") as batch_op:
        # Documents that exist already have readable files; they expire within a day.
        batch_op.add_column(sa.Column("sealed", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch_op.add_column(sa.Column("fingerprint", sa.String(length=64), nullable=True))
        batch_op.alter_column("name", existing_type=sa.String(160), type_=sa.Text(), existing_nullable=False)
        batch_op.alter_column(
            "report", existing_type=sa.JSON(), type_=sa.Text(), existing_nullable=True,
            postgresql_using="report::text",
        )  # fmt: skip
    _rewrite(cipher.seal)


def downgrade() -> None:
    """Encrypted files stay encrypted: the older version cannot open them, and they expire within a day."""
    cipher = TextCipher(load_keys(get_settings()))
    _rewrite(cipher.open)
    with op.batch_alter_table("documents") as batch_op:
        batch_op.alter_column(
            "report", existing_type=sa.Text(), type_=sa.JSON(), existing_nullable=True,
            postgresql_using="report::json",
        )  # fmt: skip
        batch_op.alter_column("name", existing_type=sa.Text(), type_=sa.String(160), existing_nullable=False)
        batch_op.drop_column("fingerprint")
        batch_op.drop_column("sealed")
