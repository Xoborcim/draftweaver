"""Initialize the persistent, role-specific secret volumes used by Docker Compose."""

from pathlib import Path
from secrets import token_hex
from tempfile import NamedTemporaryFile


def ensure_secret(path: Path, value: str) -> str:
    if not path.exists():
        with NamedTemporaryFile(dir=path.parent, encoding="utf-8", mode="w") as pending:
            pending.write(value)
            pending.flush()
            try:
                path.hardlink_to(pending.name)
            except FileExistsError:
                pass
    secret = path.read_text(encoding="utf-8").strip()
    if not secret:
        raise RuntimeError(f"Empty secret file: {path}")
    return secret


def initialize(root: Path) -> None:
    password = ensure_secret(root / "database/postgres_password", token_hex(24))
    for role in ("api", "worker"):
        path = root / role / "postgres_password"
        if ensure_secret(path, password) != password:
            raise RuntimeError(f"Database password mismatch in the {role} secret volume.")
    ensure_secret(root / "api/token_pepper", token_hex(32))
    ensure_secret(root / "worker/riot_api_key", "NOT-SET")


if __name__ == "__main__":
    initialize(Path("/run/draftweaver"))
