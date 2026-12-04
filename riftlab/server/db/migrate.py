"""Apply and inspect server migrations."""
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory

LOCATION = str(Path(__file__).resolve().parents[1] / "migrations").replace("%", "%%")


def _config(connection=None):
    config = Config()
    config.set_main_option("script_location", LOCATION)
    if connection is not None:
        config.attributes["connection"] = connection
    return config


def head():
    return ScriptDirectory.from_config(_config()).get_current_head()


def current(database):
    with database.read() as connection:
        return MigrationContext.configure(connection, opts={"version_table": "server_alembic_version"}).get_current_revision()


def upgrade(database):
    with database.transaction() as connection:
        command.upgrade(_config(connection), "head")
    return current(database)
