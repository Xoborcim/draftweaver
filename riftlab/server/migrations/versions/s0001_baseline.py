"""Server baseline: settings, worker heartbeat, job queue, import batches and archive tables.

The baseline creates the tables declared in ``riftlab.server.db.schema`` at the time of this revision. Any later
schema change needs a new explicit revision; ``tests/test_server_m1.py`` fails when the declared schema and the
migrated database drift apart.
"""
from alembic import op

from riftlab.server.db.schema import BASELINE_TABLES, metadata

revision = "s0001_baseline"
down_revision = None
branch_labels = ("server",)
depends_on = None


def upgrade():
    # Only the tables that existed at this revision; later tables belong to later revisions.
    metadata.create_all(bind=op.get_bind(), tables=[metadata.tables[name] for name in BASELINE_TABLES])


def downgrade():
    raise RuntimeError("Server migrations are forward-only; restore the pre-migration backup instead.")
