# RiftLab server image (API, worker and maintenance commands). Contains no secrets.
FROM python:3.13-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN groupadd --system riftlab && useradd --system --gid riftlab --home-dir /app --shell /usr/sbin/nologin riftlab
WORKDIR /app
COPY pyproject.toml README.md ./
COPY riftlab ./riftlab
RUN rm -rf riftlab/node_modules riftlab/dist riftlab/ui riftlab/*.ts riftlab/*.tsx riftlab/*.cjs riftlab/*.html \
    && pip install ".[server]" && mkdir -p /data && chown riftlab:riftlab /data
USER riftlab
EXPOSE 8443
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=4 CMD ["riftlab-server", "health"]
ENTRYPOINT ["riftlab-server"]
CMD ["api"]
