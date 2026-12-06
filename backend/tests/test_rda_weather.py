"""지도 좌표 → 가장 가까운 농진청 관측지점 기상 요약."""
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app import rda
from app.main import create_app
from app.store import LocalRepository
from scripts import build_rda_weather as build


def test_bundled_summary_answers_a_point():
    result = rda.at(37.2636, 127.0286)  # 수원
    station = result["station"]
    assert "수원" in station["name"] and station["distance_km"] < 10
    assert len(station["normals"]) == 12 and len(result["nearby"]) == 2
    july = station["normals"][6]
    assert 20 < july["temp"] < 30 and july["precip"] > 150 and 80 < july["solar"] < 200
    assert 1150 < station["annual"]["solar"] < 1700 and station["recent"]


def test_far_point_and_suspect_sensor_are_explained(monkeypatch):
    monkeypatch.setattr(rda, "data", lambda: {"source": "s", "collected": "d", "notes": ["n"], "stations": [
        {"id": "1", "name": "A", "province": "P", "latitude": 37.0, "longitude": 127.0, "checks": ["센서 이상일 수 있습니다"]},
        {"id": "2", "name": "B", "province": "P", "latitude": 38.0, "longitude": 128.0, "checks": []}]})
    result = rda.at(36.5, 127.0)
    assert result["station"]["name"] == "A" and "떨어져" in result["notes"][0] and "센서 이상" in result["notes"][-1]


def test_summary_rules_drop_flagged_and_impossible_values():
    days = pd.date_range("2024-01-01", "2024-12-31", freq="D")
    frame = pd.DataFrame({"temp": 10., "temp_max": 15., "temp_min": 5., "humidity": 70., "wind": 1., "precip": 1.,
                          "solar": 14.4, "sunshine": 6., "flag": ""}, index=days)
    frame.loc["2024-01-01":"2024-01-20", "flag"] = "일사 이상값(>35 MJ/㎡)"  # 20 of 31 days → January solar unusable
    frame.loc["2024-02-01", "sunshine"] = 20.  # longer than any day
    summary = build.summarise(frame, {"id": "x", "name": "x", "province": "x", "latitude": 37, "longitude": 127})
    january, february = summary["normals"][0], summary["normals"][1]
    assert january["solar"] is None and january["years"]["solar"] == 0
    assert february["solar"] == pytest.approx(14.4 / 3.6 * 29, rel=1e-3)
    assert february["sunshine"] == pytest.approx(6 * 29, rel=1e-3)  # 20h day dropped, gap filled by the mean
    assert summary["annual"]["solar"] is None and summary["annual"]["precip"] == pytest.approx(366, rel=1e-3)


def test_endpoint(tmp_path):
    with TestClient(create_app(LocalRepository(tmp_path / "db.sqlite3"), seed=False)) as client:
        body = client.get("/api/weather/point", params={"latitude": 35.16, "longitude": 126.85}).json()
        assert body["station"]["distance_km"] < 40 and body["source"].startswith("농촌진흥청")
        assert client.get("/api/weather/point", params={"latitude": 40, "longitude": 127}).status_code == 422
