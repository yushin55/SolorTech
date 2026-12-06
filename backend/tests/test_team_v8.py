"""팀 v8 예측식 서버 연결: 원본 코드와 같은 값, 관측소 기준, 기간별 범위, 자료 없을 때 대체."""
from copy import deepcopy
from datetime import date

import numpy as np
import pandas as pd
import pytest

from app import team_v8
from app.engine import run_analysis
from app.v8 import solartech_pv_forecast as v8
from tests.test_energy_cache import snapshot  # noqa: F401  (fixture)
from tests.test_team_model import rainy_weather  # noqa: F401  (fixture)


def observations(stations):
    rows = []
    rng = np.random.default_rng(1)
    for station_id, (name, first_year) in stations.items():
        days = pd.date_range(f"{first_year}-01-01", "2026-07-31", freq="D")
        season = np.sin(2 * np.pi * (days.dayofyear - 80) / 365)
        rows.append(pd.DataFrame({
            "station_id": station_id, "date": days, "station_name": name,
            "temperature_c": 12 + 12 * season, "ghi_kwh_m2": np.clip(3.8 + 1.5 * season + rng.normal(0, .8, len(days)), 0, None),
            "rain_mm": rng.exponential(3, len(days)) * (rng.random(len(days)) < .3),
            "sunshine_ratio": rng.uniform(0, 1, len(days))}))
    return pd.concat(rows, ignore_index=True)


@pytest.fixture
def stations(tmp_path, monkeypatch):
    # 서청주(181)는 가깝지만 2022년부터, 청주(131)는 2000년부터
    frame = observations({181: ("서청주", 2022), 131: ("청주", 2000)})
    path = tmp_path / "observations.npz"
    team_v8.write(frame, path)
    monkeypatch.setattr(team_v8, "DATA_FILE", path)
    team_v8.forecaster.cache_clear()
    yield frame
    team_v8.forecaster.cache_clear()


def test_matches_original_code_with_ten_year_rule(stations, tmp_path):
    csv = tmp_path / "obs.csv"
    stations.rename(columns={"date": "일자", "station_id": "관측소번호", "station_name": "관측소명",
                             "temperature_c": "평균기온(℃)", "ghi_kwh_m2": "일사량(kWh/m2)",
                             "rain_mm": "일강수량(mm)", "sunshine_ratio": "일조율"}).to_csv(csv, index=False)
    original = v8.PVForecaster(csv, min_history_months=10).predict(
        latitude=36.79, longitude=127.0, capacity_kw=1000, tilt_deg=30, azimuth_deg=180, as_of="2026-11-30")
    ours = team_v8.forecast(36.79, 127.0, 1000, 30, 180, as_of=date(2026, 11, 30))
    assert ours["station"]["name"] == "청주" and ours["station"]["min_history_years"] == 10
    assert ours["period"] == "2026-12 ~ 2027-11"
    assert ours["annual_kwh"] == pytest.approx(original["annual_kwh"], abs=0.01)
    for mine, theirs in zip(ours["monthly"], original["monthly"]):
        assert mine["period"] == theirs["month"]
        assert mine["energy_kwh"] == pytest.approx(theirs["predicted_kwh"], abs=0.01)


def test_range_comes_from_whole_past_periods(stations):
    result = team_v8.forecast(36.79, 127.0, 1000, 30, 180, as_of="2026-11-30")
    totals = [row["energy_kwh"] for row in result["periods"]]
    assert len(totals) >= team_v8.MIN_PERIODS
    assert all(" ~ " in row["period"] for row in result["periods"])
    assert result["annual_conservative_kwh"] == pytest.approx(np.percentile(totals, 10))
    assert result["annual_optimistic_kwh"] == pytest.approx(np.percentile(totals, 90))
    assert result["annual_conservative_kwh"] < result["annual_kwh"] < result["annual_optimistic_kwh"]
    assert result["range_label"] == "과거 관측소 기상으로 시뮬레이션한 신규 후보지의 12개월 예상 발전량 범위"


def test_seasonal_tilts_and_shading(stations):
    fixed = team_v8.forecast(36.79, 127.0, 1000, 30, 180, as_of="2026-11-30")
    shaded = team_v8.forecast(36.79, 127.0, 1000, 30, 180, factor=.9, as_of="2026-11-30")
    assert shaded["annual_kwh"] == pytest.approx(fixed["annual_kwh"] * .9)
    seasonal = team_v8.forecast(36.79, 127.0, 1000, 30, 180, {"spring": 25, "summer": 10, "autumn": 30, "winter": 45},
                                as_of="2026-11-30")
    tilts = {row["month"]: row["tilt"] for row in seasonal["monthly"]}
    assert tilts[1] == 45 and tilts[7] == 10 and tilts[4] == 25 and tilts[10] == 30
    assert seasonal["annual_kwh"] != pytest.approx(fixed["annual_kwh"])


def test_missing_data_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(team_v8, "DATA_FILE", tmp_path / "none.npz")
    team_v8.forecaster.cache_clear()
    assert team_v8.forecast(36.79, 127.0, 1000, 30, 180) is None
    team_v8.forecaster.cache_clear()


def test_v8_is_the_default_basis_in_step_three(stations, snapshot, rainy_weather):  # noqa: F811
    run = deepcopy(snapshot)
    run["design"]["equipment"].pop("energy_basis", None)
    run["as_of"] = "2026-11-30"
    result = run_analysis(run)
    v8_result = result["team_v8"]
    assert result["energy_basis"] == "v8"
    assert result["annual_kwh"] == pytest.approx(v8_result["annual_kwh"])
    assert result["annual_kwh"] == pytest.approx(sum(row["v8_kwh"] for row in result["monthly"]))
    january = next(row for row in result["monthly"] if row["month"] == 1)
    assert january["period"] == "2027-01" and january["p10_kwh"] < january["energy_kwh"] < january["p90_kwh"]
    assert result["stress"][0]["label"] == "보수적 예상 P90"
    assert result["team_model"] is not None  # v1 stays as a comparison


def test_falls_back_to_team_formula_without_station_data(snapshot, rainy_weather, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(team_v8, "DATA_FILE", tmp_path / "none.npz")
    team_v8.forecaster.cache_clear()
    result = run_analysis(deepcopy(snapshot))
    assert result["energy_basis"] == "team" and result["team_v8"] is None
    assert any("v8" in warning for warning in result["provenance"]["warnings"])
    team_v8.forecaster.cache_clear()


def test_merged_stations_pick_nearer_station_with_ten_years():
    from datetime import date
    model = team_v8.forecaster()
    assert len(model.histories) >= 30  # 33곳 + 63곳 합친 자료
    result = team_v8.forecast(36.59, 128.78, 1000, 30, 180, as_of=date(2026, 11, 30))  # 안동댐
    assert result["station"]["name"] == "안동" and result["station"]["distance_km"] < 10


def test_build_fills_dry_day_rain():
    import importlib.util
    from pathlib import Path
    import pandas as pd
    path = Path(__file__).resolve().parents[1] / "scripts" / "build_v8_weather.py"
    spec = importlib.util.spec_from_file_location("build_v8_weather", path)
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    frame = pd.DataFrame({"temperature_c": [1.0, None], "ghi_kwh_m2": [2.0, 2.0],
                          "sunshine_ratio": [.5, .5], "rain_mm": [None, None]})
    filled = build.fill_dry_days(frame).rain_mm.tolist()
    assert filled[0] == 0.0 and pd.isna(filled[1])
