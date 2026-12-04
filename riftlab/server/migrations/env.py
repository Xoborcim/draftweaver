"""Alembic environment for the server database (PostgreSQL or SQLite). Separate from the desktop archive line."""
from alembic import context

from riftlab.server.db.schema import metadata

connection = context.config.attributes["connection"]
context.configure(connection=connection, target_metadata=metadata, render_as_batch=connection.dialect.name == "sqlite",
                  compare_type=True, version_table="server_alembic_version")
with context.begin_transaction():
    context.run_migrations()
