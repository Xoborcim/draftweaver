"""M5 automatic match synchronization (docs/selfhosted/17-m5-design.md).

* ``limiter``  - the one shared Riot budget (database-backed windows, headers, Retry-After, reserved headroom).
* ``riot_api`` - the worker's Riot client: strict TLS, no key outside the worker, classified failures.
* ``ingest``   - verified, atomic storage into the existing central archive (one canonical version per match).
* ``jobs``     - queue handlers: post-game, refresh, periodic, timelines, backfill, incremental derivation.
* ``service``  - permission-checked API operations (status, refresh, backfill, settings, post-game, requests).
* ``mock_riot``- the synthetic Riot service used by tests and staging. Real Riot is never contacted unless the
  operator explicitly activates live collection.
* ``features`` - reusable per-participant feature extraction for the later Relative Contribution Score (no scoring).
"""
