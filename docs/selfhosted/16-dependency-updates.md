# Server dependencies: locks and the controlled update process

Since M5 the server image is built only from locked, hashed inputs. The same commit always installs the same Python
packages, and nothing is resolved at build time.

## What is locked

| Input | Where | How it is pinned |
| --- | --- | --- |
| Base image | `deploy/Dockerfile` `FROM` | `python:3.13-slim@sha256:…` (digest of the image accepted in M4 staging) |
| Runtime Python packages, including transitive ones | `deploy/requirements/server.txt` | Exact versions plus SHA-256 for every published file of that version; universal lock with platform markers (for example `tzdata` only on Windows) |
| Build backend | `deploy/requirements/build.txt` (from `build.in`) | `hatchling` and its dependencies, exact versions and hashes |
| The project itself | built from the package sources | `pip install --no-index --no-deps --no-build-isolation .` with the locked hatchling: offline, nothing downloaded |
| PostgreSQL 16 client (`pg_dump`, `pg_restore`) | apt, PGDG repository | **Major version only.** The repository is signed and verified by apt, but it drops old patch releases, so an exact pin would make builds fail later. The build asserts `pg_dump --version` reports 16.x |

`pyproject.toml` keeps compatible ranges for development and the desktop, including `opentelemetry-api<1.46`. The
lock is what the server image uses.

The image installs with:

* `pip install --require-hashes --no-deps --only-binary :all: -r server.txt -r build.txt`. pip rejects any file whose
  SHA-256 is not in the lock, any package missing from the lock, and any source distribution, so nothing is compiled.
* Then the offline project build, removal of the build-only packages, and `pip check`.

TLS verification is never disabled. The BuildKit pip cache keeps completed downloads across retries on the flaky
homelab link. A corrupted transfer fails TLS or the hash check, is never installed, and the next attempt retries it.

## Verification done for M5

* **Clean environment.** A new virtual environment installed from `server.txt` and `build.txt` with
  `--require-hashes --only-binary :all:`, built the project offline, and passed `pip check`. The server app imports
  with FastAPI 0.165.1 and `opentelemetry-api` 1.45.3.
* **Tampering.** Changing one hash in a copy of the lock makes pip refuse the download ("THESE PACKAGES DO NOT MATCH
  THE HASHES").
* **Clean image builds on the homelab.** Recorded in the M5 acceptance record (`--no-cache` build from the package).
* **Tests.** `tests/test_dependency_lock.py` covers:
  * every direct dependency appears in the lock, along with the transitive ones;
  * every entry has an exact version and at least one hash;
  * `opentelemetry-api` stays below 1.46;
  * the Dockerfile uses a digest-pinned base, `--require-hashes`, wheels only and the offline project build;
  * the staging package ships the locks.

## Controlled update process

Update dependencies deliberately, in their own commit, never as a side effect of another change.

1. **Decide what changes.** A security fix, a needed feature, or the periodic review (suggested monthly). Record the
   reason in the commit message.
2. **Regenerate on ThePC with `uv`**, which keeps every version already in the lock unless told otherwise. To upgrade
   only named packages:

   ```
   uv pip compile pyproject.toml --extra server --generate-hashes --universal --python-version 3.13 --no-header --emit-index-url -o deploy/requirements/server.txt --upgrade-package <name>
   uv pip compile deploy/requirements/build.in --generate-hashes --universal --python-version 3.13 --no-header --emit-index-url -o deploy/requirements/build.txt
   ```

   Use `--upgrade` (everything) only for a planned full refresh.
3. **Review the diff.** Look at every changed version, every new or removed package, and the release notes of
   anything that touches the API stack: FastAPI, Starlette, Pydantic, uvicorn, OpenTelemetry, SQLAlchemy, psycopg.
   Keep `opentelemetry-api<1.46` in `pyproject.toml` until FastAPI's telemetry is confirmed to work with 1.46 or later.
   Removing that constraint is itself an intentional upgrade that needs its own validation.
4. **Base image.** To move the digest, run `docker pull python:3.13-slim` on a build host and read
   `docker image inspect --format '{{index .RepoDigests 0}}'`. Update the `FROM` line and say so in the commit.
5. **Validate locally.** Run the full suite (`pytest`, both engines) and the clean-environment install above.
6. **Validate in staging.** Build the image with `--no-cache` from the new package, then run the complete staging smoke
   suite and the real desktop E2E run. Only a passing staging run makes the new lock acceptable.
7. **Roll back** by reverting the lock commit and rebuilding. The previous image tag remains available on the host
   until it is removed.

## For M6 (investigated, not implemented)

* **Prebuilt images.** Build once (on ThePC or CI), push to a private registry or `docker save` to a file, and deploy by
  digest. The homelab then downloads nothing at deploy time, which also avoids its intermittent transfer corruption.
  This needs registry or file transfer, signing or checksums, and a clear rule for where builds happen.
* **Offline wheel bundle.** Run `pip download --require-hashes --only-binary :all: -r server.txt -d wheels/` on ThePC
  and ship `wheels/` with a `SHA256SUMS`. The image installs with `--no-index --find-links wheels/`. This keeps today's
  build on the host with no network access during the build, at the cost of a larger package (about 60 MB, mostly
  `pyarrow`).
* Both keep the hashed lock as the source of truth. M5 does not change the packaging beyond the locks.
