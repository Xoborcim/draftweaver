"""Build the desktop release zip for group members from committed files only (git archive).

Nothing outside version control can enter it: no archives, keys, settings, caches or node_modules. The script refuses
to run with uncommitted changes so the zip always matches a commit.
Usage: python deploy/build_desktop_zip.py [output_dir]
"""
import hashlib
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Only what a member's PC needs: the app, its Python package metadata, the installer and the member guide.
PATHS = ["Install Draftweaver.cmd", "pyproject.toml", "README.md", "riftlab.example.toml", "riftlab",
         "docs/GETTING-STARTED.md"]
FORBIDDEN = (".sqlite3", ".sqlite", ".db", ".dpapi", ".key", ".gpg", ".parquet", ".zip", "riftlab.toml")
ALLOWED = {b"RGAPI-11111111-2222-3333"}  # the fake key in sanitizer tests (same allowance as build_package.py)
SECRET_TEXT = (re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY"),
               re.compile(rb"RGAPI-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"))


def main():
    git = lambda *a: subprocess.run(["git", *a], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()
    if git("status", "--porcelain", "--untracked-files=no"):
        sys.exit("Commit or stash changes first: the release must match a commit.")
    commit = git("rev-parse", "--short", "HEAD")
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "release" / "desktop"
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"Draftweaver-desktop-{commit}.zip"
    subprocess.run(["git", "archive", "--format=zip", "--prefix=Draftweaver/", "-o", str(target), "HEAD", "--", *PATHS], cwd=ROOT, check=True)
    with zipfile.ZipFile(target) as z:
        names = z.namelist()
        bad = [n for n in names if n.lower().endswith(FORBIDDEN)]
        for n in names:
            if n.endswith("/"):
                continue
            data = z.read(n)
            hits = [m.group(0) for p in SECRET_TEXT for m in p.finditer(data) if m.group(0) not in ALLOWED]
            if hits:
                bad.append(n)
        missing = [r for r in ("Draftweaver/Install Draftweaver.cmd", "Draftweaver/riftlab/Launch Draftweaver.cmd",
                               "Draftweaver/riftlab/package-lock.json", "Draftweaver/pyproject.toml") if r not in names]
    if bad or missing:
        target.unlink()
        sys.exit("Refusing: " + "; ".join([f"sensitive: {n}" for n in bad] + [f"missing: {n}" for n in missing]))
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    (out / (target.name + ".sha256")).write_text(f"{digest}  {target.name}\n")
    print(f"{target}  {target.stat().st_size // 1024} KiB  sha256 {digest}")


if __name__ == "__main__":
    main()
