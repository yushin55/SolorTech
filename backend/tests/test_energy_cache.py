"""The energy cache must never change a result, only skip recomputation."""
import json
from copy import deepcopy

import numpy as np
import pandas as pd
import pytest
from pyproj import CRS, Transformer
from shapely.geometry import box, mapping
from shapely.ops import transform

from app import energy_cache, objectstore, weather
from app.engine import run_analysis
from app.schemas import Costs, Equipment, Finance
from app.store import LocalRepository

ASAN = (36.7898, 127.0018)
YEARS = [2019, 2020]


def synthetic_frame(latitude, longitude, years):
    index = pd.date_range(f"{min(years)}-01-01", f"{max(years)}-12-31 23:00", freq="h", tz=weather.TIMEZONE)
    hour, day = index.hour.to_numpy(), index.dayofyear.to_numpy()
    ghi = np.clip(800 * np.sin(np.pi * (hour - 6) / 12), 0, None) * (0.7 + 0.3 * np.sin(2 * np.pi * (day - 80) / 365))
    frame = pd.DataFrame({"ghi": ghi, "dni": ghi * .6, "dhi": ghi * .4,
                          "temp_air": 15 + 10 * np.sin(2 * np.pi * (day - 110) / 365), "wind_speed": 2.}, index=index)
    frame.index.name = "interval_start"
    frame.attrs.update(source="synthetic", interval_minutes=60, time_convention="start")
    return frame


@pytest.fixture
def snapshot():
    candidate = {"latitude": ASAN[0], "longitude": ASAN[1], "name": "캐시 검증", "exclusions": [],
                 "grid_point": None, "cable_distance_m": 20, "site_type": "floating"}
    local = CRS.from_proj4(f"+proj=aeqd +lat_0={ASAN[0]} +lon_0={ASAN[1]} +units=m")
    inverse = Transformer.from_crs(local, "EPSG:4326", always_xy=True)
    candidate["geometry"] = mapping(transform(inverse.transform, box(-60, -60, 60, 60)))
    design = {"equipment": {**Equipment().model_dump(), "module_count": 240},
              "costs": Costs().model_dump(), "finance": Finance().model_dump()}
    return {"candidate": candidate, "design": design, "weather": {"years": YEARS}}


@pytest.fixture
def counted_weather(monkeypatch):
    calls = []

    def hourly(latitude, longitude, years):
        calls.append(tuple(years))
        return synthetic_frame(latitude, longitude, years)

    monkeypatch.setattr(weather, "hourly", hourly)
    energy_cache.clear_memory()
    energy_cache.configure(None)
    yield calls
    energy_cache.clear_memory()
    energy_cache.configure(None)


def canonical(result):
    return json.loads(json.dumps(result, sort_keys=True, default=float))


def test_cached_result_is_identical_and_skips_weather(snapshot, counted_weather):
    first = run_analysis(deepcopy(snapshot))
    assert len(counted_weather) == 1
    second = run_analysis(deepcopy(snapshot))
    assert len(counted_weather) == 1  # served from cache: no weather load, no physics
    assert canonical(first) == canonical(second)


def test_cost_and_price_edits_reuse_energy(snapshot, counted_weather):
    base = run_analysis(deepcopy(snapshot))
    edited = deepcopy(snapshot)
    edited["design"]["finance"]["price_per_kwh"] = edited["design"]["finance"].get("price_per_kwh", 150) + 20
    edited["design"]["costs"]["module_unit_price"] = 400
    changed = run_analysis(edited)
    assert len(counted_weather) == 1
    assert changed["annual_kwh"] == base["annual_kwh"]
    assert changed["steps"]["costs"]["total"] != base["steps"]["costs"]["total"]


def test_energy_inputs_change_the_key(snapshot, counted_weather):
    base = run_analysis(deepcopy(snapshot))
    for change in ({"tilt_mode": "manual", "tilt": 20}, {"module_count": 200}, {"system_loss_pct": 20}):
        edited = deepcopy(snapshot)
        edited["design"]["equipment"].update(change)
        result = run_analysis(edited)
        # the physics result is what the cache stores (v8 ignores system loss by design)
        assert result["physics"]["annual_kwh"] != base["physics"]["annual_kwh"], change
    assert len(counted_weather) == 4
    moved = deepcopy(snapshot)
    moved["candidate"]["latitude"] += .001
    run_analysis(moved)
    assert len(counted_weather) == 5


def test_cache_persists_in_repository(snapshot, counted_weather, tmp_path):
    repository = LocalRepository(tmp_path / "cache.sqlite3")
    energy_cache.configure(repository)
    first = run_analysis(deepcopy(snapshot))
    energy_cache.clear_memory()  # as after a restart or on another instance
    second = run_analysis(deepcopy(snapshot))
    assert len(counted_weather) == 1
    assert canonical(first) == canonical(second)
    assert len(repository.list(energy_cache.KIND)) == 1
    repository.close()


def test_broken_repository_is_only_a_miss(snapshot, counted_weather):
    class Broken:
        def get(self, kind, identifier):
            raise RuntimeError("down")

        def put(self, kind, value):
            raise RuntimeError("down")

    energy_cache.configure(Broken())
    result = run_analysis(deepcopy(snapshot))
    assert result["annual_kwh"] > 0


def test_weather_shared_through_object_store(tmp_path, monkeypatch):
    """A year another instance already fetched comes from R2, not Open-Meteo."""
    remote = {}
    monkeypatch.setattr(objectstore, "enabled", lambda: True)
    monkeypatch.setattr(objectstore, "upload", lambda path, key: remote.__setitem__(key, open(path, "rb").read()) or True)

    def download(key, path):
        if key not in remote:
            return False
        open(path, "wb").write(remote[key])
        return True

    monkeypatch.setattr(objectstore, "download", download)
    calls = []

    def fake_download(latitude, longitude, start, end):
        calls.append((start, end))
        ends = pd.date_range(f"{start} 00:00", f"{end} 23:00", freq="h", tz=weather.TIMEZONE)
        values = (ends.asi8 // 3_600_000_000_000 % 100_000).astype(float)
        frame = pd.DataFrame({name: values for name in weather.VARIABLES.values()}, index=ends - pd.Timedelta(hours=1))
        frame.index.name = "interval_start"
        return frame

    monkeypatch.setattr(weather, "_download", fake_download)
    monkeypatch.setattr(weather, "CACHE_DIR", tmp_path / "instance-a")
    monkeypatch.setattr(weather, "MINUTE_BUDGET", 1e9)
    weather._ledger.clear()
    weather._frames.clear()
    first = weather.hourly(*ASAN, [2001, 2002, 2003])
    assert len(calls) == 1 and len(remote) == 3

    monkeypatch.setattr(weather, "CACHE_DIR", tmp_path / "instance-b")  # a fresh instance
    weather._frames.clear()
    second = weather.hourly(*ASAN, [2001, 2002, 2003])
    assert len(calls) == 1  # nothing downloaded again
    assert first.equals(second)
    weather._frames.clear()


def test_weather_shared_through_repository(tmp_path, monkeypatch):
    """Without R2, a persistent repository (Firestore on Spark) shares downloaded years."""
    documents = {}

    class Store:
        def get(self, kind, identifier):
            return documents.get((kind, identifier))

        def put(self, kind, value):
            documents[(kind, value["id"])] = json.loads(json.dumps(value))

    monkeypatch.setattr(objectstore, "enabled", lambda: False)
    calls = []

    def fake_download(latitude, longitude, start, end):
        calls.append((start, end))
        ends = pd.date_range(f"{start} 00:00", f"{end} 23:00", freq="h", tz=weather.TIMEZONE)
        values = (ends.asi8 // 3_600_000_000_000 % 100_000).astype(float)
        frame = pd.DataFrame({name: values for name in weather.VARIABLES.values()}, index=ends - pd.Timedelta(hours=1))
        frame.index.name = "interval_start"
        return frame

    monkeypatch.setattr(weather, "_download", fake_download)
    monkeypatch.setattr(weather, "MINUTE_BUDGET", 1e9)
    weather._ledger.clear()
    weather.configure_store(Store())
    try:
        monkeypatch.setattr(weather, "CACHE_DIR", tmp_path / "before-redeploy")
        weather._frames.clear()
        first = weather.hourly(*ASAN, [2001, 2002, 2003])
        assert len(calls) == 1 and len(documents) == 3
        monkeypatch.setattr(weather, "CACHE_DIR", tmp_path / "after-redeploy")  # empty disk
        weather._frames.clear()
        second = weather.hourly(*ASAN, [2001, 2002, 2003])
        assert len(calls) == 1 and first.equals(second)
    finally:
        weather.configure_store(None)
        weather._frames.clear()
