import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("fetch_data", Path(__file__).parents[1] / "scripts" / "fetch_data.py")
fetch_data = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fetch_data)


class Blob:
    def __init__(self, name, body=b"x"):
        self.name, self.body = name, body

    def download_to_filename(self, path):
        Path(path).write_bytes(self.body)


def test_bucket_keeps_folders_and_skips_git(tmp_path):
    blobs = [Blob("SolarTech-data/solartech/설비.csv", b"a"), Blob("SolarTech-data/63개관측소.zip"),
             Blob("SolarTech-data/.git/config"), Blob("SolarTech-data/sub/"), Blob("other/x.csv")]
    assert fetch_data.from_bucket(blobs, "SolarTech-data/", tmp_path) == 2
    assert (tmp_path / "solartech" / "설비.csv").read_bytes() == b"a"
    assert not (tmp_path / ".git").exists()


def test_bucket_rejects_paths_outside(tmp_path):
    with pytest.raises(ValueError):
        fetch_data.from_bucket([Blob("p/../../evil")], "p", tmp_path)


def test_storage_failure_falls_back_to_repo(tmp_path, monkeypatch):
    token = tmp_path / "token"
    token.write_text("t")
    monkeypatch.setattr(fetch_data, "download_bucket", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("403")))
    monkeypatch.setattr(fetch_data, "download", lambda repo, tok: b"tar")
    monkeypatch.setattr(fetch_data, "extract", lambda data, dest: 3)
    env = {"DATA_BUCKET": "b", "DATA_REPO": "o/r"}
    assert fetch_data.fetch(tmp_path / "raw", env, secret=lambda name: token) == "repo"


def test_storage_used_when_it_has_files(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch_data, "download_bucket", lambda *a, **k: 5)
    env = {"DATA_BUCKET": "b", "DATA_PREFIX": "p", "DATA_REPO": "o/r"}
    assert fetch_data.fetch(tmp_path, env, secret=lambda name: tmp_path) == "storage"


def test_nothing_configured_stops_build(tmp_path):
    with pytest.raises(SystemExit):
        fetch_data.fetch(tmp_path, {}, secret=lambda name: None)


def test_mac_nfd_names_become_nfc(tmp_path):
    import unicodedata
    name = unicodedata.normalize("NFD", "SolarTech-data/kwater/월간보고서_202304.xls")
    assert fetch_data.from_bucket([Blob(name)], "SolarTech-data", tmp_path) == 1
    assert list(tmp_path.rglob("*.xls"))[0].name == "월간보고서_202304.xls"


def test_shared_weather_cache_needs_firestore_and_key(tmp_path, monkeypatch):
    import sys
    sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
    from shared_cache import use_shared_weather_cache
    monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    assert use_shared_weather_cache(tmp_path / "missing.json") is False
    monkeypatch.setenv("STORAGE_BACKEND", "firestore")
    monkeypatch.setenv("FIREBASE_PROJECT_ID", "demo")
    assert use_shared_weather_cache(tmp_path / "missing.json") is False


def test_cloud_build_token_is_used_without_key(tmp_path, monkeypatch):
    token = tmp_path / "gcs_token"
    token.write_text("ya29.test")
    seen = {}
    monkeypatch.setattr(fetch_data, "download_bucket",
                        lambda bucket, prefix, key, dest, token_file=None: seen.update(key=key, token=token_file) or 4)
    env = {"DATA_BUCKET": "b", "DATA_PREFIX": "p"}
    assert fetch_data.fetch(tmp_path / "raw", env, secret=lambda name: token if name == "gcs_token" else None) == "storage"
    assert seen == {"key": None, "token": token}
