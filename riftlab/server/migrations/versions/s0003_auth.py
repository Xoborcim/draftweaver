"""M3: identity, sessions, groups, League account associations and audit events.

Additive only: creates the tables in ``schema.M3_TABLES`` with their indexes. No existing table or row changes, and
nothing is backfilled, so after this revision no imported archive is visible to any user until the operator attaches
it to a group (docs/selfhosted/11-m3-design.md §7, §12).
"""
from riftlab.server.db.schema import M3_TABLES, metadata

from alembic import op

revision = "s0003_auth"
down_revision = "s0002_central_archive"
branch_labels = None
depends_on = None


def upgrade():
    metadata.create_all(bind=op.get_bind(), tables=[metadata.tables[name] for name in M3_TABLES])


def downgrade():
    raise RuntimeError("Server migrations are forward-only; restore the pre-migration backup instead.")
