"""VWorld 연속지적도·토지이용계획 → 매칭표 판정 → 입지 1차 판정 항목, 그리고 법령 별표 링크."""
import httpx
import pytest
from shapely.geometry import box, mapping

from app import landuse, lawapi, regulations, roofprints, siting_review, vworld
from tests.test_siting_review import ASAN, by_id, offline  # noqa: F401  (fixture)


def row(name, contact="1", pnu="4420010100100010000"):
    return {"pnu": pnu, "prposAreaDstrcCodeNm": name, "cnflcAt": contact, "lastUpdtDt": "2026-11-01"}


# ---------------------------------------------------------------- 매칭표 (혜민 25판)

@pytest.mark.parametrize("name, code, result", [
    ("습지주변관리지역", "K24", "INFO"),        # K60 관리지역이 아니라 더 긴 K24
    ("도시자연공원구역", "K03", "BLOCK"),        # K33 공원구역이 아니라 K03
    ("공원자연보존지구", "K28", "BLOCK"),        # K54 보존지구가 아니라 K28
    ("생태경관보전지역", "K21", "BLOCK"),        # 가운뎃점 없는 표기
    ("상수원보호구역", "K06", "BLOCK"),
    ("연안침식관리구역(핵심관리구역)", "K43", "BLOCK"),  # 핵심이면 BLOCK
    ("연안침식관리구역(완충관리구역)", "K43", "CHECK"),
    ("대로3류(폭 25m~30m)", "K104", "BLOCK"),    # 도시·군계획시설 도로 (35판 K103~K106, K50 규칙)
    ("비행안전제6구역(전술)", "K113", "CONSULT"),  # 35판: 실제 응답에서 매칭 안 되던 이름
    ("비행안전제1구역", "K113", "BLOCK"),
    ("소하천예정지", "K112", "CONSULT"),          # 하천예정지(K10)로 잘못 붙던 것
    ("보전산지", "K90", "BLOCK"),
    ("제한보호구역(군용통신)", "K93", "BLOCK"),
    ("도시개발구역", "K47", "CONSULT"),          # 데이터셋 목록 'K47과 같게 CONSULT'
    ("계획관리지역", "K60", "PASS"),             # 계산용
])
def test_matching_table(name, code, result):
    zone = landuse.judge_row(row(name))
    assert (zone["code"], zone["result"]) == (code, result)


def test_contact_unknown_and_hidden_rows():
    touching = landuse.judge_row(row("상수원보호구역", contact="3"))
    assert touching["result"] == "INFO" and "경계에 접함" in touching["note"] and touching["grade"] == "BLOCK"
    unknown = landuse.judge_row(row("처음 보는 구역"))
    assert unknown["result"] == "CHECK" and unknown["code"] is None
    assert landuse.judge_row(row("가축사육제한구역")) is None  # '무관' 데이터셋
    assert landuse.judge_row(row("과밀억제권역")) is None
    judged = landuse.judge([row("계획관리지역"), row("농업진흥구역"), row("자연취락지구", contact="2")])
    assert judged["overall"] == "BLOCK" and judged["zones"][0]["name"] == "농업진흥구역"
    assert [zone["item"] for zone in judged["zones"]] == [10, 2, 10]


# ---------------------------------------------------------------- VWorld 응답 읽기

def test_vworld_parcel_and_land_use_parsing(monkeypatch):
    monkeypatch.setenv("VWORLD_API_KEY", "test")
    vworld._cache.clear()
    cell = box(126.99, 36.78, 127.01, 36.80)
    calls = []

    def fake_get(url, params, timeout, headers):
        calls.append((url, params))
        if "getCtnlgsSpceWFS" in url:
            assert params["output"] == "application/json" and params["bbox"].endswith("EPSG:4326")
            south, west = map(float, params["bbox"].split(",")[:2])
            assert 36 < south < 37 and 126 < west < 128  # 위도,경도 순서
            body = {"type": "FeatureCollection", "features": [
                {"type": "Feature", "geometry": mapping(cell), "properties": {"pnu": "4420010100100010000", "lnm_lndcgr_smbol": "1임"}}]}
        else:
            assert params["pnu"] == "4420010100100010000" and params["format"] == "json"
            body = {"landUses": {"field": [row("보전관리지역"), row("준보전산지")], "totalCount": "2"}}
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(vworld.httpx, "get", fake_get)
    parcel = vworld.parcel_at(36.79, 127.0)
    assert parcel["pnu"] == "4420010100100010000" and parcel["category"] == "임"
    assert [r["prposAreaDstrcCodeNm"] for r in vworld.land_use(parcel["pnu"])] == ["보전관리지역", "준보전산지"]
    assert all(params["key"] == "test" and params["domain"] for _, params in calls)


def test_vworld_error_message(monkeypatch):
    monkeypatch.setenv("VWORLD_API_KEY", "bad")
    vworld._cache.clear()
    monkeypatch.setattr(vworld.httpx, "get", lambda url, params, timeout, headers: httpx.Response(
        200, json={"response": {"status": "ERROR", "error": {"code": "INCORRECT_KEY", "text": "인증키 정보가 올바르지 않습니다."}}},
        request=httpx.Request("GET", url)))
    with pytest.raises(vworld.VWorldError, match="인증키"):
        vworld.land_use("4420010100100010000")


# ---------------------------------------------------------------- 입지 판정 연결

def review_with(monkeypatch, zones_rows, site_type="land", with_boundary=True):
    monkeypatch.setenv("VWORLD_API_KEY", "test")
    cell = box(126.999, 36.789, 127.001, 36.791)
    parcel = {"pnu": "4420010100100010000", "jibun": "1 전", "category": "전", "address": None, "geometry": cell}
    monkeypatch.setattr(vworld, "parcels_for", lambda site: ([parcel], 1))
    monkeypatch.setattr(vworld, "parcel_at", lambda lat, lon: parcel)
    monkeypatch.setattr(vworld, "land_use_many", lambda pnus: zones_rows)
    monkeypatch.setattr(roofprints, "viewport", lambda *bounds: [])
    target = {"latitude": ASAN[0], "longitude": ASAN[1], "geometry": mapping(cell.buffer(-.0002)) if with_boundary else None}
    return siting_review.review(target, site_type)


def test_land_use_decides_protection_and_farmland(offline, monkeypatch):  # noqa: F811
    result = review_with(monkeypatch, [row("농림지역"), row("농업진흥구역"), row("개발제한구역", contact="2")])
    assert result["connections"]["vworld"] == "ok"
    assert by_id(result, 10)["result"] == "BLOCK" and "농업진흥구역" in by_id(result, 10)["reason"]
    assert "농림지역" in by_id(result, 10)["reason"] and "연결 전" not in by_id(result, 10)["reason"]
    assert by_id(result, 2)["result"] == "CONSULT" and "개발제한구역입니다" in by_id(result, 2)["reason"]
    assert by_id(result, 4)["result"] == "PASS" and by_id(result, 5)["result"] == "PASS"
    assert "지목 전" in by_id(result, 1)["reason"]
    assert result["overall"] == "BLOCK"
    assert [zone["name"] for zone in result["land_use"]["zones"]][0] == "농업진흥구역"


def test_water_source_protection_from_land_use(offline, monkeypatch):  # noqa: F811
    land = review_with(monkeypatch, [row("상수원보호구역")])
    assert by_id(land, 5)["result"] == "BLOCK"
    water = review_with(monkeypatch, [row("상수원보호구역")], site_type="floating")
    assert by_id(water, 5)["result"] == "COND"


def test_point_uses_parcel_boundary(offline, monkeypatch):  # noqa: F811
    result = review_with(monkeypatch, [], with_boundary=False)
    assert result["area_m2"] > 30000  # 0.002° × 0.002° 필지, 점 주변 30m 원이 아니라
    assert by_id(result, 2)["result"] == "PASS"


def test_without_key_items_are_unjudged_not_check(offline, monkeypatch):  # noqa: F811
    monkeypatch.delenv("VWORLD_API_KEY", raising=False)
    monkeypatch.setattr(roofprints, "viewport", lambda *bounds: [])
    cell = box(126.999, 36.789, 127.001, 36.791)
    result = siting_review.review({"latitude": ASAN[0], "longitude": ASAN[1], "geometry": mapping(cell)}, "land")
    assert result["connections"]["vworld"] == "unconfigured"
    # 26판: 데이터 미연결은 PASS·CHECK가 아니라 미판정(회색), 종합에서 빼고 따로 센다
    assert by_id(result, 4)["result"] == "UNJUDGED" and by_id(result, 2)["result"] == "UNJUDGED"
    assert 4 in result["unjudged"] and "미판정" in result["overall_label"]
    assert result["overall"] != "UNJUDGED"


# ---------------------------------------------------------------- 법령 별표 링크

def test_appendix_links_open_the_law_page():
    assert lawapi.public_url("국토의계획및이용에관한법률시행령", "별표1의2") == \
        "https://www.law.go.kr/법령/국토의계획및이용에관한법률시행령"
    assert lawapi.public_url("전기사업법", "제7조") == "https://www.law.go.kr/법령/전기사업법/제7조"
    assert siting_review.law("환경영향평가법시행령", "별표3")["url"].endswith("/환경영향평가법시행령")
    payload = {"법령": {"별표": {"별표단위": [
        {"별표구분": "별표", "별표번호": "0001", "별표가지번호": "02", "별표제목": "[별표 1의2] 개발행위허가기준",
         "별표내용": [["1. 분야별 검토사항"]], "별표서식PDF파일링크": "/LSW/flDownload.do?flSeq=1"}]}}}
    assert lawapi._table(payload, "0001", "02") == ("[별표 1의2] 개발행위허가기준", "1. 분야별 검토사항",
                                                    "https://www.law.go.kr/LSW/flDownload.do?flSeq=1")
    assert lawapi._table(payload, "0003", "00") is None


def test_requests_go_through_the_seoul_relay_when_configured(monkeypatch):
    monkeypatch.setenv("VWORLD_API_KEY", "k")
    monkeypatch.setenv("VWORLD_RELAY_URL", "https://solartech-gold.vercel.app/api/vworld-relay")
    monkeypatch.setenv("VWORLD_RELAY_SECRET", "s")
    vworld._cache.clear()
    seen = {}

    def fake_get(url, params, timeout, headers):
        seen.update(url=url, params=params, headers=headers)
        return httpx.Response(403, text="forbidden", request=httpx.Request("GET", url))

    monkeypatch.setattr(vworld.httpx, "get", fake_get)
    with pytest.raises(vworld.VWorldError, match="중계\\(Vercel\\) 응답 403"):
        vworld.land_use("1114010300100310000")
    assert seen["url"].endswith("/api/vworld-relay") and seen["headers"] == {"x-relay-secret": "s"}
    assert seen["params"]["path"] == "/ned/data/getLandUseAttr" and seen["params"]["key"] == "k"


def test_category_from_jibun_without_space():
    parcel = vworld._parcel({"type": "Feature", "geometry": None,
                             "properties": {"pnu": "1114010300100310000", "jibun": "31대", "addr": "서울특별시 중구 태평로1가 31"}})
    assert parcel["category"] == "대" and parcel["address"].endswith("31") and parcel["is_mountain"] is False


def test_hidden_unrelated_zones_and_farmland_contact():
    assert landuse.judge_row(row("폐기물매립시설설치제한지역")) is None      # K63 태양광 무관
    assert landuse.judge_row(row("영농여건불리농지", contact="3")) is None    # K109 접함은 숨김
    assert landuse.judge_row(row("영농여건불리농지"))["code"] == "K109"


def test_permit_authority_uses_real_names():
    assert siting_review.governor(pnu="4311110100") == "충청북도지사"
    assert siting_review.governor(pnu="2611010100") == "부산광역시장"
    assert siting_review.governor(province="경기도") == "경기도지사"
    assert siting_review.governor(province="광주광역시") == "전남광주통합특별시장"
    assert siting_review.governor(pnu="5113010100") == "강원특별자치도지사"
    small = siting_review.permit_item(1000, pnu="4311110100")
    assert "충청북도지사" in small["reason"] and small["submit_to"] == "충청북도지사"
    assert any(b["article"] == "제98조" for b in small["legal_basis"])
    big = siting_review.permit_item(4000, pnu="4311110100")
    assert "기후에너지환경부장관" in big["reason"]
    jeonnam = siting_review.permit_item(15000, province="전라남도")
    assert jeonnam["submit_to"].startswith("전남광주통합특별시장")
    blank = siting_review.permit_item(None, pnu="4311110100")
    assert "3,000 kW 이하는 충청북도지사" in blank["reason"]


def test_ecology_grades_parse_gml(monkeypatch):
    from shapely.geometry import box as _box
    from app import ecology
    gml = ("<wfs:FeatureCollection><gml:featureMember><eco:tbl_opn_eczm><eco:eczm_grad>2</eco:eczm_grad>"
           "<eco:vtn_evl_grad>II</eco:vtn_evl_grad></eco:tbl_opn_eczm></gml:featureMember><gml:featureMember>"
           "<eco:tbl_opn_eczm><eco:eczm_grad>1</eco:eczm_grad></eco:tbl_opn_eczm></gml:featureMember></wfs:FeatureCollection>")

    class Response:
        text = gml
        status_code = 200

        def raise_for_status(self):
            pass

    monkeypatch.setenv("ECOLOGY_API_KEY", "test")
    monkeypatch.setattr(ecology.httpx, "get", lambda *a, **k: Response())
    result = ecology.grades(_box(127.0, 36.7, 127.001, 36.701))
    assert result["grade"] == 1 and result["vegetation"] == ["II"] and result["features"] == 2
    monkeypatch.delenv("ECOLOGY_API_KEY")
    assert ecology.grades(_box(127.0, 36.7, 127.001, 36.701)) is None


def test_rooftop_softens_land_restrictions():
    from app import siting_review as sr

    items = [{"id": n, "result": r, "label": "", "reason": t} for n, r, t in [
        (1, "CHECK", "필지 31대 · 지목 대. 지목에 따라 농지전용·산지일시사용 등 허가 경로가 갈립니다."),
        (2, "BLOCK", "토지이용계획: 도로(저촉·BLOCK)."), (4, "CHECK", ""), (10, "CHECK", "개발행위허가"),
        (11, "CHECK", "사업면적 12,739 m² — 용도지역에 따라")]]
    sr._soften_for_rooftop(items, 12739)
    by_id = {row["id"]: row for row in items}
    assert by_id[2]["result"] == "CHECK" and "지붕" in by_id[2]["reason"]
    assert "지목 변경" in by_id[1]["reason"] and by_id[11]["result"] == "PASS"


def test_ordinance_tier_adjustments():
    from datetime import date
    from app import siting_review as sr

    chungju = {"name": "충주시", "tiers": [(200, 5)]}
    assert sr._adjust_tiers(chungju, "4313025021100010000", 5000)[0] == [(100, 5)]  # 읍·면(리 코드 있음)
    assert sr._adjust_tiers(chungju, "4313010100100010000", 5000)[0] == [(200, 5)]  # 동 지역
    yesan = {"name": "예산군", "tiers": [(200, 10)]}
    assert sr._adjust_tiers(yesan, None, 1500, date(2026, 12, 30))[0] == [(200, 10)]  # 시행 전
    assert sr._adjust_tiers(yesan, None, 1500, date(2027, 1, 2))[0] == [(100, 5)]
    assert sr._adjust_tiers(yesan, None, 5000, date(2027, 1, 2))[0] == [(200, 10)]


def test_ecology_grade1_block_by_ordinance(monkeypatch):
    from app import ecology, siting_review as sr

    monkeypatch.setattr(ecology, "grades", lambda site: {"grade": 1, "vegetation": [], "stand_age": [], "features": 1})
    def rows():
        return [{"id": n, "result": "PASS", "label": "", "reason": "", "needs_manual_check": [], "data_sources": []}
                for n in (8, 11)]
    items = rows()
    sr._apply_ecology_and_landslide(items, None, {"parcels": []}, {"name": "하남시"})
    assert items[1]["result"] == "BLOCK"
    items = rows()
    sr._apply_ecology_and_landslide(items, None, {"parcels": []}, {"name": "청주시"})
    assert items[1]["result"] == "CHECK"


def test_ecology_falls_back_to_relay(monkeypatch):
    import httpx
    from shapely.geometry import box
    from app import ecology

    monkeypatch.setenv("ECOLOGY_API_KEY", "k")
    monkeypatch.setenv("VWORLD_RELAY_URL", "https://relay.example/api/vworld-relay")
    monkeypatch.setenv("VWORLD_RELAY_SECRET", "s")
    ecology._cache.clear()
    calls = []

    class Response:
        status_code = 200
        text = "<x:eczm_grad>2</x:eczm_grad>"

    def fake_get(url, **kwargs):
        calls.append(url)
        if "relay" not in url:
            raise httpx.ConnectTimeout("blocked")
        assert kwargs["params"]["path"].startswith("/B553084/")
        return Response()

    monkeypatch.setattr(ecology.httpx, "get", fake_get)
    assert ecology.grades(box(127.6, 36.62, 127.601, 36.621))["grade"] == 2
    assert len(calls) == 2 and ecology.status()["detail"] == "정상(중계)"


def test_floating_shore_zones_become_check():
    from app import siting_review as sr

    items = [{"id": 10, "result": "BLOCK", "label": "", "reason": "토지이용계획: 보전산지(저촉·BLOCK).", "needs_manual_check": []}]
    sr._soften_shore_for_floating(items)
    assert items[0]["result"] == "CHECK" and "육상 시설" in items[0]["reason"]


def test_display_note_hides_developer_memo():
    from app import landuse

    assert landuse.display_note('보전산지. 사용자 화면에는 "가능해지는 조건 없음"') == "가능해지는 조건 없음"
    assert landuse.display_note("K11과 같음(소하천 점용허가). 이 키워드가 K10보다 길어서 우선 매칭됨") == ""
    assert landuse.display_note("소하천 점용허가") == "소하천 점용허가"


def test_display_note_hides_calculation_memo():
    from app import landuse

    assert landuse.display_note("계획관리지역 나지·3만㎡ 미만은 소규모 환경영향평가 면제 판정에 사용") == ""
    assert landuse.display_note("판정 없음(PASS). 개발행위 규모 한도·환경영향평가 면적 계산에 사용") == ""


def test_v36_place_from_pnu_and_screen_text():
    from app import landuse, siting_review as sr

    assert sr.place_from_pnu("4313025021100010000")[:2] == ("충청북도", "충주시")
    assert sr.place_from_pnu("2635010100100010000")[0] == "부산광역시"
    assert sr.place_from_pnu("5115010100100010000")[:2] == ("강원특별자치도", "강릉시")
    zone = landuse.judge_row({"prposAreaDstrcCodeNm": "보전산지", "cnflcAt": "2"})
    assert zone["display_note"].startswith("보전산지입니다") and "K" not in zone["display_note"]
    assert landuse.judge_row({"prposAreaDstrcCodeNm": "준보전산지", "cnflcAt": "3"})["display_note"] == "준보전산지 경계에 접해 있습니다(참고)."
    assert landuse.judge_row({"prposAreaDstrcCodeNm": "폐기물매립시설설치제한지역", "cnflcAt": "1"}) is None
    assert landuse.judge_row({"prposAreaDstrcCodeNm": "전통사찰보존구역", "cnflcAt": "1"})["item"] == 2
