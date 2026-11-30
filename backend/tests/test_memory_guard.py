"""512 MB guard: heavy requests wait for memory instead of stopping the whole instance."""
import pytest
from fastapi.testclient import TestClient

from app import main, memory
from app.main import create_app
from app.store import LocalRepository


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(LocalRepository(tmp_path / "db.sqlite3"), seed=False)) as app_client:
        yield app_client


def test_heavy_paths():
    assert memory.is_heavy("/api/roofprints") and memory.is_heavy("/api/siting/review")
    assert memory.is_heavy("/api/designs/abc/runs") and memory.is_heavy("/api/candidates/abc/weather")
    assert not memory.is_heavy("/api/health") and not memory.is_heavy("/api/projects")


def test_heavy_request_is_turned_away_when_memory_is_high(client, monkeypatch):
    monkeypatch.setattr(memory, "rss_mb", lambda: memory.LIMIT_MB + memory.MARGIN_MB + 10.)
    released = []
    monkeypatch.setattr(memory, "release", lambda: released.append(1))
    response = client.get("/api/roofprints", params={"west": 127, "south": 37, "east": 127.01, "north": 37.01})
    assert response.status_code == 503 and response.headers["retry-after"] == "10"
    assert "잠시" in response.json()["detail"] and released  # tried to free memory first
    assert client.get("/api/projects").status_code == 200  # light requests still work
    assert client.get("/api/health").json()["memory_mb"] == memory.LIMIT_MB + memory.MARGIN_MB + 10


def test_analysis_does_not_start_without_headroom(tmp_path, monkeypatch):
    repo = LocalRepository(tmp_path / "db.sqlite3")
    repo.put("runs", {"id": "r1", "status": "running"})
    monkeypatch.setattr(memory, "has_headroom", lambda limit=None: False)
    monkeypatch.setattr(main.time, "sleep", lambda seconds: None)
    main.execute_run(repo, "r1", {"candidate": {}, "design": {}})
    run = repo.get("runs", "r1")
    assert run["status"] == "failed" and "바빠" in run["error"]


def test_caches_are_cleared_before_turning_a_request_away(monkeypatch):
    levels = iter([memory.LIMIT_MB + 30., memory.LIMIT_MB + 30., memory.LIMIT_MB - 60.])
    monkeypatch.setattr(memory, "rss_mb", lambda: next(levels))
    monkeypatch.setattr(memory, "release", lambda: None)
    cleared = []
    monkeypatch.setattr(memory, "_cleaners", [lambda: cleared.append("map"), lambda: cleared.append("regions")])
    assert memory.has_headroom() is True
    assert cleared == ["map", "regions"]


def test_map_and_region_caches_register_cleaners():
    import app.main  # noqa: F401  (imports every module that registers)
    from app import waterbodies

    waterbodies._cache["x"] = (0, [])
    for clear in memory._cleaners:
        clear()
    assert not waterbodies._cache and waterbodies.MEMORY_CELLS <= 16


def test_a_high_resting_level_alone_does_not_block(monkeypatch):
    monkeypatch.setattr(memory, "rss_mb", lambda: memory.LIMIT_MB + 5.)
    monkeypatch.setattr(memory, "release", lambda: None)
    monkeypatch.setattr(memory, "_cleaners", [])
    assert memory.has_headroom() is True


def test_arrow_uses_the_system_pool():
    import pyarrow

    assert pyarrow.default_memory_pool().backend_name == "system"
