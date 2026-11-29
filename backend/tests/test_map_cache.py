"""Map boundary cells survive a wiped disk through the shared repository cache."""
from app import waterbodies as osm
from app.store import LocalRepository


def test_cell_round_trip_through_store(tmp_path, monkeypatch):
    repo = LocalRepository(tmp_path / "db.sqlite")
    monkeypatch.setenv("WATER_CACHE_DIR", str(tmp_path / "disk-a"))
    osm.configure_store(repo)
    try:
        rows = [{"id": "way/1", "kind": "건축물", "geometry": {"type": "Polygon", "coordinates": [[[127, 36], [127.001, 36], [127, 36.001], [127, 36]]]}}]
        key = (127.0, 36.0, 127.01, 36.01)
        osm._write_disk(key, rows, "map-features-v2")
        monkeypatch.setenv("WATER_CACHE_DIR", str(tmp_path / "disk-b"))  # a fresh instance: empty disk
        assert osm._read_disk(key, "map-features-v2") == rows
        assert (tmp_path / "disk-b").exists()  # refilled locally after the shared hit
    finally:
        osm.configure_store(None)
        repo.close()


def test_without_store_a_missing_cell_is_a_miss(tmp_path, monkeypatch):
    monkeypatch.setenv("WATER_CACHE_DIR", str(tmp_path))
    osm.configure_store(None)
    assert osm._read_disk((1.0, 2.0, 3.0, 4.0), "x") is None
