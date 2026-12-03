from alembic import op

from riftlab.schema import DDL

revision = "0001_history"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    for statement in DDL.split(";"):
        if statement.strip():
            op.execute(statement)


def downgrade():
    raise RuntimeError("Archive migrations are forward-only.")
