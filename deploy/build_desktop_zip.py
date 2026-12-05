"""Build the desktop release zip for group members from committed files only (git archive).

Nothing outside version control can enter it: no archives, keys, settings, caches or node_modules. The script refuses
to run with uncommitted changes so the zip always matches a commit.
Usage: python deploy/build_desktop_zip.py [output_dir]
"""
import hashlib
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = (".sqlite3", ".sqlite", ".db", ".dpapi", ".pem", ".key", ".env", "riftlab.toml")


def main():
    git = lambda *a: subprocess.run(["git", *a], cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()
    if git("status", "--porcelain", "--untracked-files=no"):
        sys.exit("Commit or stash changes first: the release must match a commit.")
    commit = git("rev-parse", "--short", "HEAD")
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "release" / "desktop"
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"Draftweaver-desktop-{commit}.zip"
    subprocess.run(["git", "archive", "--format=zip", "--prefix=Draftweaver/", "-o", str(target), "HEAD"], cwd=ROOT, check=True)
    with zipfile.ZipFile(target) as z:
        names = z.namelist()
        bad = [n for n in names if n.lower().endswith(FORBIDDEN) or "secret" in n.lower() and not n.endswith(".py")]
        bad = [n for n in bad if not n.endswith(("secrets/README.md", ".example.toml"))]
        for required in ("Draftweaver/Install Draftweaver.cmd", "Draftweaver/riftlab/Launch Draftweaver.cmd", "Draftweaver/riftlab/package-lock.json"):
            if required not in names:
                target.unlink(); sys.exit(f"Missing {required}")
    if bad:
        target.unlink()
        sys.exit("Refusing: sensitive-looking files are tracked: " + ", ".join(bad))
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    (out / (target.name + ".sha256")).write_text(f"{digest}  {target.name}\n")
    print(f"{target}  {target.stat().st_size // 1024} KiB  sha256 {digest}")


if __name__ == "__main__":
    main()
