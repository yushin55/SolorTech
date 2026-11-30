"""Chunked physics (bounded memory on a 512 MB instance) must not change results."""
import numpy as np
import pandas as pd

from app import weather
from app.engine import energy
from app.schemas import Equipment


def frame(years):
    index = pd.date_range(f"{years[0]}-01-01", f"{years[-1]}-12-31 23:00", freq="h", tz=weather.TIMEZONE)
    hour, day = index.hour.to_numpy(), index.dayofyear.to_numpy()
    ghi = np.clip(800 * np.sin(np.pi * (hour - 6) / 12), 0, None) * (0.7 + 0.3 * np.sin(2 * np.pi * (day - 80) / 365))
    return pd.DataFrame({"ghi": ghi, "dni": ghi * .6, "dhi": ghi * .4,
                         "temp_air": 15 + 10 * np.sin(2 * np.pi * (day - 110) / 365), "wind_speed": 2.}, index=index)


def test_chunked_simulation_matches_one_pass(monkeypatch):
    weather_frame = frame([2019, 2020, 2021])
    durations = np.ones(len(weather_frame))
    equipment = {**Equipment().model_dump(), "module_count": 240}
    whole = energy.simulate(equipment, 36.79, 127.0, weather_frame, durations)
    monkeypatch.setattr(energy, "SOLAR_CHUNK", 5_000)  # several uneven chunks
    energy._SOLAR_CACHE.clear()
    chunked = energy._simulate_chunked(equipment, 36.79, 127.0, weather_frame, durations)
    np.testing.assert_allclose(chunked[0], whole[0], rtol=0, atol=1e-9)
    np.testing.assert_allclose(chunked[1], whole[1], rtol=0, atol=1e-9)


def test_chunked_solar_position_matches_one_pass(monkeypatch):
    midpoint = frame([2020]).index + pd.Timedelta(minutes=30)
    energy._SOLAR_CACHE.clear()
    whole = energy.solar_position(midpoint, 36.79, 127.0)
    monkeypatch.setattr(energy, "SOLAR_CHUNK", 3_000)
    energy._SOLAR_CACHE.clear()
    chunked = energy.solar_position(midpoint, 36.79, 127.0)
    np.testing.assert_allclose(chunked[0], whole[0], atol=1e-9)
    np.testing.assert_allclose(chunked[1], whole[1], atol=1e-9)
