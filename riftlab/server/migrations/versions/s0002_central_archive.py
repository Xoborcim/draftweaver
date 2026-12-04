"""M2 central archive: synchronization metadata, Duo and Team Lab data, resumable imports, derived caches.

Creates the tables listed in ``schema.M2_TABLES`` and an index that speeds up per-match participant lookups. Existing
M1 tables and rows are untouched, so a staging database migrated to s0001 upgrades in place.
"""
from alembic import op

from riftlab.server.db.schema import M2_TABLES, metadata

revision = "s0002_central_archive"
down_revision = "s0001_baseline"
branch_labels = None
depends_on = None


def upgrade():
    metadata.create_all(bind=op.get_bind(), tables=[metadata.tables[name] for name in M2_TABLES])
    op.create_index("ix_archive_resources_status", "archive_resources", ["kind", "status", "match_id"], if_not_exists=True)
    op.create_index("ix_archive_discoveries_ordinal", "archive_discoveries", ["puuid", "region", "ordinal"], if_not_exists=True)


def downgrade():
    raise RuntimeError("Server migrations are forward-only; restore the pre-migration backup instead.")
