"""The team's daily correction formula (팀 실측 보정식) and its place in step ③."""
from copy import deepcopy

import numpy as np
import pandas as pd
import pytest

from app import energy_cache, team_model, weather
from app.engine import run_analysis
from tests.test_energy_cache import YEARS, snapshot, synthetic_frame  # noqa: F401  (fixture)


def with_rain(latitude, longitude, years):
    frame = synthetic_frame(latitude, longitude, years)
    frame["precip"] = np.where(frame.index.dayofyear % 5 == 0, 1., 0.)  # 24 mm every fifth day
    return frame


@pytest.fixture
def rainy_weather(monkeypatch):
    monkeypatch.setattr(weather, "hourly", with_rain)
    energy_cache.clear_memory()
    energy_cache.configure(None)
    yield
    energy_cache.clear_memory()


def test_formula_matches_team_coefficients():
    c = team_model.spec()["coefficients"]
    days = pd.DataFrame({"H": [4., 5.], "T": [20., 30.], "R": [0., 9.]})
    got = team_model.daily_kwh_per_kw(days, c).to_numpy()
    expected = [c["a"] * 4,  # every factor is 1 at H=4, T=20, R=0
                c["a"] * 5 * (1 - c["gamma"] * 10) * np.exp(c["eta"]) * 10 ** c["beta"]]
    assert got == pytest.approx(expected)


def test_daily_inputs_sum_local_days():
    frame = with_rain(36.79, 127.0, [2019])
    days = team_model.daily_inputs(frame)
    assert len(days) == 365
    first = frame[frame.index.date == frame.index[0].date()]
    assert days.iloc[0]["H"] == pytest.approx(first.ghi.sum() / 1000)
    assert days.iloc[0]["T"] == pytest.approx(first.temp_air.mean())
    assert team_model.daily_inputs(frame.drop(columns="precip")) is None


def test_team_basis_drives_energy_and_band(snapshot, rainy_weather):  # noqa: F811
    chosen = deepcopy(snapshot)
    chosen["design"]["equipment"]["energy_basis"] = "team"
    result = run_analysis(chosen)
    team = result["team_model"]
    assert result["energy_basis"] == "team"
    assert result["annual_kwh"] == pytest.approx(sum(row["team_kwh"] for row in result["monthly"]))
    assert result["annual_kwh"] == pytest.approx(team["annual_kwh"], rel=1e-9)
    assert team["annual_p10_kwh"] < team["annual_kwh"] < team["annual_p90_kwh"]
    assert result["stress"][0]["label"] == "검증 하한 P10"
    # physics stays available as the cross-check
    assert all(row["physics_kwh"] > 0 for row in result["monthly"])


def test_physics_choice_and_missing_precipitation(snapshot, rainy_weather, monkeypatch):  # noqa: F811
    chosen = deepcopy(snapshot)
    chosen["design"]["equipment"]["energy_basis"] = "physics"
    result = run_analysis(chosen)
    assert result["energy_basis"] == "physics" and result["team_model"] is not None

    monkeypatch.setattr(weather, "hourly", synthetic_frame)  # an old cache without precipitation
    energy_cache.clear_memory()
    chosen = deepcopy(snapshot)
    chosen["design"]["equipment"]["energy_basis"] = "team"
    result = run_analysis(chosen)
    assert result["team_model"] is None
    assert result["energy_basis"] in ("calibrated", "physics")
    assert any("강수" in warning for warning in result["provenance"]["warnings"])
