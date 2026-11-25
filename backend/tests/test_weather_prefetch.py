from datetime import date

import numpy as np
import pandas as pd

from app import weather
from app.engine import energy


def fake_download(calls):
    """Open-Meteo-shaped answer: hourly stamps 00:00..23:00 per date, shifted to interval start."""

    def download(latitude, longitude, start, end):
        calls.append((start, end))
        ends = pd.date_range(f"{start} 00:00", f"{end} 23:00", freq="h", tz=weather.TIMEZONE)
        values = (ends.asi8 // 3_600_000_000_000 % 100_000).astype(float)  # a function of the hour only
        frame = pd.DataFrame({name: values for name in weather.VARIABLES.values()}, index=ends - pd.Timedelta(hours=1))
        frame.index.name = "interval_start"
        return frame

    return download


def test_batched_years_match_single_year_files(tmp_path, monkeypatch):
    years = [2001, 2002, 2003]
    single_dir, batch_dir = tmp_path / "single", tmp_path / "batch"

    calls = []
    monkeypatch.setattr(weather, "_download", fake_download(calls))
    monkeypatch.setattr(weather, "CACHE_DIR", single_dir)
    for year in years:  # one year per call: the original path
        weather.hourly(36.8, 127.0, [year])
    assert len(calls) == 3

    calls.clear()
    monkeypatch.setattr(weather, "CACHE_DIR", batch_dir)
    batched = weather.hourly(36.8, 127.0, years)
    assert calls == [(date(2001, 1, 1), date(2003, 12, 31))]

    for year in years:
        name = weather._path(*weather.grid_point(36.8, 127.0), year).name
        a = pd.read_csv(single_dir / name, index_col=0)
        b = pd.read_csv(batch_dir / name, index_col=0)
        assert a.equals(b)

    # Cached: a second call downloads nothing.
    calls.clear()
    again = weather.hourly(36.8, 127.0, years)
    assert calls == []
    assert again.index.equals(batched.index)


def test_long_ranges_are_split(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(weather, "_download", fake_download(calls))
    monkeypatch.setattr(weather, "CACHE_DIR", tmp_path)
    weather.hourly(36.8, 127.0, list(range(1991, 2021)))
    assert len(calls) == 3  # 30 years, at most 10 per request


def test_solar_position_is_shared_and_read_only():
    index = pd.date_range("2020-01-01", periods=48, freq="h", tz=weather.TIMEZONE)
    first = energy.solar_position(index, 36.8, 127.0)
    second = energy.solar_position(index, 36.8, 127.0)
    assert first[0] is second[0]
    assert not first[0].flags.writeable
    other = energy.solar_position(index, 35.0, 127.0)
    assert other[0] is not first[0]


def test_sync_run_mode_finishes_inside_request(tmp_path, monkeypatch):
    """RUN_MODE=sync (Cloud Run) returns a finished run; no background thread is needed."""
    import app.engine
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.store import LocalRepository

    monkeypatch.setenv("RUN_MODE", "sync")
    monkeypatch.setattr(app.engine, "run_analysis", lambda snapshot: {"annual_kwh": 1})
    repo = LocalRepository(tmp_path / "sync.sqlite3")
    repo.put("projects", {"id": "p", "name": "p", "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-01T00:00:00+00:00"})
    repo.put("candidates", {"id": "c", "project_id": "p", "name": "c", "latitude": 36.8, "longitude": 127.0})
    repo.put("designs", {"id": "d", "project_id": "p", "candidate_id": "c", "name": "d"})
    with TestClient(create_app(repo, seed=False)) as client:
        response = client.post("/api/designs/d/runs")
        assert response.status_code == 202
        assert response.json()["status"] == "completed"
        assert client.get(f"/api/runs/{response.json()['id']}").json()["result"] == {"annual_kwh": 1}
    repo.close()


def test_sync_mode_startup_keeps_fresh_running_runs(tmp_path, monkeypatch):
    """A cold start must not fail a run that another instance is still computing."""
    from datetime import datetime, timezone
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.store import LocalRepository

    monkeypatch.setenv("RUN_MODE", "sync")
    repo = LocalRepository(tmp_path / "sweep.sqlite3")
    repo.put("meta", {"id": "schema_v2"})  # skip the one-time v1 cleanup
    fresh = datetime.now(timezone.utc).isoformat()
    repo.put("runs", {"id": "new", "status": "running", "created_at": fresh, "updated_at": fresh})
    repo.put("runs", {"id": "old", "status": "running", "created_at": "2020-01-01T00:00:00+00:00",
                      "updated_at": "2020-01-01T00:00:00+00:00"})
    with TestClient(create_app(repo, seed=False)):
        pass
    assert repo.get("runs", "new")["status"] == "running"
    assert repo.get("runs", "old")["status"] == "failed"
    repo.close()
