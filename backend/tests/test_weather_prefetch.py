from datetime import date

import numpy as np
import pandas as pd

import pytest

from app import weather
from app.engine import energy


@pytest.fixture(autouse=True)
def fresh_rate_state(monkeypatch):
    weather._ledger.clear()
    weather._frames.clear()
    monkeypatch.setattr(weather, "MINUTE_BUDGET", 1e9)
    yield
    weather._ledger.clear()
    weather._frames.clear()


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
    assert calls == [(date(2001, 1, 1), date(2003, 12, 31))]  # one request (YEARS_PER_REQUEST = 3)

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
    assert len(calls) == 10  # 30 years, at most 3 per request (each stays well under the per-minute limit)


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
    monkeypatch.setattr(weather, "prepare", lambda *args, **kwargs: {"total_years": 30, "ready_years": 30,
                                                                     "complete": True, "retry_after_s": 0.})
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


def test_rate_limit_returns_progress_and_resumes(tmp_path, monkeypatch):
    """A 429 mid-way keeps the years already saved and reports when to retry."""
    calls = []
    real = fake_download(calls)
    state = {"limited": True}

    def download(latitude, longitude, start, end):
        if len(calls) == 1 and state["limited"]:
            state["limited"] = False
            raise weather.RateLimited(42)
        return real(latitude, longitude, start, end)

    monkeypatch.setattr(weather, "_download", download)
    monkeypatch.setattr(weather, "CACHE_DIR", tmp_path)
    years = list(range(2001, 2007))
    first = weather.prepare(36.8, 127.0, years, budget_seconds=30)
    assert first == {"total_years": 6, "ready_years": 3, "complete": False, "retry_after_s": 42.0}
    second = weather.prepare(36.8, 127.0, years, budget_seconds=30)
    assert second["complete"] and second["ready_years"] == 6
    assert [start.year for start, _ in calls] == [2001, 2004]  # nothing fetched twice


def test_pacing_stops_before_the_minute_limit(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(weather, "_download", fake_download(calls))
    monkeypatch.setattr(weather, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(weather, "MINUTE_BUDGET", 100)  # one 3-year request (~78) fits, two do not
    status = weather.prepare(36.8, 127.0, list(range(2001, 2007)), budget_seconds=30)
    assert len(calls) == 1 and not status["complete"] and status["retry_after_s"] > 0


def test_analysis_reports_incomplete_weather_instead_of_hanging(tmp_path, monkeypatch):
    def always_limited(latitude, longitude, start, end):
        raise weather.RateLimited(5)

    monkeypatch.setattr(weather, "_download", always_limited)
    monkeypatch.setattr(weather, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("WEATHER_MAX_WAIT_SECONDS", "0.2")
    with pytest.raises(ConnectionError, match="0/3년"):
        weather.hourly(36.8, 127.0, [2001, 2002, 2003])


def test_sync_run_waits_for_weather_with_409(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.store import LocalRepository

    monkeypatch.setenv("RUN_MODE", "sync")
    statuses = iter([{"total_years": 30, "ready_years": 9, "complete": False, "retry_after_s": 30.},
                     {"total_years": 30, "ready_years": 9, "complete": False, "retry_after_s": 30.}])
    monkeypatch.setattr(weather, "prepare", lambda *args, **kwargs: next(statuses))
    repo = LocalRepository(tmp_path / "w.sqlite3")
    repo.put("meta", {"id": "schema_v2"})
    repo.put("projects", {"id": "p", "name": "p", "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-01T00:00:00+00:00"})
    repo.put("candidates", {"id": "c", "project_id": "p", "name": "c", "latitude": 36.8, "longitude": 127.0})
    repo.put("designs", {"id": "d", "project_id": "p", "candidate_id": "c", "name": "d"})
    with TestClient(create_app(repo, seed=False)) as client:
        assert client.post("/api/candidates/c/weather").json()["ready_years"] == 9
        response = client.post("/api/designs/d/runs")
        assert response.status_code == 409 and "9/30년" in response.json()["detail"]
        assert repo.list("runs") == []  # no half-started run is left behind
    repo.close()
