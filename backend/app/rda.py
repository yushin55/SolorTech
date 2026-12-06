"""지도에서 누른 좌표의 기상정보 — 가장 가까운 농촌진흥청 농업기상 관측지점(206곳) 요약.

``app/rda/stations.json.gz`` 는 ``scripts/build_rda_weather.py`` 로 일 자료에서 만든 요약이다
(월 평년값·연도별 값·최근 12개월). 일 자료 원본은 서버에 두지 않는다.
"""

import gzip
import json
import math
import os
from functools import lru_cache
from pathlib import Path

DATA_FILE = Path(os.getenv("RDA_WEATHER_FILE", Path(__file__).with_name("rda") / "stations.json.gz"))
FAR_KM = 30  # 이보다 멀면 화면에 '거리가 멀어 차이가 클 수 있음' 안내


@lru_cache(maxsize=1)
def data():
    if not DATA_FILE.exists():
        return None
    with gzip.open(DATA_FILE, "rt", encoding="utf-8") as handle:
        return json.load(handle)


def distance_km(latitude, longitude, row):
    lat1, lat2 = math.radians(latitude), math.radians(row["latitude"])
    dlat, dlon = lat2 - lat1, math.radians(row["longitude"] - longitude)
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 6371.0088 * 2 * math.asin(min(1., math.sqrt(a)))


def at(latitude, longitude, count=3):
    """Nearest station's summary (+ the next nearest as alternatives), or None without data."""
    payload = data()
    if payload is None:
        return None
    ranked = sorted(payload["stations"], key=lambda row: distance_km(latitude, longitude, row))
    best = ranked[0]
    distance = distance_km(latitude, longitude, best)
    notes = list(payload["notes"]) + list(best.get("checks") or [])
    if distance > FAR_KM:
        notes.insert(0, f"가장 가까운 관측지점이 {distance:.0f} km 떨어져 있어 실제 위치와 차이가 클 수 있습니다.")
    return {"station": {**best, "distance_km": round(distance, 1)},
            "nearby": [{"id": row["id"], "name": row["name"], "province": row["province"],
                        "distance_km": round(distance_km(latitude, longitude, row), 1)} for row in ranked[1:count]],
            "source": payload["source"], "collected": payload["collected"], "notes": notes}
