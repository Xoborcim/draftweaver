"""Container preflight: verify identity, secret access and writable directories before any service starts.

Runs as the container's actual runtime identity, so it tests exactly what the service will see. It never prints or
returns secret contents; it reports owners, modes and the fixes needed.

Ownership model: Compose file secrets are bind mounts that keep the host file's owner and mode (Compose ``uid``,
``gid`` and ``mode`` options are not applied to file-based secrets outside Swarm). Secret files are therefore owned
by the deployment user and kept at mode 0600, and the app containers run as that same UID/GID
(``RIFTLAB_UID``/``RIFTLAB_GID``). Strict validation stays: a secret readable by group or others is rejected.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import stat

ROLE_SECRETS = {
    "migrate": {"postgres_password"},
    "api": {"postgres_password", "token_pepper"},
    "worker": {"postgres_password", "riot_api_key"},
    "tools": {"postgres_password"},
}
FORBIDDEN_SECRETS = {
    "migrate": {"riot_api_key", "token_pepper"},
    "api": {"riot_api_key"},
    "worker": {"token_pepper"},
    "tools": {"riot_api_key", "token_pepper"},
}
WRITABLE_DIRS = {
    "migrate": ["/tmp"],
    "api": ["/tmp"],
    "worker": ["/tmp", "/data"],
    "tools": ["/tmp", "/work"],
}


@dataclass(frozen=True)
class FileFacts:
    exists: bool
    uid: int | None = None
    gid: int | None = None
    mode: int | None = None
    size: int | None = None
    readable: bool | None = None


@dataclass(frozen=True)
class DirFacts:
    exists: bool
    uid: int | None = None
    writable: bool | None = None


def evaluate(role, uid, gid, secrets: dict, dirs: dict):
    """Return a list of actionable problems (empty means ready). Pure function for testing."""
    if role not in ROLE_SECRETS:
        return [f"Unknown role {role!r}."]
    problems = []
    if uid == 0:
        problems.append("The container is running as root (UID 0). Set RIFTLAB_UID/RIFTLAB_GID to the non-root "
                        "deployment user that owns the secret files (init-staging-secrets.sh records them).")
    for name in sorted(ROLE_SECRETS[role]):
        facts = secrets.get(name) or FileFacts(False)
        if not facts.exists:
            problems.append(f"Secret {name} is missing. Run the secret initialization script.")
            continue
        if facts.mode is not None and facts.mode & 0o077:
            problems.append(f"Secret {name} has mode {facts.mode:04o}; it must be 0600 (owner only). "
                            f"Fix on the host: chmod 600 <secrets dir>/{name}.")
        if facts.uid is not None and facts.uid != uid:
            problems.append(f"Secret {name} is owned by UID {facts.uid}:{facts.gid} but the container runs as "
                            f"UID {uid}:{gid}. Set RIFTLAB_UID={facts.uid} RIFTLAB_GID={facts.gid} (the deployment "
                            f"user) or chown the secret files to UID {uid}.")
        elif facts.readable is False:
            problems.append(f"Secret {name} exists but cannot be read by UID {uid}.")
        if facts.size == 0:
            problems.append(f"Secret {name} is empty.")
    for name in sorted(FORBIDDEN_SECRETS[role]):
        if (secrets.get(name) or FileFacts(False)).exists:
            problems.append(f"Secret {name} must not be mounted into the {role} container.")
    for path in WRITABLE_DIRS[role]:
        facts = dirs.get(path) or DirFacts(False)
        if not facts.exists:
            problems.append(f"Directory {path} is missing.")
        elif not facts.writable:
            problems.append(f"Directory {path} is not writable by UID {uid} (owned by UID {facts.uid}). For an "
                            f"existing named volume created by an older image, recreate it or chown it to UID {uid}.")
    return problems


def _file_facts(path: Path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return FileFacts(False)
    try:
        with open(path, "rb") as stream:  # proves access under this identity; contents are discarded
            stream.read(1)
        readable = True
    except PermissionError:
        readable = False
    return FileFacts(True, info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode), info.st_size, readable)


def _dir_facts(path: Path):
    if not path.is_dir():
        return DirFacts(False)
    probe = path / f".preflight-{os.getpid()}"
    try:
        probe.write_bytes(b"")
        probe.unlink()
        writable = True
    except OSError:
        writable = False
    return DirFacts(True, path.stat().st_uid, writable)


def collect(role, secrets_dir: Path):
    if not hasattr(os, "getuid"):
        return None  # not a POSIX container (development on Windows)
    names = ROLE_SECRETS.get(role, set()) | FORBIDDEN_SECRETS.get(role, set())
    secrets = {name: _file_facts(Path(secrets_dir) / name) for name in names}
    dirs = {path: _dir_facts(Path(path)) for path in WRITABLE_DIRS.get(role, [])}
    return {"uid": os.getuid(), "gid": os.getgid(), "secrets": secrets, "dirs": dirs}


def run(role, secrets_dir: Path):
    facts = collect(role, secrets_dir)
    if facts is None:
        return {"role": role, "ok": True, "skipped": "not a POSIX runtime", "problems": []}
    problems = evaluate(role, facts["uid"], facts["gid"], facts["secrets"], facts["dirs"])
    return {"role": role, "uid": facts["uid"], "gid": facts["gid"], "ok": not problems, "problems": problems,
            "secrets": {name: {"present": f.exists, "owner": f"{f.uid}:{f.gid}" if f.exists else None,
                               "mode": f"{f.mode:04o}" if f.mode is not None else None}
                        for name, f in facts["secrets"].items()}}
