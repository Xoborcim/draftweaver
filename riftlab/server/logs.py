"""Structured JSON logging with sanitization.

Every record is emitted as one JSON line. Messages and structured fields pass through ``sanitize``, which removes
Riot API keys, bearer tokens, RiftLab access/refresh/invitation tokens, RiftLab access/refresh/invitation tokens, PUUID-like identifiers, database URL passwords and the values of fields whose names
suggest secrets. Logs therefore never carry credentials or persistent player identifiers.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time

SECRET_FIELD = re.compile(r"(pass(word)?|secret|token|api[_-]?key|authorization|cookie|pepper|credential)", re.I)
PATTERNS = (
    (re.compile(r"RGAPI-[0-9a-fA-F-]{8,}"), "[riot-key]"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer [token]"),
    (re.compile(r"(?i)(x-riot-token\s*[:=]\s*)\S+"), r"\1[riot-key]"),
    (re.compile(r"(postgres(?:ql)?(?:\+\w+)?://[^:/@\s]+:)[^@\s]+@"), r"\1[password]@"),
    (re.compile(r"rl[ari]_[A-Za-z0-9_-]{8,}"), "[riftlab-token]"),
    (re.compile(r"\b[A-Za-z0-9_-]{78}\b"), "[puuid]"),
)


def sanitize(value, depth=0):
    if depth > 6:
        return "[truncated]"
    if isinstance(value, str):
        for pattern, replacement in PATTERNS:
            value = pattern.sub(replacement, value)
        return value[:4000]
    if isinstance(value, dict):
        return {str(key): "[redacted]" if SECRET_FIELD.search(str(key)) else sanitize(item, depth + 1)
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize(item, depth + 1) for item in value[:200]]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return sanitize(str(value), depth + 1)


class JsonFormatter(logging.Formatter):
    def __init__(self, service):
        super().__init__()
        self.service = service

    def format(self, record):
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{int(record.msecs):03d}Z",
                 "level": record.levelname, "service": self.service, "logger": record.name,
                 "message": sanitize(record.getMessage())}
        fields = getattr(record, "fields", None)
        if fields:
            entry["fields"] = sanitize(fields)
        if record.exc_info:
            entry["error"] = sanitize(f"{record.exc_info[0].__name__}: {record.exc_info[1]}")
        return json.dumps(entry, ensure_ascii=False)


def configure(service, level="INFO", stream=None):
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter(service))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for noisy in ("uvicorn.access", "httpx", "httpcore", "alembic.runtime.plugins"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return logging.getLogger("riftlab." + service)


def event(logger, message, level=logging.INFO, **fields):
    logger.log(level, message, extra={"fields": fields})
