"""Shared identifier definitions for personal analytics (RiftLab) and population statistics (Draftweaver).

Both engines must agree on what a champion, role, queue, patch and region are before any population statistic is
compared with a personal one. This module is the single reference; it holds no data and performs no I/O.

* **Champion**: Riot's numeric ``championId`` is the identity. Names are display labels that can change; Draftweaver's
  recovered dataset stores names, so ``champion_key`` normalizes them for joining against ``participants.champion_name``.
* **Role**: Match-V5 ``teamPosition`` values. Draftweaver uses the same five labels.
* **Queue**: numeric ``queueId``. Draftweaver labels ``solo`` and ``flex`` map to 420 and 440.
* **Patch**: ``major.minor`` taken from ``gameVersion`` (``16.23.123.4567`` -> ``16.23``) or an asset version
  (``16.23.1`` -> ``16.23``).
* **Region**: the platform (``NA1``, ``EUW1``, ...) identifies the shard; the routing region (``americas``,
  ``europe``, ``asia``, ``sea``) is derived from it. Draftweaver stores platforms in lower case.

Population data stays in its own tables and never feeds personal analytics, and personal data never feeds
population statistics (see docs/selfhosted/09-m2-operations.md).
"""

from __future__ import annotations

import re
import unicodedata

ROLES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
QUEUES = {420: "solo", 440: "flex"}
QUEUE_IDS = {label: queue for queue, label in QUEUES.items()}
PLATFORMS = {"NA1": "americas", "BR1": "americas", "LA1": "americas", "LA2": "americas", "EUW1": "europe",
             "EUN1": "europe", "TR1": "europe", "RU": "europe", "ME1": "europe", "KR": "asia", "JP1": "asia",
             "OC1": "sea", "SG2": "sea", "TW2": "sea", "VN2": "sea", "PH2": "sea", "TH2": "sea"}
ROUTING_REGIONS = tuple(sorted(set(PLATFORMS.values())))
_PATCH = re.compile(r"^(\d+)\.(\d+)(?:\.|$)")


def role(value):
    """Canonical role or ``None`` (empty, ``Invalid`` and unknown positions are not roles)."""
    text = str(value or "").strip().upper()
    return text if text in ROLES else None


def queue_id(value):
    """Numeric queue from an ID or a Draftweaver label (``solo``/``flex``). Unknown labels return ``None``."""
    if isinstance(value, int):
        return value
    text = str(value or "").strip().lower()
    if text.isdigit():
        return int(text)
    return QUEUE_IDS.get(text)


def patch(version):
    """``major.minor`` from a game or asset version string, or ``None``."""
    match = _PATCH.match(str(version or ""))
    return f"{int(match.group(1))}.{int(match.group(2))}" if match else None


def platform(value):
    text = str(value or "").strip().upper()
    return text if text in PLATFORMS else None


def routing_region(platform_value):
    canonical = platform(platform_value)
    return PLATFORMS[canonical] if canonical else None


def champion_key(name):
    """Join key for champion display names across sources: case, spacing, punctuation and accents ignored."""
    text = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", text.lower()) or None
