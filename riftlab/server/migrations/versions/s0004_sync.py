"""M5: automatic match synchronization.

Additive only: creates the tables in ``schema.M5_TABLES``, adds the nullable ``job_queue.dedupe_key`` column and its
partial unique index (at most one queued or running job per key). Existing rows are untouched; existing jobs have no
key and behave exactly as before.
"""
import sqlalchemy as sa
from alembic import op

from riftlab.server.db.schema import M5_TABLES, metadata

revision = "s0004_sync"
down_revision = "s0003_auth"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    metadata.create_all(bind=bind, tables=[metadata.tables[name] for name in M5_TABLES])
    columns = {column["name"] for column in sa.inspect(bind).get_columns("job_queue")}
    if "dedupe_key" not in columns:
        op.add_column("job_queue", sa.Column("dedupe_key", sa.String(96), nullable=True))
    where = sa.text("dedupe_key IS NOT NULL AND state IN ('queued', 'running')")
    op.create_index("uq_job_queue_dedupe", "job_queue", ["dedupe_key"], unique=True, if_not_exists=True,
                    postgresql_where=where, sqlite_where=where)


def downgrade():
    raise RuntimeError("Server migrations are forward-only; restore the pre-migration backup instead.")
