"""Read-only acceptance checks for the provided 546-match production snapshot."""

import argparse
from contextlib import closing
import json
from math import isclose
from pathlib import Path

from riftlab.analytics import Filters, analytics
from riftlab.archive import Archive
from riftlab.config import Settings
from riftlab.db import connect


def verify(archive):
    solo = analytics(archive, Filters(queue=420))
    bottom = analytics(archive, Filters(queue=420, role="BOTTOM"))
    summary, adc = solo["summary"], bottom["summary"]
    expected = {
        "solo_games": (summary["games"], 144, 0), "solo_wins": (summary["wins"], 80, 0),
        "solo_win_rate": (summary["win_rate"]["value"], .5556, .0001),
        "solo_deaths": (summary["deaths"]["value"], 6.38, .01),
        "verified_deaths": (solo["first_death"]["verified_deaths"], 919, 0),
        "median_first_death_ms": (solo["first_death"]["median_ms"], 390000, 2000),
        "early_death_games": (summary["games_with_early_death"], 97, 0),
        "solo_champions": (summary["unique_champions"], 52, 0),
        "adc_games": (adc["games"], 109, 0), "adc_wins": (adc["wins"], 64, 0),
        "adc_win_rate": (adc["win_rate"]["value"], .5872, .0001),
        "adc_deaths": (adc["deaths"]["value"], 6.17, .01), "adc_cs_min": (adc["cs_min"]["value"], 6.06, .01),
        "adc_deathless_games": (bottom["deathless_comparison"]["deathless"]["games"], 35, 0),
        "adc_deathless_wins": (bottom["deathless_comparison"]["deathless"]["wins"], 26, 0),
        "adc_early_death_wins": (bottom["deathless_comparison"]["early_death"]["wins"], 38, 0),
    }
    checkpoints = {row["minute"]: row["cs"]["value"] for row in bottom["checkpoints"]}
    for minute, value in zip((5, 10, 15, 20, 25, 30), (19.4, 56.1, 90.9, 123.9, 152.4, 181.3)):
        expected[f"adc_total_cs_at_{minute}"] = checkpoints.get(minute), value, .051
    champions = {row["champion"]: row for row in bottom["champions"]}
    for name, games, wins, deaths in (("Jhin", 13, 9, 5.38), ("Ashe", 13, 10, 6.77),
                                       ("Sivir", 3, 3, 4), ("Kaisa", 9, 5, None)):
        row = champions.get(name, {})
        expected[f"{name}_games"] = row.get("games"), games, 0
        expected[f"{name}_wins"] = row.get("wins"), wins, 0
        if deaths is not None:
            expected[f"{name}_deaths"] = row.get("deaths", {}).get("value"), deaths, .01
    return {key: {"observed": observed, "expected": target, "passed": observed is not None and
                  isclose(observed, target, rel_tol=0, abs_tol=tolerance)}
            for key, (observed, target, tolerance) in expected.items()}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--database", type=Path, required=True)
    args = cli.parse_args()
    with closing(connect(args.database, read_only=True)) as db:
        checks = verify(Archive(db, Settings(database=args.database)))
    print(json.dumps(checks, indent=2))
    return int(not all(check["passed"] for check in checks.values()))


if __name__ == "__main__":
    raise SystemExit(main())
