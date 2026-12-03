from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3


@contextmanager
def sync_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path.with_suffix(".sync.sqlite3"), timeout=0)) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY:
                raise RuntimeError("Another RiftLab synchronization is using this database.") from None
            raise
        yield


def migrate(path: Path):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine
    from sqlalchemy.engine import URL

    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(URL.create("sqlite", database=str(path)))
    try:
        with engine.connect() as connection:
            # Explicitly begin a DB transaction before Alembic issues SQLite DDL.
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            config = Config()
            config.set_main_option("script_location", str(Path(__file__).with_name("migrations")).replace("%", "%%"))
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            connection.commit()
    finally:
        engine.dispose()


def connect(path: Path, *, read_only=False):
    target = path.resolve().as_uri() + "?mode=ro" if read_only else path
    connection = sqlite3.connect(target, uri=read_only, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    if read_only:
        connection.execute("BEGIN")
    else:
        connection.execute("PRAGMA journal_mode=WAL")
    return connection
