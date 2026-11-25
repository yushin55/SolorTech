"""Download the long-term (평년) weather for known sites into the image.

Run during the Docker build after import_data.py, so that analyses of the
K-water reference plants and the demo candidates never wait on Open-Meteo at
request time, and so the cache survives redeploys (Render and Cloud Run disks
are not persistent). New sites are still fetched on first use.

Usage: python scripts/prefetch_weather.py [extra "lat,lon" ...]
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import kwater, weather  # noqa: E402
from app.seed import seed_candidates  # noqa: E402


def sites(extra):
    points = []
    for plant in kwater.load_registry():
        if plant.get("latitude") is not None and plant.get("longitude") is not None:
            points.append((float(plant["latitude"]), float(plant["longitude"]), plant.get("name", plant.get("id"))))
    try:
        for candidate in seed_candidates():
            points.append((float(candidate["latitude"]), float(candidate["longitude"]), candidate.get("name")))
    except Exception as error:  # seed sites are optional; plants are the priority
        print(f"seed candidates skipped: {error}")
    for value in extra:
        latitude, longitude = (float(part) for part in value.split(","))
        points.append((latitude, longitude, value))
    unique = {}
    for latitude, longitude, name in points:
        unique.setdefault(weather.grid_point(latitude, longitude), name)
    return unique


def main(extra):
    years = weather.long_term_years()
    targets = sites(extra)
    print(f"prefetching {years[0]}–{years[-1]} for {len(targets)} grid points into {weather.CACHE_DIR}")
    failures = 0
    for (latitude, longitude), name in targets.items():
        try:
            weather.hourly(latitude, longitude, years)
            print(f"  ok  {latitude:.2f},{longitude:.2f}  {name}")
        except Exception as error:
            failures += 1
            print(f"  FAIL {latitude:.2f},{longitude:.2f}  {name}: {error}")
    print(f"done, {failures} failed")
    return 1 if failures == len(targets) and targets else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
