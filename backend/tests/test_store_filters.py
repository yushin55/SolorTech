"""목록 조회가 필요한 기록만 읽는지 (Firestore 읽기 수·서버 메모리 절약)."""
import time

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.store import FirestoreRepository, LocalRepository


class _Snapshot:
    def __init__(self, reference, data):
        self.reference, self.id, self._data = reference, reference.id, data

    def to_dict(self):
        return None if self._data is None else dict(self._data)


class _Document:
    def __init__(self, store, path):
        self.store, self.path, self.id = store, path, path[-1]

    def collection(self, name):
        return _Collection(self.store, self.path + (name,))

    def get(self):
        self.store.reads += 1
        return _Snapshot(self, self.store.docs.get(self.path))

    def set(self, data):
        self.store.docs[self.path] = dict(data)

    def update(self, data):
        self.store.docs[self.path].update(data)

    def delete(self):
        self.store.docs.pop(self.path, None)


class _Collection:
    def __init__(self, store, path):
        self.store, self.path = store, path

    def document(self, identifier):
        return _Document(self.store, self.path + (identifier,))

    def stream(self):
        for path, data in list(self.store.docs.items()):
            if len(path) == len(self.path) + 1 and path[:-1] == self.path:
                self.store.reads += 1
                yield _Snapshot(_Document(self.store, path), data)


class FakeFirestore:
    """firestore.Client 중 저장소가 쓰는 부분만 흉내 낸다 (읽은 문서 수를 센다)."""

    def __init__(self):
        self.docs, self.reads = {}, 0

    def collection(self, name):
        return _Collection(self, (name,))


@pytest.fixture
def firestore_repo():
    import threading

    repo = FirestoreRepository.__new__(FirestoreRepository)
    repo.client, repo.prefix, repo.lock, repo.deleted = FakeFirestore(), "t_", threading.RLock(), set()
    return repo


def test_firestore_list_reads_only_matching_bodies(firestore_repo):
    big = "x" * 900000  # 3 chunks
    for index in range(6):
        firestore_repo.put("runs", {"id": f"r{index}", "project_id": "a" if index < 2 else "b",
                                    "status": "completed", "result": big})
    firestore_repo.client.reads = 0
    found = firestore_repo.list("runs", project_id="a")
    assert sorted(item["id"] for item in found) == ["r0", "r1"]
    # 뿌리 6개 + 맞는 2개의 조각 3개씩. 전부 읽으면 6 + 18.
    assert firestore_repo.client.reads == 6 + 2 * 3
    firestore_repo.client.reads = 0
    meta = firestore_repo.list_meta("runs", project_id="b")
    assert len(meta) == 4 and "result" not in meta[0] and meta[0]["status"] == "completed"
    assert firestore_repo.client.reads == 6


def test_firestore_old_records_get_summary_once(firestore_repo):
    firestore_repo.put("runs", {"id": "old", "project_id": "a", "status": "running"})
    root = firestore_repo.client.docs[("t_runs", "old")]
    root.pop("meta")  # 요약이 없던 예전 기록
    assert firestore_repo.list_meta("runs", status="running")[0]["id"] == "old"
    assert root["meta"]["project_id"] == "a"
    firestore_repo.client.reads = 0
    assert firestore_repo.list_meta("runs", project_id="a")[0]["id"] == "old"
    assert firestore_repo.client.reads == 1


def test_local_list_filters(tmp_path):
    repo = LocalRepository(tmp_path / "t.sqlite3")
    repo.put("designs", {"id": "d1", "project_id": "a", "candidate_id": "c1", "equipment": {}})
    repo.put("designs", {"id": "d2", "project_id": "b", "candidate_id": "c2"})
    assert [item["id"] for item in repo.list("designs", project_id="a")] == ["d1"]
    assert repo.list_meta("designs", candidate_id="c2") == [{"id": "d2", "project_id": "b", "candidate_id": "c2"}]
    assert len(repo.list("designs")) == 2
    repo.close()


def _square(lat, lon, size=.0005):
    ring = [[lon, lat], [lon + size, lat], [lon + size, lat + size], [lon, lat + size], [lon, lat]]
    return {"type": "Polygon", "coordinates": [ring]}


@pytest.mark.parametrize("storage", ["local", "firestore"])
def test_project_workspace_duplicate_and_delete_without_seed(tmp_path, monkeypatch, storage, firestore_repo):
    import app.engine

    repo = LocalRepository(tmp_path / "t.sqlite3") if storage == "local" else firestore_repo
    monkeypatch.setattr(app.engine, "run_analysis", lambda snapshot: {
        "annual_kwh": 1, "monthly": [], "hourly": [{"energy_kwh": 1}], "layout": {"modules": [1], "module_count": 1}})
    with TestClient(create_app(repo, seed=False)) as client:
        projects = []
        for name in ("가", "나"):
            project = client.post("/api/projects", json={"name": name}).json()
            candidate = client.post(f"/api/projects/{project['id']}/candidates", json={
                "name": "후보", "latitude": 36.79, "longitude": 127.0, "geometry": _square(36.79, 127.0)}).json()
            design = client.post(f"/api/projects/{project['id']}/designs",
                                 json={"name": "기본안", "candidate_id": candidate["id"]}).json()
            run = client.post(f"/api/designs/{design['id']}/runs").json()
            for _ in range(200):
                if client.get(f"/api/runs/{run['id']}").json()["status"] != "running":
                    break
                time.sleep(.01)
            projects.append(project)
        listed = {item["name"]: item for item in client.get("/api/projects").json()}
        assert listed["가"]["run_count"] == 1 and listed["가"]["candidate_count"] == 1
        assert listed["가"]["last_run_status"] == "completed"
        first = client.get(f"/api/projects/{projects[0]['id']}/workspace").json()
        assert len(first["candidates"]) == len(first["designs"]) == len(first["runs"]) == 1
        assert "hourly" not in first["runs"][0]["result"] and "modules" not in first["runs"][0]["result"]["layout"]
        clone = client.post(f"/api/projects/{projects[0]['id']}/duplicate").json()
        assert clone["run_count"] == 1 and clone["design_count"] == 1
        assert client.delete(f"/api/projects/{projects[0]['id']}").status_code == 204
        assert repo.list_meta("runs", project_id=projects[0]["id"]) == []
        assert len(repo.list_meta("runs", project_id=projects[1]["id"])) == 1
        assert len(repo.list_meta("runs", project_id=clone["id"])) == 1


def test_old_team_v1_designs_switch_to_v8_once(tmp_path):
    from app.main import migrate_v8_default

    repo = LocalRepository(tmp_path / "t.sqlite3")
    repo.put("designs", {"id": "a", "project_id": "p", "equipment": {"energy_basis": "team", "module_count": 10}})
    repo.put("designs", {"id": "b", "project_id": "p", "equipment": {"energy_basis": "calibrated"}})
    migrate_v8_default(repo)
    assert repo.get("designs", "a")["equipment"] == {"energy_basis": "v8", "module_count": 10}
    assert repo.get("designs", "b")["equipment"]["energy_basis"] == "calibrated"
    # 이후 사용자가 다시 팀 v1을 고르면 그대로 둔다(한 번만 바꾼다).
    repo.put("designs", {"id": "a", "project_id": "p", "equipment": {"energy_basis": "team"}})
    migrate_v8_default(repo)
    assert repo.get("designs", "a")["equipment"]["energy_basis"] == "team"
    repo.close()
