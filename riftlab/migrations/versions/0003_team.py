from alembic import op


revision = "0003_team"
down_revision = "0002_duo"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE team_members (
            member_id TEXT PRIMARY KEY, owner_puuid TEXT NOT NULL, owner_region TEXT NOT NULL,
            member_puuid TEXT NOT NULL, member_region TEXT NOT NULL, role_locks TEXT NOT NULL DEFAULT '[]',
            excluded_roles TEXT NOT NULL DEFAULT '[]', preferred_roles TEXT NOT NULL DEFAULT '[]',
            UNIQUE(owner_puuid,owner_region,member_puuid,member_region),
            FOREIGN KEY(owner_puuid,owner_region) REFERENCES accounts(puuid,region),
            FOREIGN KEY(member_puuid,member_region) REFERENCES accounts(puuid,region)
        )
    """)
    op.execute("""
        CREATE TABLE team_owner_preferences (
            owner_puuid TEXT NOT NULL, owner_region TEXT NOT NULL, role_locks TEXT NOT NULL,
            excluded_roles TEXT NOT NULL, preferred_roles TEXT NOT NULL, PRIMARY KEY(owner_puuid,owner_region),
            FOREIGN KEY(owner_puuid,owner_region) REFERENCES accounts(puuid,region)
        )
    """)
    op.execute("""
        CREATE TABLE official_rank_observations (
            member_id TEXT NOT NULL REFERENCES team_members, queue_id INTEGER NOT NULL,
            tier TEXT NOT NULL, division TEXT NOT NULL, observed_at_ms INTEGER NOT NULL,
            PRIMARY KEY(member_id,queue_id,observed_at_ms)
        )
    """)


def downgrade():
    raise RuntimeError("Archive migrations are forward-only.")
