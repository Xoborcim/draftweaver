"""Feature extraction for the Rift Contribution Score (RCS, M5.1). Interfaces only: no scoring, no weights.

M5 keeps every participant's detail and timeline (raw and normalized), so M5.1 can compute RCS from stored data
without collecting anything new. This module fixes the pieces M5.1 builds on:

* ``FeatureExtractor``: a named, versioned function from one match summary (``riftlab.derived.summarize_view``) to
  named numeric features, declaring whether it needs the timeline. A feature that cannot be measured is ``None``,
  never a guess, so a match without a timeline simply has fewer features.
* ``FeatureVector``: the features of one player in one match plus what they were computed from.
* ``BenchmarkProvenance`` and ``describe``: descriptive distributions (median and quartiles with the sample size)
  that record exactly which population, queues, patches and dates they come from.

Rules carried forward from the M5 brief:

* Scoring is separate. Nothing here combines features into a score or ranks players.
* Personal and population data stay separate. ``population`` is ``personal`` (one account's own games) or ``group``
  (accounts tracked by one group); there is no ``population`` collection in M5.
* The 25,000-match research dataset is not a calibration source. ``BenchmarkProvenance`` refuses it for
  calibration, so a benchmark built from it can never be presented as one.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from statistics import median, quantiles
from typing import Callable, Mapping, Protocol

FEATURE_SET_VERSION = "rcs-features-1"
POPULATIONS = ("personal", "group")
PURPOSES = ("description", "calibration")
NOT_FOR_CALIBRATION = frozenset({"dataset_25k"})
MIN_SAMPLE = 20  # below this a benchmark is reported as insufficient, not as a distribution


class FeatureExtractor(Protocol):
    name: str
    version: int
    requires_timeline: bool

    def __call__(self, summary: Mapping) -> dict[str, float | None]: ...


@dataclass(frozen=True)
class Extractor:
    name: str
    version: int
    requires_timeline: bool
    function: Callable[[Mapping], dict]

    def __call__(self, summary):
        if self.requires_timeline and not (summary.get("facts") or {}).get("timeline"):
            return {key: None for key in self.function({"facts": {}})}
        return self.function(summary)


def _ratio(numerator, denominator):
    return numerator / denominator if numerator is not None and denominator else None


def _core(s):
    minutes = (s.get("duration_s") or 0) / 60
    return {"kda": s.get("kda"), "cs_per_min": s.get("cs_min"), "damage_share": s.get("damage_share"),
            "gold_share": s.get("gold_share"), "kill_participation": s.get("kill_participation"),
            "vision_per_min": _ratio(s.get("vision_score"), minutes),
            "dead_share": _ratio(s.get("time_dead_s"), s.get("duration_s"))}


def _laning(s):
    f = s.get("facts") or {}
    return {f"{key}_diff_at_{minute}": f.get(f"{key}_diff_at_{minute}") for key in ("cs", "gold", "xp")
            for minute in (10, 15)} | {"team_gold_diff_at_10": f.get("team_gold_diff_at_10")}


def _deaths(s):
    f = s.get("facts") or {}
    mid = f.get("mid_deaths")
    return {"early_deaths": f.get("early_deaths"),
            "first_death_min": f["first_death_ms"] / 60_000 if f.get("first_death_ms") is not None else None,
            "mid_deaths_per_10": mid * 10 / f["mid_minutes"] if mid is not None and f.get("mid_minutes") else None}


EXTRACTORS: tuple[Extractor, ...] = (
    Extractor("core", 1, False, _core),
    Extractor("laning", 1, True, _laning),
    Extractor("deaths", 1, True, _deaths),
)


@dataclass(frozen=True)
class FeatureVector:
    match_id: str
    queue_id: int | None
    patch: str | None
    role: str | None
    champion_id: int | None
    timeline: bool
    features: dict[str, float | None]
    extractors: dict[str, int]
    feature_set: str = FEATURE_SET_VERSION


def extract(summary: Mapping, extractors=EXTRACTORS) -> FeatureVector:
    """Features of the summarized player in one match. Remakes (``eligible`` false) yield no features."""
    features: dict[str, float | None] = {}
    if summary.get("eligible", True):
        for extractor in extractors:
            features.update(extractor(summary))
    return FeatureVector(match_id=summary["match_id"], queue_id=summary.get("queue_id"), patch=summary.get("patch"),
                         role=summary.get("role"), champion_id=summary.get("champion_id"),
                         timeline=bool((summary.get("facts") or {}).get("timeline")), features=features,
                         extractors={e.name: e.version for e in extractors})


@dataclass(frozen=True)
class BenchmarkProvenance:
    population: str                  # personal | group
    source: str                      # e.g. "server_archive"; never "dataset_25k" for calibration
    purpose: str                     # description | calibration
    sample_size: int
    with_timeline: int
    queues: tuple[int, ...]
    patches: tuple[str, ...]
    first_match_ms: int | None
    last_match_ms: int | None
    feature_set: str = FEATURE_SET_VERSION
    generated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def __post_init__(self):
        if self.population not in POPULATIONS:
            raise ValueError(f"population must be one of {POPULATIONS}")
        if self.purpose not in PURPOSES:
            raise ValueError(f"purpose must be one of {PURPOSES}")
        if self.purpose == "calibration" and self.source in NOT_FOR_CALIBRATION:
            raise ValueError(f"{self.source} is not a calibration source")


def describe(vectors, summaries, feature: str, *, population: str, source: str = "server_archive",
             purpose: str = "description") -> dict:
    """Median and quartiles of one feature with full provenance. Descriptive only; no percentile scoring."""
    values = [v.features.get(feature) for v in vectors]
    present = [value for value in values if value is not None]
    started = [s.get("started_ms") for s in summaries if s.get("started_ms") is not None]
    provenance = BenchmarkProvenance(
        population=population, source=source, purpose=purpose, sample_size=len(present),
        with_timeline=sum(v.timeline for v in vectors if v.features.get(feature) is not None),
        queues=tuple(sorted({v.queue_id for v in vectors if v.queue_id is not None})),
        patches=tuple(sorted({v.patch for v in vectors if v.patch})),
        first_match_ms=min(started) if started else None, last_match_ms=max(started) if started else None)
    result = {"feature": feature, "n": len(present), "missing": len(values) - len(present),
              "provenance": asdict(provenance)}
    if len(present) < MIN_SAMPLE:
        return {**result, "sufficient": False}
    p25, _, p75 = quantiles(present, n=4)
    return {**result, "sufficient": True, "median": median(present), "p25": p25, "p75": p75}
