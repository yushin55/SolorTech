"""입지 1차 판정: 조례 이격 단계, 용도 미상 건물, 경사도, 수상 조례, 종합 등급."""
import pytest
from pyproj import Transformer
from shapely.geometry import box, mapping
from shapely.ops import transform

from app import lawapi, regulations, roofprints, siting_ordinances, siting_review

ASAN = (36.79, 127.0)
_to = Transformer.from_crs("EPSG:4326", "EPSG:5186", always_xy=True)
_back = Transformer.from_crs("EPSG:5186", "EPSG:4326", always_xy=True)


def square(cx, cy, half):
    return transform(_back.transform, box(cx - half, cy - half, cx + half, cy + half))


def site_and_buildings(uses_and_distances):
    cx, cy = _to.transform(ASAN[1], ASAN[0])
    site = square(cx, cy, 50)
    rows = []
    for index, (use, distance) in enumerate(uses_and_distances):
        rows.append({"id": f"b{index}", "use": use, "kind": "건축물",
                     "geometry": mapping(square(cx + 50 + distance + 5, cy + index * 3, 5))})
    return site, rows


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setattr(regulations, "check", lambda target: {"configured": False, "status": "outside", "items": []})
    monkeypatch.setattr(siting_review, "site_slope", lambda site: (4.0, 6.0, 9))
    monkeypatch.setattr(siting_review, "locate", lambda lat, lon: ("충청남도", "아산시", "test"))


def run(site, rows, monkeypatch, site_type="land", **extra):
    monkeypatch.setattr(roofprints, "viewport", lambda *bounds: rows)
    target = {"latitude": ASAN[0], "longitude": ASAN[1], "geometry": mapping(site), **extra}
    return siting_review.review(target, site_type, extra.get("capacity_kw"))


def by_id(result, number):
    return next(row for row in result["items"] if row["id"] == number)


def test_five_houses_within_200m_block(offline, monkeypatch):
    site, rows = site_and_buildings([("residential", 20 * i + 10) for i in range(5)])
    result = run(site, rows, monkeypatch)
    setback = by_id(result, 7)
    assert setback["result"] == "BLOCK" and "5동" in setback["reason"]
    assert result["overall"] == "BLOCK"
    assert result["disclaimer"].startswith("1차 검토 결과")


def test_unknown_use_buildings_are_check_not_pass(offline, monkeypatch):
    site, rows = site_and_buildings([("residential", 30), ("unknown", 40), ("unknown", 50), ("unknown", 60), ("unknown", 70)])
    assert by_id(run(site, rows, monkeypatch), 7)["result"] == "CHECK"


def test_far_or_few_houses_pass_and_slope_pass(offline, monkeypatch):
    site, rows = site_and_buildings([("residential", 250)] * 6 + [("other", 20)])
    result = run(site, rows, monkeypatch)
    assert by_id(result, 7)["result"] == "PASS"
    assert by_id(result, 8)["result"] == "PASS"


def test_multi_tier_ordinance(offline, monkeypatch):
    # 계룡: 200m/10호 + 5~9호 단계(5호 100m … 9호 180m) → 120m 안 6호면 불가
    monkeypatch.setattr(siting_review, "locate", lambda lat, lon: ("충청남도", "계룡시", "test"))
    site, rows = site_and_buildings([("residential", 100 + i * 3) for i in range(6)])
    assert by_id(run(site, rows, monkeypatch), 7)["result"] == "BLOCK"


def test_no_ordinance_rule_and_steep_slope(offline, monkeypatch):
    monkeypatch.setattr(siting_review, "locate", lambda lat, lon: ("경기도", "고양시", "test"))
    monkeypatch.setattr(siting_review, "site_slope", lambda site: (16.0, 22.0, 9))
    site, rows = site_and_buildings([("residential", 10)] * 8)
    result = run(site, rows, monkeypatch)
    assert by_id(result, 7)["result"] == "PASS"  # 고양시 조례에 이격 조항 없음
    assert by_id(result, 8)["result"] == "CHECK"  # 고양 15도 기준 초과지만 90m DEM이라 CHECK(36판)
    assert "확인되면 설치할 수 없습니다" in by_id(result, 8)["reason"]


def test_floating_ordinance_block_and_rooftop_exemption(offline, monkeypatch):
    monkeypatch.setattr(siting_review, "locate", lambda lat, lon: ("전북특별자치도", "완주군", "test"))
    site, rows = site_and_buildings([])
    floating = run(site, rows, monkeypatch, site_type="floating")
    assert by_id(floating, 6)["result"] == "BLOCK"
    assert by_id(floating, 8)["result"] == "PASS"
    site, rows = site_and_buildings([("residential", 10)] * 9)
    assert by_id(run(site, rows, monkeypatch, site_type="building"), 7)["result"] == "PASS"


def test_capacity_permit_and_info_never_decides(offline, monkeypatch):
    site, rows = site_and_buildings([])
    result = run(site, rows, monkeypatch, capacity_kw=5000)
    assert "기후에너지환경부장관" in by_id(result, 9)["reason"]
    assert result["overall"] != "INFO"


def test_ordinance_lookup_and_article_codes():
    assert siting_ordinances.lookup("충남", "아산시")["tiers"] == [(200, 5)]
    assert siting_ordinances.lookup("서울특별시", "강남구")["tiers"] is None
    assert siting_ordinances.lookup("경기도", "없는시") is None
    assert lawapi.jo_code("제27조의3") == "002703"
    assert lawapi.jo_code("제7조") == "000700"
    assert lawapi.jo_code("별표3의2") is None


def test_law_article_without_key_returns_link(monkeypatch):
    monkeypatch.delenv("LAW_API_OC", raising=False)
    result = lawapi.article("전기사업법", "제7조")
    assert result["url"].endswith("/전기사업법/제7조") and "error" in result


def test_elevation_falls_back_to_second_provider(monkeypatch):
    import httpx

    calls = []

    def fake_get(url, params=None, timeout=None):
        calls.append(url)
        request = httpx.Request("GET", url)
        if "open-meteo" in url:
            return httpx.Response(429, request=request)
        count = len(params["locations"].split("|"))
        return httpx.Response(200, request=request, json={"results": [{"elevation": 10.0 + i} for i in range(count)]})

    monkeypatch.setattr(siting_review.httpx, "get", fake_get)
    siting_review._heights.clear()
    assert siting_review.elevations([36.1, 36.2], [127.1, 127.2]) == [10.0, 11.0]
    assert any("opentopodata" in url for url in calls)


def test_v36_no_parcel_is_out_of_range_and_floating_needs_water(offline, monkeypatch):
    site, rows = site_and_buildings([])
    monkeypatch.setattr(siting_review, "_land_use", lambda *a: {"status": "ok", "zones": [], "parcels": [], "parcel_count": 0})
    result = run(site, rows, monkeypatch)
    assert result["overall_label"].startswith("판정 범위 밖") and len(result["unjudged"]) == 12
    monkeypatch.setattr(siting_review, "_land_use", lambda *a: {
        "status": "ok", "zones": [], "overall": "PASS", "parcel_count": 1,
        "parcels": [{"pnu": "4313025021100010000", "jibun": "산1임", "category": "임"}]})
    floating = run(site, rows, monkeypatch, site_type="floating")
    assert by_id(floating, 6)["result"] == "CHECK" and "수면이 아닙니다" in by_id(floating, 6)["reason"]
    assert floating["overall"] == "CHECK" and "수면이 아님" in floating["overall_label"]
    assert floating["place"]["basis"].startswith("필지 PNU") and floating["place"]["city"] == "충주시"
