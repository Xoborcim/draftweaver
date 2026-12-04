"""Host resource signals for worker backpressure (Linux /proc; graceful fallback elsewhere).

Inside a container ``/proc/loadavg`` and ``/proc/meminfo`` describe the whole host, which is what matters on a shared
homelab: bulk work yields when Nextcloud, Ollama or other services are busy. The container's own memory limit is
read from cgroup v2 when present, so the worker also yields before it approaches its limit.
"""

from __future__ import annotations

from datetime import datetime, time as clock, timezone
import os
from pathlib import Path


def cpu_count():
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 1


def load_per_cpu():
    try:
        return float(Path("/proc/loadavg").read_text().split()[0]) / cpu_count()
    except (OSError, ValueError, IndexError):
        return None


def available_mb():
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError):
        pass
    return None


def cgroup_memory():
    """(used_mb, limit_mb) for this container under cgroup v2, or (None, None)."""
    try:
        used = int(Path("/sys/fs/cgroup/memory.current").read_text()) // (1 << 20)
        raw = Path("/sys/fs/cgroup/memory.max").read_text().strip()
        return used, None if raw == "max" else int(raw) // (1 << 20)
    except (OSError, ValueError):
        return None, None


def in_window(window: str, now: datetime | None = None):
    """True if ``now`` (UTC) is inside "HH:MM-HH:MM"; windows may wrap midnight. Empty means always."""
    if not window:
        return True
    start_text, end_text = window.split("-")
    start, end = clock.fromisoformat(start_text.strip()), clock.fromisoformat(end_text.strip())
    current = (now or datetime.now(timezone.utc)).time().replace(tzinfo=None)
    return start <= current < end if start <= end else current >= start or current < end


def snapshot():
    used, limit = cgroup_memory()
    return {"cpus": cpu_count(), "load_per_cpu": load_per_cpu(), "available_mb": available_mb(),
            "container_memory_mb": used, "container_limit_mb": limit}


def bulk_allowed(config, signals=None):
    """Whether low-priority (bulk) work may start now, and why not."""
    signals = signals or snapshot()
    if not in_window(config.maintenance_window):
        return False, "outside maintenance window"
    load = signals.get("load_per_cpu")
    if load is not None and load > config.max_load_per_cpu:
        return False, f"host load {load:.2f}/CPU above {config.max_load_per_cpu}"
    available = signals.get("available_mb")
    if available is not None and available < config.min_available_mb:
        return False, f"host memory {available} MB below {config.min_available_mb} MB"
    used, limit = signals.get("container_memory_mb"), signals.get("container_limit_mb")
    if used is not None and limit and used > 0.85 * limit:
        return False, f"worker memory {used}/{limit} MB above 85%"
    return True, None
