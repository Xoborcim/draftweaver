"""Server configuration from environment variables and secret files.

Non-secret settings come from ``RIFTLAB_*`` environment variables (see ``deploy/.env.example``). Secrets are only
ever read from files in ``RIFTLAB_SECRETS_DIR`` (Docker Compose mounts them at ``/run/secrets``), never from
environment variables, so they do not appear in ``docker inspect``, process listings or crash reports.

The Riot API key is available only to the worker role. Requesting it from any other role raises an error.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import stat

from sqlalchemy.engine import URL, make_url

ROLES = ("api", "worker", "cli")  # "test" is accepted by token_pepper() for unit tests only
SECRET_NAMES = {"riot_api_key", "postgres_password", "token_pepper"}


class ConfigError(RuntimeError):
    pass


def _env(name, default=None):
    value = os.environ.get("RIFTLAB_" + name)
    return value if value not in (None, "") else default


def _path(name):
    value = _env(name)
    return Path(value) if value else None


@dataclass(frozen=True)
class ServerConfig:
    role: str
    database_url: str
    secrets_dir: Path
    data_dir: Path
    log_level: str = "INFO"
    heartbeat_seconds: float = 15.0
    worker_stale_seconds: float = 60.0
    poll_seconds: float = 2.0
    retry_delays: tuple = (30.0, 120.0, 600.0)
    concurrency: int = 1                 # job runner threads; keep 1 on a 2-core host
    urgent_priority: int = 3             # priorities <= this always run (post-game, user sync, friend sync)
    max_load_per_cpu: float = 1.5        # bulk jobs pause when the 1-minute load average per CPU exceeds this
    min_available_mb: int = 768          # bulk jobs pause when MemAvailable drops below this
    maintenance_window: str = ""         # "HH:MM-HH:MM" UTC when bulk jobs may run; empty = any time
    test_jobs: bool = False          # staging only: enables synthetic test job kinds
    staging: bool = False
    environment: str = "development"     # names backup recovery points: staging, production, development
    backup_dir: Path | None = None       # encrypted recovery points (exFAT mount on the homelab)
    backup_public_key: Path | None = None  # OpenPGP public key (not a secret); the private key stays off-server
    import_dir: Path | None = None       # read-only directory with desktop archives to import
    work_dir: Path | None = None         # private scratch space (tmpfs or a 0700 directory) for plaintext dumps
    # M3 authentication (docs/selfhosted/11-m3-design.md)
    access_ttl_seconds: int = 900        # access tokens: 15 minutes
    refresh_ttl_days: int = 30           # refresh tokens expire after 30 idle days
    family_ttl_days: int = 90            # a login's rotation chain ends 90 days after login
    hash_concurrency: int = 2            # concurrent Argon2id computations (64 MiB each)
    analytics_concurrency: int = 2       # concurrent analytics computations (cache misses)
    trusted_proxies: tuple = ()          # peers whose X-Forwarded-For/-Proto are honoured
    require_https: bool = False          # reject requests a trusted proxy reports as plain HTTP
    rate_limits: dict = field(default_factory=dict)  # staging overrides "bucket=count/seconds,..." (never loosened silently)
    # M5 synchronization (docs/selfhosted/17-m5-design.md). "disabled" by default. "mock" talks only to the synthetic
    # Riot service (staging and tests). "live" also needs the operator's explicit activation in the database
    # (``riftlab-server sync activate-live``), so a configuration change alone never starts real collection.
    riot_collection: str = "disabled"
    riot_mock_url: str | None = None     # base URL of the synthetic Riot service; refused unless collection is "mock"
    riot_app_limits: str = "20:1,100:120"  # personal-key defaults; Riot's response headers replace them when present
    riot_reserve_fraction: float = 0.2   # share of every window kept for post-game and user refreshes
    sync_periodic_minutes: int = 0       # 0 disables the periodic tracked-account refresh
    sync_backfill_slice: int = 20        # matches per backfill slice (bounded work between preemption checks)
    sync_backfill_cap: int = 1000        # upper bound for any administrator's backfill request
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls, role: str):
        if role not in ROLES:
            raise ConfigError(f"Unknown server role {role!r}.")
        secrets_dir = Path(_env("SECRETS_DIR", "/run/secrets"))
        data_dir = Path(_env("DATA_DIR", "/data"))
        url = _env("DATABASE_URL")
        if url is None:
            host = _env("DB_HOST")
            if host is None:
                raise ConfigError("Set RIFTLAB_DATABASE_URL (SQLite or PostgreSQL) or RIFTLAB_DB_HOST.")
            password = read_secret(secrets_dir, "postgres_password", required=True)
            url = URL.create("postgresql+psycopg", username=_env("DB_USER", "riftlab"), password=password, host=host,
                             port=int(_env("DB_PORT", "5432")), database=_env("DB_NAME", "riftlab")).render_as_string(
                hide_password=False)
        else:
            parsed = make_url(url)
            if parsed.password:
                raise ConfigError("Do not put database passwords in RIFTLAB_DATABASE_URL; use the postgres_password secret.")
            if parsed.get_backend_name() == "postgresql" and (password := read_secret(secrets_dir, "postgres_password")):
                url = parsed.set(password=password).render_as_string(hide_password=False)
        return cls(role=role, database_url=url, secrets_dir=secrets_dir, data_dir=data_dir,
                   log_level=_env("LOG_LEVEL", "INFO").upper(),
                   heartbeat_seconds=float(_env("HEARTBEAT_SECONDS", "15")),
                   worker_stale_seconds=float(_env("WORKER_STALE_SECONDS", "60")),
                   poll_seconds=float(_env("POLL_SECONDS", "2")),
                   retry_delays=tuple(float(v) for v in _env("RETRY_DELAYS", "30,120,600").split(",")),
                   concurrency=max(1, min(4, int(_env("WORKER_CONCURRENCY", "1")))),
                   urgent_priority=int(_env("URGENT_PRIORITY", "3")),
                   max_load_per_cpu=float(_env("MAX_LOAD_PER_CPU", "1.5")),
                   min_available_mb=int(_env("MIN_AVAILABLE_MB", "768")),
                   maintenance_window=_env("MAINTENANCE_WINDOW", ""),
                   test_jobs=_env("ENABLE_TEST_JOBS", "0") == "1", staging=_env("STAGING", "0") == "1",
                   environment=_env("ENVIRONMENT", "staging" if _env("STAGING", "0") == "1" else "development"),
                   backup_dir=_path("BACKUP_DIR"), backup_public_key=_path("BACKUP_PUBLIC_KEY"),
                   import_dir=_path("IMPORT_DIR"), work_dir=_path("WORK_DIR"),
                   access_ttl_seconds=_bounded("ACCESS_TTL_SECONDS", 900, 60, 3600),
                   refresh_ttl_days=_bounded("REFRESH_TTL_DAYS", 30, 1, 90),
                   family_ttl_days=_bounded("FAMILY_TTL_DAYS", 90, 1, 365),
                   hash_concurrency=_bounded("AUTH_HASH_CONCURRENCY", 2, 1, 4),
                   analytics_concurrency=_bounded("ANALYTICS_CONCURRENCY", 2, 1, 4),
                   trusted_proxies=tuple(item.strip() for item in _env("TRUSTED_PROXIES", "").split(",") if item.strip()),
                   require_https=_env("REQUIRE_HTTPS", "0") == "1",
                   rate_limits=_rate_limits(_env("RATE_LIMITS", "")),
                   riot_collection=_collection(_env("RIOT_COLLECTION", "disabled")),
                   riot_mock_url=_env("RIOT_MOCK_URL"),
                   riot_app_limits=_limits(_env("RIOT_APP_LIMITS", "20:1,100:120")),
                   riot_reserve_fraction=float(_env("RIOT_RESERVE_FRACTION", "0.2")),
                   sync_periodic_minutes=_bounded("SYNC_PERIODIC_MINUTES", 0, 0, 1440),
                   sync_backfill_slice=_bounded("SYNC_BACKFILL_SLICE", 20, 1, 100),
                   sync_backfill_cap=_bounded("SYNC_BACKFILL_CAP", 1000, 0, 5000))

    @property
    def dialect(self):
        return make_url(self.database_url).get_backend_name()

    def redacted_url(self):
        return make_url(self.database_url).render_as_string(hide_password=True)

    def riot_api_key(self):
        """The Riot key, for the collection worker only."""
        if self.role != "worker":
            raise ConfigError("Only the worker may read the Riot API key.")
        return read_secret(self.secrets_dir, "riot_api_key")

    def token_pepper(self):
        """HMAC key for token, invitation and client digests. The API holds it; the worker and tools never do."""
        if self.role not in ("api", "test"):
            raise ConfigError("Only the API may read the token pepper.")
        value = read_secret(self.secrets_dir, "token_pepper", required=True)
        if len(value) < 32:
            raise ConfigError("Secret token_pepper must be at least 32 characters.")
        return value

    def riot_key_configured(self):
        if self.role != "worker":
            return None
        return bool(read_secret(self.secrets_dir, "riot_api_key"))


def _rate_limits(value):
    """Parse ``bucket=count/seconds`` overrides. Unknown buckets and non-positive values are configuration errors."""
    from riftlab.server.auth.ratelimit import LIMITS
    result = {}
    for item in filter(None, (part.strip() for part in value.split(","))):
        try:
            bucket, rest = item.split("=", 1)
            count, seconds = (int(number) for number in rest.split("/", 1))
        except ValueError:
            raise ConfigError(f"RIFTLAB_RATE_LIMITS entry {item!r} must look like bucket=count/seconds.") from None
        if bucket not in LIMITS or count < 1 or seconds < 1:
            raise ConfigError(f"RIFTLAB_RATE_LIMITS entry {item!r} names an unknown bucket or a non-positive value.")
        result[bucket] = (count, seconds)
    return result


def _collection(value):
    if value not in ("disabled", "mock", "live"):
        raise ConfigError("RIFTLAB_RIOT_COLLECTION must be disabled, mock or live.")
    return value


def _limits(value):
    from riftlab.riot import windows
    parsed = list(windows(value))
    if not parsed or len(parsed) != len([part for part in value.split(",") if part.strip()]):
        raise ConfigError("RIFTLAB_RIOT_APP_LIMITS must look like 20:1,100:120 (requests:seconds).")
    return value


def _bounded(name, default, low, high):
    value = int(_env(name, str(default)))
    if not low <= value <= high:
        raise ConfigError(f"RIFTLAB_{name} must be between {low} and {high}.")
    return value


def read_secret(directory: Path, name: str, *, required=False):
    """Read one named secret file. Returns None when absent unless required."""
    if name not in SECRET_NAMES:
        raise ConfigError(f"Unknown secret {name!r}.")
    path = Path(directory) / name
    if not path.is_file():
        if required:
            raise ConfigError(f"Secret file {name} is missing from the secrets directory.")
        return None
    if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077 and not os.environ.get("RIFTLAB_ALLOW_SHARED_SECRETS"):
        raise ConfigError(f"Secret file {name} must not be readable by group or others (chmod 600).")
    value = path.read_text(encoding="utf-8").strip()
    if not value or any(ord(char) < 33 or ord(char) > 126 for char in value):
        raise ConfigError(f"Secret file {name} is empty or contains invalid characters.")
    return value
