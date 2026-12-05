# RiftLab server image (API, worker and maintenance commands). Contains no secrets.
#
# Identity: the runtime user is non-root and its UID/GID are build arguments. Build with the deployment user's
# IDs (the owner of the 0600 secret files) so that fresh named volumes are created with matching ownership;
# Compose also runs the containers with `user: ${RIFTLAB_UID}:${RIFTLAB_GID}`. The defaults are deliberately not
# 1000. The root Compose file uses 10001 with Docker-managed volumes and needs no matching host account or group.
# Base image pinned by digest (python:3.13-slim, Debian 13, as built and accepted in M4 staging). Update it only through
# the controlled dependency update process (docs/selfhosted/16-dependency-updates.md).
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
ARG RIFTLAB_UID=10001
ARG RIFTLAB_GID=10001
# Bounded network retries for flaky connections. TLS certificate verification stays enabled.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_RETRIES=8 PIP_DEFAULT_TIMEOUT=60 RIFTLAB_PG_BIN=/usr/lib/postgresql/16/bin
# Backups (M2): pg_dump/pg_restore must match the PostgreSQL 16 server, so the client comes from the official
# PostgreSQL apt repository (signed; postgresql-common's setup script installs its key). gnupg encrypts recovery
# points to the off-server public key. Retries cover transient mirror failures; nothing disables verification.
RUN for attempt in 1 2 3; do \
        apt-get update && apt-get install -y --no-install-recommends postgresql-common gnupg ca-certificates \
        && /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh -y \
        && apt-get install -y --no-install-recommends postgresql-client-16 && break; \
        echo "apt install failed (attempt ${attempt}); retrying" >&2; sleep $((attempt * 15)); \
    done \
    && /usr/lib/postgresql/16/bin/pg_dump --version | grep -q ' 16\.' \
    && gpg --version >/dev/null \
    && rm -rf /var/lib/apt/lists/*
RUN test "${RIFTLAB_UID}" -gt 0 && test "${RIFTLAB_GID}" -gt 0 \
    || { echo "RIFTLAB_UID and RIFTLAB_GID must be non-zero (never root)" >&2; exit 1; }; \
    getent group "${RIFTLAB_GID}" >/dev/null || groupadd --system --gid "${RIFTLAB_GID}" riftlab; \
    getent passwd "${RIFTLAB_UID}" >/dev/null || useradd --system --uid "${RIFTLAB_UID}" --gid "${RIFTLAB_GID}" \
        --home-dir /app --no-create-home --shell /usr/sbin/nologin riftlab
WORKDIR /app
COPY deploy/requirements/server.txt deploy/requirements/build.txt /tmp/requirements/
COPY pyproject.toml README.md ./
COPY riftlab ./riftlab
# Reproducible install: every runtime and build dependency comes from the hashed locks in deploy/requirements
# (`--require-hashes` makes pip reject any file whose SHA-256 is not listed, and any unlisted package). Only wheels are
# accepted, so nothing is compiled during the build. The project itself is then built offline
# (`--no-index --no-build-isolation`) with the locked hatchling, so no unpinned build backend is downloaded.
# The BuildKit cache mount (never part of the image) keeps every completely downloaded wheel across attempts and
# builds, so a link that intermittently corrupts large TLS transfers (rejected by TLS or by the hash check, never
# installed) still makes progress instead of restarting all downloads. TLS verification stays enabled.
RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    rm -rf riftlab/node_modules riftlab/dist riftlab/ui \
    && for attempt in 1 2 3 4 5 6; do env -u PIP_NO_CACHE_DIR pip install --cache-dir /root/.cache/pip --require-hashes --no-deps --only-binary :all: -r /tmp/requirements/server.txt -r /tmp/requirements/build.txt && break; echo "pip install failed (attempt ${attempt}); retrying" >&2; sleep $((attempt * 10)); done \
    && pip install --no-index --no-deps --no-build-isolation . \
    && pip uninstall -y hatchling pathspec pluggy trove-classifiers tomlkit packaging >/dev/null \
    && pip check \
    && pip show riftlab >/dev/null \
    && install -d -o "${RIFTLAB_UID}" -g "${RIFTLAB_GID}" -m 0750 /data /backups /work /run/config \
        /run/draftweaver/database /run/draftweaver/api /run/draftweaver/worker
USER ${RIFTLAB_UID}:${RIFTLAB_GID}
EXPOSE 8443
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=4 CMD ["riftlab-server", "health"]
ENTRYPOINT ["riftlab-server"]
CMD ["api"]
