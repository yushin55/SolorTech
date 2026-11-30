"""첫 화면용 빈 프로젝트가 한 번만 만들어진다."""
from fastapi.testclient import TestClient

from app.main import create_app
from app.store import LocalRepository


def test_start_project_seeded_once(tmp_path):
    repo = LocalRepository(tmp_path / "db.sqlite")
    try:
        for _ in range(2):  # restart: no duplicate
            with TestClient(create_app(repo, seed=True)) as client:
                projects = client.get("/api/projects").json()
        start = [p for p in projects if p.get("start")]
        assert len(start) == 1
        assert start[0]["name"] == "새 태양광 검토" and start[0]["candidate_count"] == 0
        assert any(p.get("demo") for p in projects)  # K-water 예시는 목록에 남는다
    finally:
        repo.close()
