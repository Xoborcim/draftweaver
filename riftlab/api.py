from contextlib import closing

from fastapi import FastAPI

from riftlab.archive import Archive
from riftlab.db import connect


def create_app(settings):
    app = FastAPI(title="RiftLab local archive")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/coverage")
    def coverage():
        with closing(connect(settings.database, read_only=True)) as db:
            return Archive(db, settings).coverage()

    return app
