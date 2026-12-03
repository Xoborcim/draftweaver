from alembic import op

from riftlab.duo_schema import DDL


revision = "0002_duo"
down_revision = "0001_history"
branch_labels = None
depends_on = None


def upgrade():
    for statement in DDL.split(";"):
        if statement.strip():
            op.execute(statement)


def downgrade():
    raise RuntimeError("Archive migrations are forward-only.")
