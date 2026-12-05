import io
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.main import create_app
from app.store import LocalRepository


@pytest.fixture
def service(tmp_path):
    repo = LocalRepository(tmp_path / "chat.sqlite3")
    with TestClient(create_app(repo, seed=False)) as client:
        project = client.post("/api/projects", json={"name": "검토"}).json()["id"]
        yield client, f"/api/projects/{project}"
    repo.close()


def test_file_to_persisted_selection_and_design(service):
    client, project = service
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["후보지명", "위도", "경도", "설치장소 유형", "설치 유형", "설비용량(kW)", "모듈출력(W)", "경사각", "방위각"])
    sheet.append(["동부", 36.5, 127.6, "건축물", "고정식", 120, 550, 12, "남동향"])
    sheet.append(["서부", 36.4, 127.5, "지상", "고정식", 90, 450, 30, 180])
    buffer = io.BytesIO()
    workbook.save(buffer)
    rows = client.post("/api/support/file-preview", files={"file": ("설비.xlsx", buffer.getvalue())}).json()["rows"]
    assert len(rows) == 2
    assert client.get(project + "/workspace").json()["candidates"] == []
    body = {"filename": "설비.xlsx", "values": rows[0]["values"]}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: client.post(project + "/support/apply", json=body).json(), range(2)))
    assert sorted(r["kind"] for r in results) == ["applied", "selected"]
    workspace = client.get(project + "/workspace").json()
    candidate, = workspace["candidates"]
    design, = workspace["designs"]
    assert (candidate["name"], candidate["latitude"], candidate["site_type"]) == ("동부", 36.5, "building")
    assert design["candidate_id"] == candidate["id"]
    equipment = design["equipment"]
    assert [equipment[k] for k in ("target_capacity_kw", "module_power_w", "module_preset", "tilt_mode", "tilt", "azimuth")] == [
        120, 550, "custom", "manual", 12, 135]
    alternate = client.post(project + "/support/apply", json={"filename": "조건.csv", "values": {"tilt": "18"},
        "candidate_id": candidate["id"], "design_id": design["id"]}).json()
    assert alternate["candidate"]["id"] == candidate["id"] and alternate["design"]["id"] != design["id"]
    assert alternate["design"]["equipment"]["target_capacity_kw"] == 120
    assert alternate["design"]["equipment"]["tilt"] == 18
    selected = client.post(project + "/support/apply", json={"filename": "선택.csv", "values": {"name": "동부"}}).json()
    assert selected["kind"] == "selected"
    assert len(client.get(project + "/workspace").json()["designs"]) == 2


def test_missing_or_invalid_inputs_do_not_write(service):
    client, project = service
    raw = "후보지명,위도,경도,경사각\n대상,36.4,127.2,0".encode("cp949")
    values = client.post("/api/support/file-preview", files={"file": ("조건.csv", raw)}).json()["rows"][0]["values"]
    def apply(**corrections):
        return client.post(project + "/support/apply", json={"filename": "조건.csv", "values": {**values, **corrections}}).json()
    assert [f["key"] for f in apply()["fields"]] == ["site_type"]
    assert [f["key"] for f in apply(latitude="120", site_type="land")["fields"]] == ["latitude"]
    assert client.get(project + "/workspace").json()["candidates"] == []
    assert apply(site_type="land")["design"]["equipment"]["tilt"] == 0
    assert client.post("/api/support/file-preview", files={"file": ("bad.xlsx", b"bad")}).status_code == 422
    summary = client.post("/api/support/file-preview", files={"file": ("meter.csv", b"timestamp,value,plant_id\nt,1,p")}).json()
    assert summary == {"kind": "measurement", "headers": ["timestamp", "value", "plant_id"], "row_count": 1}


def test_vertical_design_sheet_and_meter_with_equipment(service):
    client, _ = service
    def preview(text):
        return client.post("/api/support/file-preview", files={"file": ("조건.csv", text.encode())}).json()
    for header in ("", "항목,값\n"):
        row, = preview(header + "후보지명,남부\n설비용량(kW),80\n경사각,0")["rows"]
        assert row["values"] == {"name": "남부", "target_capacity_kw": "80", "tilt": "0"}
    mixed = preview("timestamp,value,plant_id,capacity_kw\n2025-01-01,2,A,40\n2025-01-02,3,A,40")
    assert mixed["kind"] == "measurement" and mixed["row_count"] == 2
    assert mixed["rows"][0]["values"] == {"name": "A", "target_capacity_kw": "40"}
