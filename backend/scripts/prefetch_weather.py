"""Download the long-term (평년) weather for known sites into the image.

Run during the Docker build after import_data.py, so that analyses of the
K-water reference plants and the demo candidates never wait on Open-Meteo at
request time, and so the cache survives redeploys (Render and Cloud Run disks
are not persistent). New sites are still fetched on first use.

Usage: python scripts/prefetch_weather.py [extra "lat,lon" ...]
"""

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import kwater, weather  # noqa: E402
from app.seed import seed_candidates  # noqa: E402


def sites(extra):
    points = []  # demo candidates first: they are what a first visitor analyses
    try:
        for entry in seed_candidates():
            candidate = entry[0] if isinstance(entry, tuple) else entry  # (candidate, designs)
            points.append((float(candidate["latitude"]), float(candidate["longitude"]), candidate.get("name")))
    except Exception as error:
        print(f"seed candidates skipped: {error}")
    for plant in kwater.load_registry():
        if plant.get("latitude") is not None and plant.get("longitude") is not None:
            points.append((float(plant["latitude"]), float(plant["longitude"]), plant.get("name", plant.get("id"))))
    for value in extra:
        latitude, longitude = (float(part) for part in value.split(","))
        points.append((latitude, longitude, value))
    unique = {}
    for latitude, longitude, name in points:
        unique.setdefault(weather.grid_point(latitude, longitude), name)
    return unique


def main(extra):
    """Best effort within PREFETCH_BUDGET_SECONDS (default 300): Open-Meteo's free
    limits allow only a few 30-year sites per minute-window, so the build fetches
    what fits (demo candidates first) and analyses fetch the rest on first use."""
    from shared_cache import use_shared_weather_cache
    use_shared_weather_cache()
    years = weather.long_term_years()
    targets = sites(extra)
    budget = float(os.getenv("PREFETCH_BUDGET_SECONDS", "300"))
    deadline = time.monotonic() + budget
    print(f"prefetching {years[0]}–{years[-1]} for {len(targets)} grid points into {weather.CACHE_DIR} (budget {budget:.0f}s)")
    complete = 0
    for (latitude, longitude), name in targets.items():
        left = deadline - time.monotonic()
        if left <= 0:
            print("  budget used up; remaining sites are fetched on first analysis")
            break
        try:
            status = weather.prepare(latitude, longitude, years, budget_seconds=left, wait=True)
        except Exception as error:
            print(f"  FAIL {latitude:.2f},{longitude:.2f}  {name}: {error}")
            continue
        complete += status["complete"]
        print(f"  {'ok  ' if status['complete'] else 'part'} {latitude:.2f},{longitude:.2f}  "
              f"{status['ready_years']}/{status['total_years']}y  {name}")
    print(f"done, {complete}/{len(targets)} sites complete")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
