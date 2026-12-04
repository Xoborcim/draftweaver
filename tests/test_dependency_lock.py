"""M4 closeout: reproducible server dependencies (hashed locks, digest-pinned base image, offline project build)."""

from __future__ import annotations

from pathlib import Path
import re
import tomllib

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = ROOT / "deploy" / "requirements"


# ------------------------------------------------------------------------------ reproducible dependencies

def _locked(path: Path):
    entries = {}
    for block in re.split(r"\n(?=[a-z0-9])", path.read_text(encoding="utf-8")):
        head = re.match(r"([a-z0-9][a-z0-9._-]*)==([^\s;\\]+)", block)
        if head:
            entries[head[1]] = {"version": head[2], "hashes": re.findall(r"--hash=sha256:([0-9a-f]{64})", block)}
    return entries


def _name(requirement: str):
    return re.split(r"[<>=!~;\[ ]", requirement, maxsplit=1)[0].lower().replace("_", "-")


def test_server_lock_pins_every_runtime_dependency_with_hashes():
    lock = _locked(REQUIREMENTS / "server.txt")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    direct = {_name(item) for item in project["dependencies"] + project["optional-dependencies"]["server"]}
    assert direct <= set(lock), direct - set(lock)
    assert len(lock) >= 25  # transitive dependencies are locked too
    for name, entry in lock.items():
        assert re.fullmatch(r"[0-9][0-9A-Za-z.+-]*", entry["version"]), name
        assert entry["hashes"], f"{name} has no hash"
    # Kept until an intentional, validated upgrade (FastAPI telemetry calls the pre-1.46 get_logger signature).
    major, minor = map(int, lock["opentelemetry-api"]["version"].split(".")[:2])
    assert (major, minor) < (1, 46)
    assert any("opentelemetry-api<1.46" in item for item in project["dependencies"])


def test_build_backend_is_locked_too():
    lock = _locked(REQUIREMENTS / "build.txt")
    assert "hatchling" in lock and all(entry["hashes"] for entry in lock.values())
    backend = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["build-system"]["requires"]
    assert [_name(item) for item in backend] == ["hatchling"]


def test_dockerfile_installs_only_from_hashed_locks():
    text = (ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^FROM python:3\.13-slim@sha256:[0-9a-f]{64}$", text, re.M)
    assert "--require-hashes" in text and "--only-binary :all:" in text and "--no-deps" in text
    assert "-r /tmp/requirements/server.txt -r /tmp/requirements/build.txt" in text
    assert "pip install --no-index --no-deps --no-build-isolation ." in text
    assert '".[server]"' not in text  # no unlocked resolution in the image
    for insecure in ("trusted-host", "--insecure", "verify=False", "--no-verify", "PIP_NO_VERIFY"):
        assert insecure not in text


def test_staging_package_ships_the_locks():
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_package", ROOT / "deploy" / "build_package.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    shipped = {Path(path).as_posix() for path in module.collect()}
    assert {"deploy/requirements/server.txt", "deploy/requirements/build.txt"} <= shipped
