"""Central server backups: consistent PostgreSQL dumps, GPG public-key encryption, verification and isolated restore.

Layout of one recovery point (``<root>/<env>-<YYYYMMDDTHHMMSSZ>/``)::

    db.dump.gpg       pg_dump custom format, encrypted to the configured public key
    config.json.gpg   non-secret server configuration, encrypted
    manifest.json     plaintext metadata only: versions, migration revision, row counts, digests, key fingerprint
    SHA256SUMS        checksums of the three files above
    COMPLETE          written last; a directory without it is not a recovery point

What this module guarantees and what it does not:

* **Consistency.** Row counts and the raw-response digest are computed inside one ``REPEATABLE READ`` transaction
  whose snapshot is exported to ``pg_dump --snapshot``, so the manifest describes exactly the dumped data.
* **Plaintext never reaches backup storage.** The dump is written to a private working directory (a tmpfs in the
  containers), verified, encrypted, then deleted. Backup storage (exFAT, no POSIX permissions) only ever holds
  ciphertext and the plaintext manifest, which contains no credentials, PUUIDs or match data.
* **Restore test before encryption.** The plaintext dump is restored into a new, uniquely named throwaway database on
  the same server, compared with the manifest (row counts, raw-response digest, migration revision), then dropped.
  This proves the dump restores; it never touches the live database.
* **Atomic completion.** Files go to ``.partial-<name>``; after everything is written and synced the directory is
  renamed and ``COMPLETE`` is written last (via a temporary name and rename).
* **Retention (14 daily, 8 weekly, 6 monthly)** runs only after a new recovery point completed and verified, only
  considers complete recovery points, always keeps the newest verified point and never deletes the last remaining
  points because of age alone.
* **Protected recovery points** (pre-migration and milestone checkpoints) carry a ``PROTECTED`` marker. Retention
  never deletes them and they do not occupy daily, weekly or monthly slots. Protection is removed only explicitly
  (``backup unprotect NAME --confirm NAME``); the point then follows ordinary retention from the next prune.
  ``create(protect=...)`` writes the marker before ``COMPLETE``, so no prune can ever see that point unprotected.
* **Upgrade boundaries.** The newest point taken by each earlier server version or schema revision (the last point
  before an upgrade) is kept for ``BOUNDARY_DAYS`` even without a marker. This covers a pre-upgrade point created by an
  older release that could not protect it (M4: 0.7.0 point pruned by a same-day 0.8.0 point).
* **A failed backup deletes nothing.** Retention runs only after the new point completed and verified.
* **Ciphertext verification vs restoration.** ``verify`` (no private key needed) checks ``COMPLETE``, every checksum
  and the OpenPGP structure and recipient. It proves the files are intact and were encrypted to the expected key; it
  does **not** prove they decrypt or restore. Only ``restore`` with the off-server private key proves that, into a new
  isolated database, never over an existing one.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from sqlalchemy import create_engine, func, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from riftlab.server import SERVER_VERSION
from riftlab.server.db import schema

COUNTED = ("archive_accounts", "archive_discoveries", "archive_raw_responses", "archive_resources", "archive_matches",
           "archive_participants", "archive_timeline_frames", "archive_timeline_deaths", "archive_scans",
           "archive_teammate_accounts", "archive_teammate_preferences", "archive_team_members",
           "archive_team_owner_preferences", "archive_official_rank_observations", "archive_import_batches",
           "job_queue")
# M3 identity and M5 sync tables: counted when present (older recovery points predate them). Rate-limit windows are transient.
COUNTED_IF_PRESENT = ("auth_users", "auth_groups", "auth_memberships", "auth_invitations", "auth_devices",
                      "auth_sessions", "auth_audit_events", "league_accounts", "league_account_names",
                      "group_league_accounts", "league_account_links",
                      # M5 synchronization state (locks, rate windows and resource retries are transient, not counted)
                      "sync_accounts", "sync_group_settings", "sync_requests")
RETENTION = {"daily": 14, "weekly": 8, "monthly": 6}
NAME = re.compile(r"^(?P<env>[a-z0-9-]+)-(?P<stamp>\d{8}T\d{6}Z)$")
PROTECTED = "PROTECTED"
BOUNDARY_DAYS = 30
REASON = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._:/()+-]{2,119}$")
SAFE_CONFIG = re.compile(r"^RIFTLAB_(?!.*(?:PASSWORD|SECRET|KEY|TOKEN|PEPPER))[A-Z0-9_]+$")


class BackupError(RuntimeError):
    pass


# ----------------------------------------------------------------------------------------------- helpers
def _tool(name):
    folder = os.environ.get("RIFTLAB_PG_BIN")
    if folder:
        for candidate in (Path(folder) / name, Path(folder) / f"{name}.exe"):
            if candidate.exists():
                return str(candidate)
    found = shutil.which(name)
    if not found:
        raise BackupError(f"{name} not found (set RIFTLAB_PG_BIN or install the PostgreSQL 16 client).")
    return found


def _libpq_env(url):
    """Connection settings for pg_dump/pg_restore through libpq variables; the password never appears in argv."""
    parsed = make_url(url)
    env = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
    env.update({"PGHOST": parsed.host or "localhost", "PGPORT": str(parsed.port or 5432),
                "PGUSER": parsed.username or "", "PGDATABASE": parsed.database or ""})
    if parsed.password:
        env["PGPASSWORD"] = parsed.password
    for key, value in (parsed.query or {}).items():
        if key == "host":
            env["PGHOST"] = value if isinstance(value, str) else value[0]
    return env


def _run(arguments, *, env=None, input_bytes=None):
    result = subprocess.run(arguments, env=env, input=input_bytes, capture_output=True)
    if result.returncode != 0:
        stderr = result.stderr.decode(errors="replace").strip().splitlines()
        relevant = [line for line in stderr if "error" in line.lower() or "fail" in line.lower()]
        message = relevant[-1:] or stderr[-1:] or ["no output"]
        raise BackupError(f"{Path(arguments[0]).name} failed (exit {result.returncode}): {message[0][:300]}")
    return result.stdout


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _fsync(path):
    try:
        with open(path, "rb") as stream:
            os.fsync(stream.fileno())
    except OSError:
        pass  # some filesystems (exFAT through FUSE on some kernels) do not support fsync on read handles


def _engine(url):
    return create_engine(url, poolclass=NullPool)


def facts(connection):
    """Row counts, raw-response digest and migration revision, as seen by ``connection``'s snapshot."""
    present = set(inspect(connection).get_table_names())
    counts = {name: connection.execute(select(func.count()).select_from(schema.metadata.tables[name])).scalar()
              for name in COUNTED + tuple(name for name in COUNTED_IF_PRESENT if name in present)}
    raw = schema.raw_responses
    digest = hashlib.sha256()
    for match_id, kind, sha in connection.execute(select(raw.c.match_id, raw.c.kind, raw.c.sha256)
                                                  .order_by(raw.c.match_id, raw.c.kind, raw.c.sha256)):
        digest.update(f"{match_id}\t{kind}\t{sha}\n".encode())
    revision = connection.execute(text("SELECT version_num FROM server_alembic_version")).scalar()
    return {"counts": counts, "raw_response_digest": digest.hexdigest(), "migration_revision": revision}


_WINDOWS_PATH = re.compile(r"^([A-Za-z]):[/\\]")


def _gpg_arg(value):
    """Development on Windows uses Git's MSYS gpg, which expects /c/... paths. No effect on Linux."""
    value = str(value)
    match = _WINDOWS_PATH.match(value) if os.name == "nt" else None
    return f"/{match.group(1).lower()}/{value[3:]}".replace("\\", "/") if match else value


def _gpg(homedir, *arguments, input_bytes=None, agent=False):
    """Public-key operations (import, encrypt, inspect) never need gpg-agent; only decryption with the off-server
    private key does (``agent=True``)."""
    options = [] if agent else ["--no-autostart"]
    return _run([_tool("gpg"), "--batch", "--no-tty", *options, "--homedir", _gpg_arg(homedir),
                 *[_gpg_arg(argument) for argument in arguments]], input_bytes=input_bytes)


def key_fingerprint(public_key: Path, homedir: Path):
    """Inspect the key file without importing it (no keyring, no gpg-agent). Refuses secret key material and files
    with more than one key. Returns the primary fingerprint and all fingerprints (primary and subkeys)."""
    output = _gpg(homedir, "--with-colons", "--show-keys", str(public_key)).decode()
    records = [line.split(":") for line in output.splitlines()]
    if any(record[0] in ("sec", "ssb") for record in records):
        raise BackupError("The key file contains private key material; the server must hold the public key only.")
    if sum(record[0] == "pub" for record in records) != 1:
        raise BackupError("The public key file must contain exactly one OpenPGP key.")
    fingerprints = [record[9] for record in records if record[0] == "fpr"]
    return fingerprints[0], fingerprints


def _encryption_key_ids(path):
    """Key IDs of the public-key encrypted session key packets at the start of an OpenPGP message (RFC 4880)."""
    ids = []
    with open(path, "rb") as stream:
        data = stream.read(4096)
    position = 0
    while position < len(data):
        header = data[position]
        if not header & 0x80:
            break
        if header & 0x40:  # new format
            tag = header & 0x3F
            first = data[position + 1]
            if first < 192:
                length, start = first, position + 2
            elif first < 224:
                length, start = ((first - 192) << 8) + data[position + 2] + 192, position + 3
            elif first == 255:
                length, start = int.from_bytes(data[position + 2:position + 6], "big"), position + 6
            else:
                break
        else:  # old format
            tag = (header >> 2) & 0x0F
            size = {0: 1, 1: 2, 2: 4}.get(header & 0x03)
            if size is None:
                break
            length, start = int.from_bytes(data[position + 1:position + 1 + size], "big"), position + 1 + size
        if tag != 1:
            break
        body = data[start:start + length]
        if body[:1] == b"\x03":
            ids.append(body[1:9].hex().upper())
        elif body[:1] == b"\x06" and len(body) > 3:  # v6 PKESK: version, key-version-and-fingerprint length
            ids.append(body[3:3 + body[2] - 1].hex().upper()[-16:])
        position = start + length
    return ids


# ----------------------------------------------------------------------------------------------- create
def create(database_url, root: Path, env: str, public_key: Path, *, workdir: Path | None = None, now=None,
           restore_check=True, config=None, protect: str | None = None):
    """Create one encrypted recovery point. Returns the manifest. Raises ``BackupError`` and leaves no recovery point
    (only a ``.partial-`` directory, never a ``COMPLETE`` marker) if any step fails."""
    if protect is not None:
        _check_reason(protect)
    if not re.fullmatch(r"[a-z0-9-]+", env):
        raise BackupError("Environment names use lowercase letters, digits and hyphens.")
    now = now or datetime.now(timezone.utc)
    name = f"{env}-{now.strftime('%Y%m%dT%H%M%SZ')}"
    root = Path(root)
    final = root / name
    if public_key is None or not Path(public_key).is_file():
        raise BackupError(f"Backup public key {public_key} is not a readable file; nothing was written.")
    if final.exists():
        raise BackupError(f"Recovery point {name} already exists.")
    root.mkdir(parents=True, exist_ok=True)
    partial = root / f".partial-{name}"
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir()
    work = Path(tempfile.mkdtemp(prefix="riftlab-backup-", dir=workdir))
    keyring = Path(tempfile.mkdtemp(prefix="riftlab-gpg-", dir=workdir))
    try:
        os.chmod(work, 0o700)
        os.chmod(keyring, 0o700)
        fingerprint, all_fingerprints = key_fingerprint(public_key, keyring)
        dump = work / "db.dump"
        engine = _engine(database_url)
        try:
            with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
                with connection.begin():  # the exported snapshot lives as long as this transaction
                    connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                    snapshot = connection.exec_driver_sql("SELECT pg_export_snapshot()").scalar()
                    described = facts(connection)
                    server_version = connection.exec_driver_sql("SHOW server_version").scalar()
                    _run([_tool("pg_dump"), "--format=custom", "--no-owner", "--no-privileges",
                          f"--snapshot={snapshot}", f"--file={dump}"], env=_libpq_env(database_url))
        finally:
            engine.dispose()
        listing = _run([_tool("pg_restore"), "--list", str(dump)]).decode(errors="replace")
        if "TABLE DATA" not in listing or "archive_raw_responses" not in listing:
            raise BackupError("The dump does not list the expected table data.")
        manifest = {
            "format": 1, "name": name, "environment": env, "created_at": now.isoformat(),
            "server_version": SERVER_VERSION, "postgresql_server": server_version,
            "pg_dump": _run([_tool("pg_dump"), "--version"]).decode().strip(),
            "dump_sha256": sha256_file(dump), "dump_bytes": dump.stat().st_size,
            "encryption": {"type": "OpenPGP public key", "recipient_fingerprint": fingerprint,
                           "key_fingerprints": all_fingerprints},
            "outside_database": "none: raw Riot responses are stored in PostgreSQL (archive_raw_responses)",
            **described,
        }
        if restore_check:
            manifest["restore_check"] = restore_check_dump(database_url, dump, described)
        settings = {key: value for key, value in sorted((config or os.environ).items()) if SAFE_CONFIG.match(key)}
        config_file = work / "config.json"
        config_file.write_text(json.dumps({"environment": env, "settings": settings}, indent=2))
        for plain, encrypted in ((dump, partial / "db.dump.gpg"), (config_file, partial / "config.json.gpg")):
            _gpg(keyring, "--recipient-file", str(public_key), "--output", str(encrypted), "--encrypt", str(plain))
        (partial / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True))
        files = ("db.dump.gpg", "config.json.gpg", "manifest.json")
        (partial / "SHA256SUMS").write_bytes("".join(f"{sha256_file(partial / f)}  {f}\n" for f in files).encode())
        if protect is not None:  # before completion, so no prune can ever see this point unprotected
            _write_protection(partial, protect, now)
        for item in partial.iterdir():
            _fsync(item)
        partial.rename(final)
        marker = final / "COMPLETE.tmp"
        marker.write_text(json.dumps({"name": name, "completed_at": datetime.now(timezone.utc).isoformat()}))
        _fsync(marker)
        marker.rename(final / "COMPLETE")
        result = verify(final)
        if not result["ok"]:
            raise BackupError("New recovery point failed verification: " + "; ".join(result["problems"]))
        return manifest
    finally:
        shutil.rmtree(work, ignore_errors=True)  # plaintext dump and configuration
        shutil.rmtree(keyring, ignore_errors=True)


def _admin_url(database_url, database_name):
    return make_url(database_url).set(database=database_name).render_as_string(hide_password=False)


def _isolated_name(prefix="riftlab_restore"):
    return f"{prefix}_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}_{os.urandom(3).hex()}"


@contextmanager
def temporary_database(database_url, workdir: Path, prefix: str):
    """Yield the URL of a new, migrated, empty database on the configured server (a SQLite file in ``workdir`` for a
    SQLite configuration). It is dropped afterwards; the configured database is never written."""
    from riftlab.server.db import Database, migrate
    url = make_url(database_url)
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    name = None
    if url.get_backend_name() == "sqlite":
        target = url.set(database=str(workdir / f"{prefix}-{os.urandom(4).hex()}.sqlite3")).render_as_string(
            hide_password=False)
    else:
        name = _isolated_name(prefix)
        _create_database(database_url, name)
        target = _admin_url(database_url, name)
    database = Database(target)
    try:
        migrate.upgrade(database)
        yield database, (name or "sqlite file")
    finally:
        database.dispose()
        if name:
            drop_database(database_url, name)
        elif make_url(target).database:
            Path(make_url(target).database).unlink(missing_ok=True)


def _create_database(database_url, name):
    live = make_url(database_url).database
    if name == live:
        raise BackupError("Refusing to restore into the live database.")
    engine = create_engine(_admin_url(database_url, "postgres"), poolclass=NullPool, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as connection:
            if connection.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}).scalar():
                raise BackupError(f"Database {name} already exists; restores only target a new database.")
            connection.exec_driver_sql(f'CREATE DATABASE "{name}"')
    finally:
        engine.dispose()


def drop_database(database_url, name):
    if name == make_url(database_url).database:
        raise BackupError("Refusing to drop the live database.")
    engine = create_engine(_admin_url(database_url, "postgres"), poolclass=NullPool, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}"')
    finally:
        engine.dispose()


def _restore_into(database_url, dump, name):
    _create_database(database_url, name)
    target = _admin_url(database_url, name)
    _run([_tool("pg_restore"), "--no-owner", "--no-privileges", "--exit-on-error", f"--dbname={name}", str(dump)],
         env=_libpq_env(target))
    engine = _engine(target)
    try:
        with engine.connect() as connection:
            return facts(connection)
    finally:
        engine.dispose()


def restore_check_dump(database_url, dump, expected):
    """Restore a plaintext dump into a throwaway database, compare it with ``expected`` facts, drop it."""
    name = _isolated_name("riftlab_restorecheck")
    try:
        restored = _restore_into(database_url, dump, name)
    finally:
        drop_database(database_url, name)
    problems = [key for key in ("counts", "raw_response_digest", "migration_revision") if restored[key] != expected[key]]
    if problems:
        raise BackupError("Restore check differs from the source in: " + ", ".join(problems))
    return {"database": "temporary (dropped)", "identical": True}


# ----------------------------------------------------------------------------------------------- verify
def verify(path: Path):
    """Ciphertext integrity check (no private key): completion marker, checksums, OpenPGP recipient."""
    path = Path(path)
    problems = []
    if not (path / "COMPLETE").is_file():
        problems.append("COMPLETE marker missing (incomplete recovery point)")
    sums = path / "SHA256SUMS"
    if not sums.is_file():
        return {"ok": False, "problems": problems + ["SHA256SUMS missing"]}
    for line in sums.read_text().splitlines():
        digest, _, name = line.partition("  ")
        target = path / name
        if not target.is_file():
            problems.append(f"{name} missing")
        elif sha256_file(target) != digest:
            problems.append(f"{name} checksum mismatch")
    try:
        manifest = json.loads((path / "manifest.json").read_text())
        keys = [value.upper() for value in manifest["encryption"].get("key_fingerprints")
                or [manifest["encryption"]["recipient_fingerprint"]]]
        for name in ("db.dump.gpg", "config.json.gpg"):
            ids = _encryption_key_ids(path / name) if (path / name).is_file() else []
            if not ids:
                problems.append(f"{name} is not an OpenPGP public-key encrypted message")
            elif not any(key.endswith(key_id) for key in keys for key_id in ids):
                problems.append(f"{name} is not encrypted to the manifest's key")
    except (OSError, ValueError, KeyError):
        problems.append("manifest.json unreadable")
        manifest = None
    return {"ok": not problems, "problems": problems, "checked": "ciphertext integrity only (no decryption)",
            "name": path.name, "manifest": manifest}


# ----------------------------------------------------------------------------------------------- restore
def restore(path: Path, database_url, *, gnupg_home: Path, workdir: Path | None = None, target_name=None):
    """Decrypt with the off-server private key and restore into a **new** isolated database. Returns a report.

    ``database_url`` identifies the server (and the live database, which is never touched). The restored database
    is left in place for inspection; drop it with ``drop_database`` when finished."""
    checked = verify(path)
    if not checked["ok"]:
        raise BackupError("Refusing to restore a recovery point that fails verification: " + "; ".join(checked["problems"]))
    manifest = checked["manifest"]
    work = Path(tempfile.mkdtemp(prefix="riftlab-restore-", dir=workdir))
    try:
        os.chmod(work, 0o700)
        dump = work / "db.dump"
        _gpg(gnupg_home, "--output", str(dump), "--decrypt", str(Path(path) / "db.dump.gpg"), agent=True)
        if sha256_file(dump) != manifest["dump_sha256"]:
            raise BackupError("Decrypted dump does not match the manifest checksum.")
        name = target_name or _isolated_name()
        restored = _restore_into(database_url, dump, name)
        expected = {key: manifest[key] for key in ("counts", "raw_response_digest", "migration_revision")}
        differing = [key for key in expected if restored[key] != expected[key]]
        return {"recovery_point": manifest["name"], "restored_database": name, "decrypted": True,
                "identical_to_manifest": not differing, "differing": differing, "counts": restored["counts"]}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def raw_payload_check(database_url, name, sample=50):
    """Decompress and re-hash a sample of raw responses in a restored database (byte-level spot check)."""
    engine = _engine(_admin_url(database_url, name))
    try:
        with engine.connect() as connection:
            raw = schema.raw_responses
            rows = connection.execute(select(raw.c.sha256, raw.c.body_gzip).limit(sample)).all()
    finally:
        engine.dispose()
    return sum(hashlib.sha256(gzip.decompress(bytes(body))).hexdigest() != sha for sha, body in rows)


# ----------------------------------------------------------------------------------------------- retention
def recovery_points(root: Path, env: str):
    points = []
    for path in Path(root).iterdir() if Path(root).is_dir() else ():
        match = NAME.match(path.name)
        if match and match["env"] == env and path.is_dir():
            stamp = datetime.strptime(match["stamp"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            points.append({"path": path, "time": stamp, "complete": (path / "COMPLETE").is_file(),
                           "protected": (path / PROTECTED).is_file(), "release": _release(path)})
    return sorted(points, key=lambda point: point["time"], reverse=True)


def _release(path: Path):
    """(server version, migration revision) from the plaintext manifest; None when unknown (unreadable, pre-M2)."""
    try:
        manifest = json.loads((Path(path) / "manifest.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict) or not manifest.get("server_version"):
        return None
    return (str(manifest["server_version"]), str(manifest.get("migration_revision")))


def boundary_points(points, boundary_days=BOUNDARY_DAYS):
    """Complete points that are the newest of their release while a newer release exists: the last recovery point
    before each upgrade. Kept for ``boundary_days`` after the next release's first point, whether or not protected."""
    complete = [point for point in points if point["complete"]]  # newest first
    boundary = []
    for newer, point in zip(complete, complete[1:]):
        if point.get("release") is None or newer.get("release") is None or point["release"] == newer["release"]:
            continue
        if complete[0]["time"] - newer["time"] <= timedelta(days=boundary_days):
            boundary.append(point["path"])
    return boundary


def plan_retention(points, retention=RETENTION):
    """Grandfather-father-son selection over complete points: newest per day (14 days with backups), per ISO week (8)
    and per month (6). The newest complete point is always kept. Protected points are always kept and are left out of
    the selection, so they never take a slot from an ordinary point. Returns (keep, delete)."""
    keep = {point["path"] for point in points if point["complete"] and point.get("protected")}
    keep.update(boundary_points(points))  # the last point before an upgrade, even if an older release made it
    complete = [point for point in points if point["complete"] and not point.get("protected")]
    if complete:
        keep.add(complete[0]["path"])
    for bucket, count in retention.items():
        seen = []
        for point in complete:
            key = (point["time"].date() if bucket == "daily" else point["time"].isocalendar()[:2]
                   if bucket == "weekly" else (point["time"].year, point["time"].month))
            if key not in seen:
                seen.append(key)
                if len(seen) <= count:
                    keep.add(point["path"])
    delete = [point["path"] for point in complete if point["path"] not in keep]
    return sorted(keep), delete


def prune(root: Path, env: str, *, retention=RETENTION, stale_partial=timedelta(hours=24), now=None):
    """Apply retention. Only call after a new recovery point completed and verified. Incomplete points and partial
    directories are never counted as recovery points; partial directories are removed only when older than
    ``stale_partial``. Returns what was kept and removed."""
    now = now or datetime.now(timezone.utc)
    points = recovery_points(root, env)
    newest = next((point for point in points if point["complete"]), None)
    if newest is None or not verify(newest["path"])["ok"]:
        return {"pruned": [], "kept": [str(point["path"].name) for point in points],
                "skipped": "no verified recovery point; nothing is deleted"}
    keep, delete = plan_retention(points, retention)
    deleted = []
    for path in delete:
        if (path / PROTECTED).exists():  # protected since the listing: never delete
            keep.append(path)
            continue
        shutil.rmtree(path)
        deleted.append(path)
    removed_partials = []
    for path in Path(root).glob(f".partial-{env}-*"):
        if now - datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc) > stale_partial:
            shutil.rmtree(path, ignore_errors=True)
            removed_partials.append(path.name)
    return {"pruned": [path.name for path in deleted], "kept": [path.name for path in sorted(keep)],
            "protected": [point["path"].name for point in points if point["complete"] and point.get("protected")],
            "upgrade_boundary": [path.name for path in boundary_points(points)],
            "removed_partials": removed_partials}


# ----------------------------------------------------------------------------------------------- protection
def _check_reason(reason):
    if not isinstance(reason, str) or not REASON.match(reason):
        raise BackupError("A protection reason is required: 3-120 characters (letters, digits, space . _ : / ( ) + -),"
                          " for example 'pre-migration s0003 to s0004'.")


def _write_protection(directory: Path, reason, now=None):
    now = now or datetime.now(timezone.utc)
    temporary = directory / (PROTECTED + ".tmp")
    temporary.write_text(json.dumps({"reason": reason, "protected_at": now.isoformat()}, indent=2))
    _fsync(temporary)
    temporary.replace(directory / PROTECTED)


def protection(path: Path):
    marker = Path(path) / PROTECTED
    if not marker.is_file():
        return None
    try:
        return json.loads(marker.read_text())
    except ValueError:
        return {"reason": "unreadable marker (still protected)"}


def protect(path: Path, reason):
    """Mark a complete, verified recovery point as protected from retention. Idempotent; the first reason is kept."""
    _check_reason(reason)
    path = Path(path)
    result = verify(path)
    if not result["ok"]:
        raise BackupError(f"{path.name} is not a complete, verified recovery point: " + "; ".join(result["problems"]))
    existing = protection(path)
    if existing is not None:
        return {"name": path.name, "protected": True, "already": True, **existing}
    _write_protection(path, reason)
    return {"name": path.name, "protected": True, "already": False, **protection(path)}


def unprotect(path: Path, confirm):
    """Remove protection. Requires the point's exact name as confirmation; deletes nothing itself."""
    path = Path(path)
    if confirm != path.name:
        raise BackupError(f"Refused: pass --confirm {path.name} to remove protection from this recovery point.")
    previous = protection(path)
    if previous is None:
        return {"name": path.name, "protected": False, "was_protected": False}
    (path / PROTECTED).unlink()
    return {"name": path.name, "protected": False, "was_protected": True, "previous": previous,
            "note": "now subject to ordinary retention at the next prune"}
