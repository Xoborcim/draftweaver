"""M2 job kinds: archive import, derived analytics, analytics warm-up and backups.

All four are expensive and listed in ``EXCLUSIVE_KINDS``, so at most one runs at a time on the dual-core host, and
all run at bulk priority, so the worker's load and memory gate pauses them before urgent work suffers. Every
handler checks for cancellation between bounded batches and is safe to rerun: imports resume from recorded
progress, derivation skips matches whose fingerprints are current, and a failed backup leaves earlier recovery
points untouched.

Payloads never carry paths outside the configured directories, secrets or private notes.
"""

from __future__ import annotations

from pathlib import Path
import tempfile

PRIORITIES = {"archive_import": 6, "derive_analytics": 6, "analytics_warm": 7, "backup": 8}
WARM_KINDS = (("analytics", {}), ("history", {}), ("duo", {}), ("team_groups", {}))


class JobRejected(NotImplementedError):
    """Configuration or payload problem: fail immediately instead of retrying."""


def _owner(payload):
    from riftlab.server.analytics_service import owner_settings
    riot_id = payload.get("riot_id")
    if not riot_id or "#" not in riot_id:
        raise JobRejected("Payload needs the owner's riot_id (Name#TAG).")
    return owner_settings(riot_id, payload.get("region", "americas"), payload.get("platform", "NA1"))


def _inside(directory, name):
    if directory is None:
        raise JobRejected("This server has no import directory configured.")
    base = Path(directory).resolve()
    path = (base / str(name)).resolve()
    if base not in path.parents or not path.is_file():
        raise JobRejected("The import source must be an existing file inside the import directory.")
    return path


def _workdir(config, name):
    base = config.work_dir or Path(tempfile.gettempdir())
    path = Path(base) / name
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def archive_import(worker, job):
    from riftlab.server.archive_import import ImportCancelled, import_archive
    payload = job["payload"] or {}
    source = _inside(worker.config.import_dir, payload.get("source"))
    settings = _owner(payload) if payload.get("riot_id") else None
    try:
        report = import_archive(source, worker.database, _workdir(worker.config, "import"), settings=settings,
                                chunk_rows=int(payload.get("chunk_rows", 2000)),
                                cancel=lambda: worker.cancel_requested(job["id"]))
    except ImportCancelled:
        from riftlab.server.worker import CANCELLED
        return CANCELLED
    return {key: report.get(key) for key in ("status", "source_sha256", "stages", "discrepancies", "seconds",
                                             "batch_id")}


def derive_analytics(worker, job):
    from riftlab.server.analytics_service import ServerDerivedCache
    from riftlab.server.worker import CANCELLED
    payload = job["payload"] or {}
    cancel = lambda: worker.cancel_requested(job["id"])
    result = ServerDerivedCache(worker.database).refresh(_owner(payload), batch=int(payload.get("batch", 25)),
                                                       limit=payload.get("limit"), cancel=cancel)
    return CANCELLED if cancel() else result


def analytics_warm(worker, job):
    from riftlab.server.analytics_service import cached, salt
    from riftlab.server.worker import CANCELLED
    payload = job["payload"] or {}
    settings, key_salt, results = _owner(payload), salt(worker.database), {}
    for kind, params in WARM_KINDS:
        if worker.cancel_requested(job["id"]):
            return CANCELLED
        _, hit = cached(worker.database, settings, kind, params, salt_value=key_salt)
        results[kind] = "hit" if hit else "computed"
    return {"kinds": results}


def backup(worker, job):
    from riftlab.server import backup as backups
    config, payload = worker.config, job["payload"] or {}
    if config.backup_dir is None or config.backup_public_key is None:
        raise JobRejected("Backups need RIFTLAB_BACKUP_DIR and RIFTLAB_BACKUP_PUBLIC_KEY.")
    if not config.backup_public_key.is_file():  # a configuration problem: retrying cannot fix it
        raise JobRejected(f"Backup public key {config.backup_public_key} is missing; provide the operator public key.")
    manifest = backups.create(config.database_url, config.backup_dir, config.environment, config.backup_public_key,
                              workdir=_workdir(config, "backup"), restore_check=payload.get("restore_check", True))
    pruned = backups.prune(config.backup_dir, config.environment) if payload.get("prune", True) else None
    return {"recovery_point": manifest["name"], "dump_bytes": manifest["dump_bytes"],
            "restore_check": manifest.get("restore_check"), "pruned": pruned}


HANDLERS = {"archive_import": archive_import, "derive_analytics": derive_analytics,
            "analytics_warm": analytics_warm, "backup": backup}
