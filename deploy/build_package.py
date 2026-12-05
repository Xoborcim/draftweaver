"""Build a self-contained server deployment package (run on the development PC).

    .venv\\Scripts\\python.exe deploy\\build_package.py            # staging (synthetic data only)
    .venv\\Scripts\\python.exe deploy\\build_package.py --group    # the group server (real users)

Output: ``release/<target>/draftweaver-<target>-<version>-<commit>.tar.gz`` plus ``.sha256``. The archive contains
only allowlisted source, deployment and documentation files. Before writing anything it audits every file and refuses
to build if it finds credentials, archives, databases, exports, real match IDs or PUUID-like identifiers.
"""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from riftlab.server import SERVER_VERSION  # noqa: E402

COMMON = ["pyproject.toml", "README.md", ".dockerignore", ".gitattributes",
          "riftlab/**/*.py", "riftlab/certs/riotgames.pem", "deploy/requirements/*.txt", "deploy/requirements/*.in",
          "deploy/Dockerfile", "docs/selfhosted/*.md"]
TARGETS = {
    "staging": COMMON + ["deploy/staging/compose.staging.yml", "deploy/staging/staging.env", "deploy/staging/*.sh",
                         "deploy/staging/README.md"],
    "group": COMMON + ["deploy/group/compose.group.yml", "deploy/group/group.env", "deploy/group/*.sh",
                       "deploy/group/README.md"],
}
EXCLUDE_PARTS = {"__pycache__", "node_modules", "dist", "ui", "staging-secrets", "staging-backups", "staging-imports",
                 "staging-config", "reports", "secrets", "group-secrets", "group-backups", "group-imports",
                 "group-config"}
FORBIDDEN_SUFFIXES = {".sqlite3", ".sqlite", ".db", ".parquet", ".zip", ".csv", ".dpapi", ".key", ".env.local", ".pyc", ".gpg", ".asc", ".dump"}
LF_SUFFIXES = {".sh", ".yml", ".yaml", ".env", ".py", ".md", ".toml", ".pem", ""}
AUDIT = {
    "Riot API key": re.compile(r"RGAPI-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"),
    "real match ID": re.compile(r"\b(?:NA1|EUW1|EUN1|KR|BR1|LA1|LA2|OC1|TR1|RU|JP1|SG2|TW2|VN2|ME1)_\d{9,}\b"),
    "PUUID-like literal": re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{78}(?![A-Za-z0-9_-])"),
    "private key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY(?: BLOCK)?-----"),
    "player key": re.compile(r"\bpl-[0-9a-f]{24}\b"),
    "RiftLab token": re.compile(r"\brl[ari]_[A-Za-z0-9_-]{43}\b"),
    "password hash": re.compile(r"\$argon2(?:id|i|d)\$v=\d+\$m=\d+,t=\d+,p=\d+\$[A-Za-z0-9+/]{16,}"),
}
# Test-only fake values that the audit must not flag (they appear in sanitizer code and are not real secrets).
ALLOWED_MATCHES = {"RGAPI-11111111-2222-3333-4444-555555555555"}


def collect(target="staging"):
    files = set()
    for pattern in TARGETS[target]:
        for path in ROOT.glob(pattern):
            relative = path.relative_to(ROOT)
            if path.is_file() and not EXCLUDE_PARTS.intersection(relative.parts):
                files.add(relative)
    return sorted(files, key=lambda p: p.as_posix())


def audit(files):
    problems = []
    for relative in files:
        if relative.suffix.lower() in FORBIDDEN_SUFFIXES or "secret" in relative.name.lower() and relative.suffix != ".sh":
            problems.append(f"{relative}: forbidden file type or name")
            continue
        text = (ROOT / relative).read_text(encoding="utf-8", errors="replace")
        for label, pattern in AUDIT.items():
            hits = [m.group(0) for m in pattern.finditer(text) if not any(a.startswith(m.group(0)) for a in ALLOWED_MATCHES)]
            if hits:
                problems.append(f"{relative}: {label} ({len(hits)} match(es))")
    return problems


def payload(relative):
    data = (ROOT / relative).read_bytes()
    if relative.suffix in LF_SUFFIXES or relative.name == "Dockerfile":
        data = data.replace(b"\r\n", b"\n")
    return data


def main(out_dir=None, target="staging"):
    files = collect(target)
    problems = audit(files)
    if problems:
        print("Package audit FAILED; nothing written:")
        print("\n".join("  " + item for item in problems))
        return 1
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip() or "nogit"
    dirty = bool(subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout.strip())
    prefix = f"draftweaver-{target}"
    name = f"{prefix}-{SERVER_VERSION}-{commit}{'-dirty' if dirty else ''}"
    out_dir = Path(out_dir) if out_dir else ROOT / "release" / target
    out_dir.mkdir(parents=True, exist_ok=True)
    archive = out_dir / f"{name}.tar.gz"
    manifest = []
    mtime = int(time.time())
    with tarfile.open(archive, "w:gz", compresslevel=9) as tar:
        for relative in files:
            data = payload(relative)
            manifest.append(f"{hashlib.sha256(data).hexdigest()}  {relative.as_posix()}")
            info = tarfile.TarInfo(f"{prefix}/{relative.as_posix()}")
            info.size, info.mtime = len(data), mtime
            info.mode = 0o755 if relative.suffix == ".sh" else 0o644
            tar.addfile(info, io.BytesIO(data))
        sums = ("\n".join(manifest) + "\n").encode()
        info = tarfile.TarInfo(f"{prefix}/SHA256SUMS")
        info.size, info.mtime, info.mode = len(sums), mtime, 0o644
        tar.addfile(info, io.BytesIO(sums))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (out_dir / f"{name}.tar.gz.sha256").write_bytes(f"{digest}  {archive.name}\n".encode())  # LF for sha256sum -c
    print(f"{archive}\n  files: {len(files)}  size: {archive.stat().st_size:,} bytes\n  sha256: {digest}"
          f"\n  audit: passed (no keys, databases, exports, real match IDs or PUUIDs){'  WARNING: built from a dirty tree' if dirty else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main(target="group" if "--group" in sys.argv[1:] else "staging"))
