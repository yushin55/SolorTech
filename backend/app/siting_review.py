"""태양광 입지 1차 판정 (항목 1~12).

Rules follow the team's 「태양광 입지판정 법령정리 웹개발용」 36판 (2026-12-06; 조례값 부록 A는 25판, 35판 대조). Every
result is a *1차 검토 결과*: data that is missing or not yet connected is reported
as CHECK, never as PASS. Grades: BLOCK > COND > CONSULT > CHECK > PASS (INFO is
shown but never decides the overall result).
"""

import logging
import math
import json
import os
from pathlib import Path
import threading
import time
from collections import OrderedDict
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx
import numpy as np
from pyproj import Transformer
from shapely.geometry import Point, shape
from shapely.ops import transform

from . import ecology, geocoding, landuse, lawapi, regulations, roofprints, siting_ordinances, vworld

logger = logging.getLogger(__name__)
# UNJUDGED(미판정, 26판): 데이터 미연결·호출 실패. 회색으로 따로 세고 종합 판정 순서에서 뺀다.
RANK = {"BLOCK": 5, "COND": 4, "CONSULT": 3, "CHECK": 2, "PASS": 1, "INFO": 0, "UNJUDGED": -1}
LABELS = {"BLOCK": "설치 불가", "COND": "조건부 가능", "CONSULT": "기관 협의·심의 필요",
          "CHECK": "조례·현장 확인 필요", "INFO": "참고", "PASS": "문제 없음", "UNJUDGED": "미판정"}
NO_LAND_USE = "토지이용계획(VWorld)을 받지 못해 판정하지 않았습니다(미판정)."
REGIONAL_PASS = ("경기기후플랫폼 규제 레이어와 겹치지 않습니다.", "경기 상수원보호구역 레이어와 겹치지 않습니다.",
                 "토지이용계획확인서로 보호구역 여부를 확인하세요.")
DISCLAIMER = ("1차 검토 결과입니다. 개발행위허가 등은 허가권자의 재량 판단이 들어가므로 최종 허가 여부는 "
              "해당 시·군 사전협의로 확인해야 합니다. 법률 자문이 아닙니다.")
AS_OF = "2026-12-06"
SOURCE = "태양광 입지판정 법령정리(웹개발용) 36판 · 2026-12-06 · 매칭표 K01~K165 / 조례값: " + siting_ordinances.SOURCE

# 34판: 허가권자를 실제 기관 이름으로. PNU 앞 2자리(시·도 코드) 또는 역지오코딩 시·도 이름으로 정한다.
SIDO_BY_CODE = {"11": "서울특별시", "26": "부산광역시", "27": "대구광역시", "28": "인천광역시", "29": "광주광역시",
                "30": "대전광역시", "31": "울산광역시", "36": "세종특별자치시", "41": "경기도", "42": "강원특별자치도",
                "51": "강원특별자치도", "43": "충청북도", "44": "충청남도", "45": "전북특별자치도", "52": "전북특별자치도",
                "46": "전라남도", "47": "경상북도", "48": "경상남도", "50": "제주특별자치도"}


def governor(province=None, pnu=None):
    """발전사업 허가권자(3,000 kW 이하) 기관 이름: '충청북도지사', '부산광역시장', '전남광주통합특별시장' …"""
    name = SIDO_BY_CODE.get(str(pnu or "")[:2]) or (province or "").strip()
    if not name:
        return None
    if name.startswith(("광주", "전라남", "전남")):
        return "전남광주통합특별시장"
    if name in ("강원도",):
        name = "강원특별자치도"
    if name in ("전라북도",):
        name = "전북특별자치도"
    if name.endswith("시"):
        return name + "장"
    if name.endswith("도"):
        return name + "지사"
    return name


def permit_item(capacity_kw, province=None, pnu=None):
    """항목 9 발전사업허가 (34판): 실제 기관 이름, 3,000 kW 이하 위임 근거, 전남광주 2만 kW 특례."""
    who = governor(province, pnu)
    sido = f"{who}" if who else "시·도지사"
    notice = (" 허가 신청 전 일간신문 또는 시·군·구 홈페이지에 사업 명칭·위치·설비용량 등을 공고해 주민 의견을 받아야 합니다"
              "(환경영향평가 대상은 14일 전, 소규모 환경영향평가 대상 등은 7일 전).")
    basis = [law("전기사업법", "제7조"), law("전기사업법", "제98조"), law("전기사업법시행령", "제62조"),
             law("전기사업법시행령", "제4조의2")]
    special = who == "전남광주통합특별시장"
    if not capacity_kw:
        text = (f"3,000 kW 이하는 {sido}, 3,000 kW 초과는 기후에너지환경부장관(전기위원회)이 허가합니다."
                + (" 전남·광주 지역은 2만 kW 이하 태양광을 전남광주통합특별시장이 허가합니다." if special else "")
                + " 설비용량을 입력하면 해당 허가권자를 표시합니다." + notice)
        return item(9, "발전사업허가·주민 의견수렴", "INFO", text, basis)
    if special and capacity_kw <= 20000:
        target = "전남광주통합특별시장(재생에너지 발전사업 심의위원회 심의)"
        text = f"설비용량 {capacity_kw:,.0f} kW는 전남광주통합특별시장의 발전사업허가 대상입니다(2만 kW 이하 태양광 특례)."
    elif capacity_kw <= 3000:
        target = sido
        text = (f"설비용량 {capacity_kw:,.0f} kW는 {sido}의 발전사업허가 대상입니다"
                "(시·군에 재위임된 경우 해당 시장·군수).")
    else:
        target = "기후에너지환경부장관(전기위원회 심의)"
        text = f"설비용량 {capacity_kw:,.0f} kW는 3,000 kW를 넘어 기후에너지환경부장관(전기위원회 심의)의 발전사업허가 대상입니다."
    return item(9, "발전사업허가·주민 의견수렴", "INFO", text + notice, basis, submit_to=target)
REVERSE_URL = "https://nominatim.openstreetmap.org/reverse"
ELEVATION_URL = "https://api.open-meteo.com/v1/elevation"
_to_5186 = Transformer.from_crs("EPSG:4326", "EPSG:5186", always_xy=True).transform
_lock = threading.Lock()
_places = OrderedDict()
_last_reverse = 0.


def law(name, article):
    return {"law": name, "article": article, "url": lawapi.public_url(name, article)}


RE_LAW = "재생에너지개발ㆍ이용ㆍ보급촉진법"
RE_DECREE = "재생에너지개발ㆍ이용ㆍ보급촉진법시행령"


def item(number, name, result, reason, basis=(), conditions=(), manual=(), submit_to=None, data=()):
    return {"id": number, "name": name, "result": result, "label": LABELS[result], "reason": reason,
            "legal_basis": list(basis), "conditions_to_pass": list(conditions), "needs_manual_check": list(manual),
            "submit_to": submit_to, "data_sources": list(data)}


# ------------------------------------------------------------ 시·군 식별

def _province_city(address):
    province = address.get("province") or address.get("state") or ""
    city = address.get("city") or address.get("county") or address.get("town") or ""
    if siting_ordinances.province_key(province) in siting_ordinances.METROPOLITAN:
        city = siting_ordinances.province_key(province)
    return province, city


def _nearest_city(latitude, longitude):
    best = None
    for province, rows in geocoding._CITIES.items():
        for row in rows.split(";"):
            name, lat, lon = row.split(",")
            distance = math.hypot((float(lat) - latitude) * 111, (float(lon) - longitude) * 89)
            if best is None or distance < best[0]:
                best = (distance, province, name)
    return best


_SIGUNGU = None


def place_from_pnu(pnu):
    """(province, city, basis) from PNU 앞 5자리(시군구 코드) — 36판: 역지오코딩·중심점보다 우선."""
    global _SIGUNGU
    if not pnu or len(str(pnu)) < 5:
        return None
    if _SIGUNGU is None:
        _SIGUNGU = json.loads(Path(__file__).with_name("sigungu_codes.json").read_text(encoding="utf-8"))
    found = _SIGUNGU.get(str(pnu)[:5])
    if not found:
        return None
    province, name = found
    city = (name or province).split()[0]
    return siting_ordinances.province_key(province), city, f"필지 PNU 시군구 코드({str(pnu)[:5]})"


def locate(latitude, longitude):
    """(province, city, basis) for a coordinate. Nominatim reverse, else the nearest city centre."""
    global _last_reverse
    key = (round(latitude, 3), round(longitude, 3))
    with _lock:
        if key in _places:
            return _places[key]
    found = None
    if os.getenv("SITING_REVERSE_GEOCODER", "nominatim").lower() == "nominatim":
        try:
            with _lock:
                wait = 1.05 - (time.monotonic() - _last_reverse)
                if wait > 0:
                    time.sleep(wait)
                _last_reverse = time.monotonic()
            response = httpx.get(REVERSE_URL, params={"lat": latitude, "lon": longitude, "format": "jsonv2",
                                                      "zoom": 10, "accept-language": "ko"},
                                 headers={"User-Agent": "SolarTech-siting-review/1.0 (gachon AI-climate class)"},
                                 timeout=8)
            response.raise_for_status()
            province, city = _province_city(response.json().get("address") or {})
            if province:
                found = (siting_ordinances.province_key(province), city, "OpenStreetMap 역지오코딩")
        except (httpx.HTTPError, ValueError) as error:
            logger.warning("reverse geocoding failed: %s", error)
    if found is None:
        nearest = _nearest_city(latitude, longitude)
        if nearest is None or nearest[0] > 40:
            found = (None, None, "시·군 미확인")
        else:
            found = (siting_ordinances.province_key(nearest[1]), nearest[2],
                     f"가장 가까운 시·군청 위치로 추정({nearest[0]:.0f} km)")
    with _lock:
        _places[key] = found
        while len(_places) > 512:
            _places.popitem(last=False)
    return found


# ------------------------------------------------------------ 주택 이격 (항목 7)

def _projected(geometry):
    return transform(_to_5186, geometry)


def houses_near(site, radius_m):
    """Buildings within ``radius_m`` of the site boundary, split by mapped use."""
    pad_lat = radius_m / 111000 + .0005
    pad_lon = radius_m / (111000 * math.cos(math.radians(site.centroid.y))) + .0005
    west, south, east, north = site.bounds
    rows = roofprints.viewport(west - pad_lon, south - pad_lat, east + pad_lon, north + pad_lat)
    local = _projected(site)
    found = []
    for row in rows:
        distance = local.distance(_projected(shape(row["geometry"])))
        if distance <= radius_m:
            found.append({"id": row["id"], "use": row.get("use", "unknown"), "distance_m": round(distance, 1),
                          "kind": row.get("kind")})
    return found


def _is_rural(pnu):
    """PNU 리 코드(9~10번째 자리)가 00이 아니면 읍·면(리) 지역."""
    return bool(pnu) and len(pnu) >= 10 and pnu[8:10] != "00"


def _adjust_tiers(ordinance, pnu, area, today=None):
    """부록 A(35판) 세부 규칙: 충주 읍·면 100m/5호, 예산 2천㎡ 미만 100m/5호(2026. 12. 31. 시행)."""
    today = today or datetime.now(ZoneInfo("Asia/Seoul")).date()
    tiers, name = ordinance["tiers"], ordinance["name"]
    if name == "충주시" and _is_rural(pnu):
        return [(100, 5)], " 읍·면 지역"
    if name == "예산군" and area is not None and area < 2000 and today >= date(2026, 12, 31):
        return [(100, 5)], " 2천㎡ 미만 부지"
    return tiers, ""


def setback_item(site, ordinance, site_type, project, pnu=None, area=None):
    basis = [law(RE_LAW, "제27조의3"), law(RE_DECREE, "제27조의3"),
             {"law": "재생에너지 발전설비 이격거리 산정방법 등에 관한 고시(제2026-235호)", "article": "제3조~제8조",
              "url": "https://www.law.go.kr/행정규칙/재생에너지발전설비이격거리산정방법등에관한고시"}]
    if site_type == "building" or project.get("ownership") in ("community", "self_use"):
        return item(7, "이격거리", "PASS", "지붕형·주민참여형·자가소비용은 주택 이격거리를 적용하지 않습니다(법 제27조의3제3항).",
                    basis, manual=["주민참여형 요건(제27조의2) 충족 여부"])
    if ordinance is None:
        return item(7, "이격거리", "CHECK", "시·군을 확인하지 못해 조례 이격 기준을 적용하지 못했습니다. "
                    "법령 상한은 부지 경계 200m 안 주택 5호입니다.", basis, manual=["해당 시·군 조례 이격 기준"])
    tiers = ordinance["tiers"]
    where = ordinance["name"]
    if isinstance(tiers, list):
        tiers, extra = _adjust_tiers(ordinance, pnu, area)
        where += extra
    if tiers is None:
        return item(7, "이격거리", "PASS", f"{where} 조례에 태양광 주택 이격 조항이 없어 적용하지 않습니다.", basis,
                    conditions=["조례가 개정되면 최대 200m·5호 기준이 생길 수 있음"])
    if tiers == "check":
        return item(7, "이격거리", "CHECK", f"{where} 조례가 '재생에너지법에 따른다'고만 정해 수치가 없습니다. "
                    "시·군 해석을 사전협의로 확인하세요(법령 상한 200m·5호).", basis,
                    manual=["시·군 이격 적용 여부"])
    radius = max(r for r, _ in tiers)
    try:
        nearby = houses_near(site, radius)
    except (ConnectionError, PermissionError, ValueError) as error:
        return item(7, "이격거리", "CHECK", f"주변 건축물 자료를 불러오지 못했습니다({error}). "
                    f"조례 기준: {', '.join(f'{r}m 안 {n}호' for r, n in tiers)}.", basis,
                    manual=["반경 안 주택 수(건축물대장)"])
    hits, maybes = [], []
    for r, n in tiers:
        confirmed = sum(1 for b in nearby if b["use"] == "residential" and b["distance_m"] <= r)
        possible = confirmed + sum(1 for b in nearby if b["use"] == "unknown" and b["distance_m"] <= r)
        if confirmed >= n:
            hits.append((r, n, confirmed))
        elif possible >= n:
            maybes.append((r, n, confirmed, possible))
    rule = ", ".join(f"{r}m 안 {n}호" for r, n in tiers)
    data = ["Overture Maps 건물 외곽선(OSM·East Asian Buildings 포함) — 건축물대장 주용도 아님"]
    manual = ["주택 실거주(1년 내 전입) 여부 · 건축물대장 주용도·멸실 여부"]
    note = f" ({ordinance['note']})" if ordinance.get("note") else ""
    if hits:
        r, n, count = hits[0]
        return item(7, "이격거리", "BLOCK", f"부지 경계 {r}m 안 주택 {count}동 — {where} 기준 {n}호 이상{note}.",
                    basis, conditions=["주민참여형 사업으로 추진하면 미적용", "주택 수가 기준 미만이 되도록 부지 이동·축소"],
                    manual=manual, submit_to=f"{where} 개발행위허가 부서", data=data)
    if maybes:
        r, n, confirmed, possible = maybes[0]
        return item(7, "이격거리", "CHECK", f"{r}m 안 주택으로 확인된 건물 {confirmed}동, 용도 미상 건물을 포함하면 "
                    f"{possible}동으로 {where} 기준({n}호)에 걸릴 수 있습니다{note}.", basis,
                    manual=["용도 미상 건물의 주용도(건축물대장)"] + manual, data=data)
    return item(7, "이격거리", "PASS", f"{where} 기준({rule}) 안 주택이 기준 호수 미만입니다{note}.", basis,
                manual=manual, data=data)


# ------------------------------------------------------------ 경사도 (항목 8)

OPENTOPO_URL = "https://api.opentopodata.org/v1/srtm90m"
_heights = OrderedDict()


def elevations(lat, lon):
    """Ground heights (m) for up to 100 points: Open-Meteo (Copernicus 90 m), else OpenTopoData (SRTM 90 m).

    Both are free and key-less; Open-Meteo answers 429 when the shared server IP
    is over its quota, so the second provider keeps the slope check working.
    """
    key = tuple(round(v, 5) for v in (*lat, *lon))
    with _lock:
        if key in _heights:
            return _heights[key]
    try:
        response = httpx.get(ELEVATION_URL, params={"latitude": ",".join(f"{v:.6f}" for v in lat),
                                                    "longitude": ",".join(f"{v:.6f}" for v in lon)}, timeout=15)
        response.raise_for_status()
        heights = [float(v) for v in response.json()["elevation"]]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        first = error.__class__.__name__
        try:
            response = httpx.get(OPENTOPO_URL, params={"locations": "|".join(f"{a:.6f},{b:.6f}" for a, b in zip(lat, lon))},
                                 timeout=20)
            response.raise_for_status()
            heights = [float(row["elevation"]) for row in response.json()["results"]]
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as second:
            raise ValueError(f"표고 자료 서버 응답 없음(Open-Meteo {first}, OpenTopoData {second.__class__.__name__})") from second
    if len(heights) != len(lat):
        raise ValueError("표고 자료 개수가 맞지 않습니다.")
    with _lock:
        _heights[key] = heights
        while len(_heights) > 256:
            _heights.popitem(last=False)
    return heights


def site_slope(site):
    """Mean slope (degrees) over the site from Copernicus 90 m DEM samples (Open-Meteo elevation API)."""
    local = _projected(site)
    west, south, east, north = local.bounds
    span = max(east - west, north - south, 60.)
    step = max(30., span / 8)
    xs = np.arange(west - step, east + step * 1.01, step)
    ys = np.arange(south - step, north + step * 1.01, step)
    if len(xs) * len(ys) > 100:
        step = max(east - west, north - south) / 7
        xs = np.arange(west - step, east + step * 1.01, step)[:10]
        ys = np.arange(south - step, north + step * 1.01, step)[:10]
    back = Transformer.from_crs("EPSG:5186", "EPSG:4326", always_xy=True)
    grid = [(x, y) for y in ys for x in xs]
    lon, lat = back.transform([p[0] for p in grid], [p[1] for p in grid])
    z = np.array(elevations(lat, lon), dtype=float).reshape(len(ys), len(xs))
    dz_dy, dz_dx = np.gradient(z, step, step)
    slope = np.degrees(np.arctan(np.hypot(dz_dx, dz_dy)))
    inside = [slope[i, j] for i, y in enumerate(ys) for j, x in enumerate(xs) if local.buffer(step / 2).covers(Point(x, y))]
    values = inside or [float(slope[len(ys) // 2, len(xs) // 2])]
    return float(np.mean(values)), float(np.max(values)), len(values)


def slope_item(site, ordinance, site_type):
    basis = [law("산지관리법시행령", "별표3의2"), law("국토의계획및이용에관한법률시행령", "별표1의2")]
    if site_type in ("floating", "building"):
        return item(8, "경사도·지형", "PASS", "수상·지붕형은 토지 경사도 기준을 적용하지 않습니다.", basis)
    try:
        mean, steepest, samples = site_slope(site)
    except (httpx.HTTPError, ValueError, KeyError) as error:
        return item(8, "경사도·지형", "CHECK", f"표고 자료를 불러오지 못했습니다({error}).", basis,
                    manual=["측량 기반 평균경사도조사서"])
    limit = ordinance and ordinance.get("slope_limit_deg")
    data = [f"Copernicus DEM 90m(Open-Meteo 고도 API) · 표본 {samples}점 · 참고치"]
    manual = ["측량 기반 평균경사도조사서(허가 판단 기준)", "지목(임야·산지 여부)"]
    text = f"DEM 평균경사도 약 {mean:.1f}°(최대 {steepest:.1f}°)"
    if limit and mean >= limit:
        # 36판: 90m DEM 결과로는 BLOCK을 내지 않는다(5m DEM 연결 후 BLOCK 가능).
        return item(8, "경사도·지형", "CHECK", f"{text}로 {ordinance['name']} 일반 개발행위허가 기준({limit:g}°)을 넘는 것으로 "
                    "계산됩니다. 90m 격자 표고 자료라 측량 평균경사도로 확인해야 하며, 확인되면 설치할 수 없습니다.",
                    basis, manual=manual, data=data)
    if mean > 15:
        return item(8, "경사도·지형", "CHECK", f"{text} — 산지(임야)라면 태양광 산지일시사용 기준 15° 초과로 불가입니다.",
                    basis, manual=manual, data=data)
    if limit is None:
        return item(8, "경사도·지형", "CHECK", f"{text}. 시·군 경사도 기준을 확인하지 못했습니다.", basis, manual=manual, data=data)
    return item(8, "경사도·지형", "PASS" if mean <= 10 else "CHECK",
                f"{text} — {ordinance['name']} 기준 {limit:g}° 미만입니다." +
                ("" if mean <= 10 else " 산지라면 재해위험성 검토의견서가 필요합니다."), basis, manual=manual, data=data)


# ------------------------------------------------------------ 종합

def _gyeonggi(target):
    try:
        result = regulations.check(target)
    except Exception as error:  # upstream or validation: unknown, never clear
        return {"status": "error", "warning": str(error), "items": []}
    if not result.get("configured", True) and result.get("status") != "outside":
        result["status"] = "unconfigured"
    return result


# ------------------------------------------------------------ VWorld 토지이용계획

def _land_use(site, target, has_boundary):
    """필지(연속지적도)와 그 필지들의 용도지역·지구 판정. 키가 없거나 실패해도 판정은 계속한다."""
    if not vworld.configured():
        return {"status": "unconfigured", "zones": []}
    try:
        if has_boundary:
            parcels, total = vworld.parcels_for(site)
            point_parcel = None
        else:
            parcel = vworld.parcel_at(target["latitude"], target["longitude"])
            parcels, total = ([parcel], 1) if parcel else ([], 0)
            point_parcel = parcel["geometry"] if parcel and parcel["geometry"] is not None and parcel["geometry"].is_valid else None
        rows = vworld.land_use_many([parcel["pnu"] for parcel in parcels])
    except vworld.VWorldError as error:
        logger.warning("VWorld land use failed: %s", error)
        return {"status": "error", "error": str(error), "zones": []}
    judged = landuse.judge(rows)
    return {"status": "ok", "source": vworld.SOURCE, "rules": judged["source"],
            "parcels": [{k: v for k, v in vworld.public(parcel).items() if k != "geometry"} for parcel in parcels],
            "parcel_count": total, "zones": judged["zones"], "overall": judged["overall"], "point_parcel": point_parcel}


def _stricter(first, second):
    return first if RANK[first] >= RANK[second] else second


def _apply_land_use(items, land, floating):
    """Escalate items by the zones the 매칭표 assigns to them; PASS where VWorld shows none."""
    by_id = {row["id"]: row for row in items}
    zones = land["zones"]
    parcels = land["parcels"]

    def describe(rows):
        # 36판: 화면 문구는 매칭표 D열(사용자 화면 문구)을 그대로, 개발자 메모·코드는 내보내지 않는다.
        texts = [zone.get("display_note") or f"{zone['name']}({zone['relation'] or '관계 미상'})"
                 for zone in rows if zone.get("display_note") or zone["result"] != "PASS"]
        return " ".join(dict.fromkeys(text if text.endswith((".", ")")) else text + "." for text in texts))

    def escalate(number, rows, none_text=None):
        row = by_id[number]
        info = [zone for zone in rows if zone["result"] == "INFO"]
        if none_text and rows and len(info) == len(rows):
            # '접함' 같은 참고(INFO) 구역만 있으면 해당 없음 문장에 참고로만 붙인다.
            escalate(number, [], none_text)
            row["reason"] += f" 참고: {describe(info)}"
            return
        if rows and row["result"] == "UNJUDGED":
            row["reason"] = row["reason"].replace(NO_LAND_USE, "").strip()
        if rows:
            # 전국 자료(VWorld)로 판정했으면 경기 레이어 '겹치지 않습니다' 문장은 뺀다(26판 0-1-1).
            for sentence in REGIONAL_PASS:
                row["reason"] = row["reason"].replace(sentence, "").strip()
        if rows:
            worst = max((zone["result"] for zone in rows), key=RANK.get)
            row["result"] = _stricter(row["result"], worst)
            row["reason"] = f"{row['reason']} {describe(rows)}".strip()
        elif none_text and row["result"] in ("CHECK", "UNJUDGED", "PASS"):
            # 전국 자료(VWorld)로 판정했으면 지역 자료 문장(경기 레이어)은 빼서 혼동을 막는다(26판 0-1-1).
            row["result"], row["reason"] = "PASS", none_text
            row["needs_manual_check"] = []
        row["label"] = LABELS[row["result"]]
        row["data_sources"] = list(dict.fromkeys(row["data_sources"] + [vworld.SOURCE]))

    # 1 지목: 연속지적도 지번 끝 글자(대·전·답·임 등)
    if parcels and not floating:
        row = by_id[1]
        names = ", ".join(f"{p['jibun'] or p['pnu']}" for p in parcels[:4])
        more = f" 외 {land['parcel_count'] - 4}필지" if land["parcel_count"] > 4 else ""
        categories = sorted({p["category"] for p in parcels if p.get("category")})
        row["reason"] = (f"필지 {names}{more} · 지목 {', '.join(categories) or '미확인'}. "
                         "지목에 따라 농지전용·산지일시사용 등 허가 경로가 갈립니다."
                         + (" 임야가 있으면 산지관리법 기준(평균경사 15° 이하 등)을 따릅니다." if "임" in categories else ""))
        row["data_sources"] = list(dict.fromkeys(row["data_sources"] + [vworld.SOURCE]))
        row["needs_manual_check"] = ["소유자·사용권(등기)"]
        row["result"] = _stricter("CHECK", row["result"]) if row["result"] != "UNJUDGED" else "CHECK"
        row["label"] = LABELS[row["result"]]
    unmatched = [zone for zone in zones if zone["item"] is None and zone["result"] != "PASS"]
    escalate(2, landuse.for_item(land, 2) + unmatched, "토지이용계획상 보호지역·보전지역에 해당하지 않습니다.")
    # '직접 확인할 것'은 매칭되지 않은 이름이 있을 때만(26판). 정상이면 신청 서류 안내로.
    unknown_names = [zone["name"] for zone in unmatched if zone.get("code") is None and zone["result"] != "INFO"]
    if unknown_names:
        by_id[2]["needs_manual_check"] = [f"토지이용계획확인서로 행위제한 확인: {', '.join(unknown_names)}"]
    else:
        by_id[2]["needs_manual_check"] = []
        by_id[2]["reason"] += " 허가 신청 시 토지이용계획확인서를 발급해 첨부합니다."
    military = landuse.for_item(land, 3)
    if military:
        if by_id[3]["result"] == "UNJUDGED":
            by_id[3]["result"], by_id[3]["reason"] = "CHECK", ""
        escalate(3, military)
    else:
        by_id[3]["result"], by_id[3]["label"] = "CHECK", LABELS["CHECK"]
        by_id[3]["reason"] = ("토지이용계획(VWorld)에 군사 관련 구역 표시는 없습니다. 군사기지·비행안전구역은 공개 제한 자료라 "
                              "빠질 수 있어 토지이용계획확인서로 확인하세요.")
        by_id[3]["data_sources"] = list(dict.fromkeys(by_id[3]["data_sources"] + [vworld.SOURCE]))
    escalate(4, landuse.for_item(land, 4), "토지이용계획(VWorld)에 개발행위허가 제한·지구단위계획 표시가 없습니다.")
    water = landuse.for_item(land, 5)
    if any(zone["code"] == "K06" and zone["result"] == "BLOCK" for zone in water):
        by_id[5]["data_sources"] = list(dict.fromkeys(by_id[5]["data_sources"] + [vworld.SOURCE]))
        water = [zone for zone in water if zone["code"] != "K06"]  # 항목 5 본문이 이미 상수원보호구역 판정
    escalate(5, water, "토지이용계획상 상수원보호구역·수변구역·특별대책지역에 해당하지 않습니다.")
    # 10 개발행위허가·산지·농지: VWorld로 지목·용도지역을 받았으니 '연결 전' 대신 실제 근거로 안내
    if not floating and by_id[10]["result"] == "UNJUDGED":
        categories = sorted({p["category"] for p in parcels if p.get("category")})
        zoning_names = [zone["name"] for zone in zones if zone["grade"] == "계산용"]
        by_id[10].update(result="CHECK", reason=(
            f"지목 {', '.join(categories) or '미확인'}" + (f" · 용도지역 {', '.join(zoning_names)}" if zoning_names else "")
            + " 기준으로 개발행위허가(국토계획법), 농지 타용도 일시사용(농지법), 산지일시사용(준보전산지) 중 허가 경로가 정해집니다."),
            needs_manual_check=["용도지역별 개발행위 규모 한도(조례)"])
        by_id[10]["data_sources"] = list(dict.fromkeys(by_id[10]["data_sources"] + [vworld.SOURCE]))
    # 6 하천·수면(지상): 토지이용계획 하천구역·소하천구역·공유수면 또는 지목 하천(천)·구거(구)
    if not floating:
        river_zones = landuse.for_item(land, 6)
        river_land = sorted({p["category"] for p in parcels if p.get("category") in ("천", "구")})
        row = by_id[6]
        row["data_sources"] = list(dict.fromkeys(row["data_sources"] + [vworld.SOURCE]))
        if river_zones or river_land:
            names = [zone["name"] for zone in river_zones] + [{"천": "지목 하천", "구": "지목 구거"}[c] for c in river_land]
            row.update(result=_stricter("CONSULT", max((z["result"] for z in river_zones), key=RANK.get, default="CONSULT")),
                       reason=f"{', '.join(names)}이(가) 있어 하천·소하천 점용허가를 받거나 해당 부분을 사업구역에서 제척해야 합니다.",
                       needs_manual_check=[])
        else:
            row.update(result="PASS", needs_manual_check=[],
                       reason="토지이용계획상 하천구역·소하천구역·공유수면에 해당하지 않으며, 지목에 하천·구거가 없습니다.")
    for number in (7, 8, 10, 11) if not floating else (6, 7, 8, 10, 11):
        rows = landuse.for_item(land, number)
        if floating and number == 10:
            rows = [zone for zone in rows if zone.get("relation") != "접함"]  # 27판: 수상이면 '접함' 육지는 표시 안 함
        escalate(number, rows)
    # 8 경사도: VWorld 지목으로 임야(산지) 여부를 정한다 — "VWorld 연결 전" 수동 확인 안내를 바꾼다.
    slope = by_id[8]
    if parcels and not floating:
        categories = {p["category"] for p in parcels if p.get("category")}
        manual = [check for check in slope["needs_manual_check"] if "VWorld 연결 전" not in check]
        if "임" in categories:
            slope["reason"] += " 지목에 임야가 있어 산지관리법 기준(평균경사 15° 이하, 산지일시사용허가)을 적용합니다."
            if "15° 초과" in slope["reason"]:
                # 36판: 90m DEM 결과로는 BLOCK을 내지 않는다 — 확인 필요로 두고 측량 확인을 안내
                slope["result"] = _stricter(slope["result"], "CHECK")
                slope["reason"] += " 90m 격자 표고 자료라 측량 평균경사도로 확인해야 하며, 15°를 넘으면 설치할 수 없습니다."
        elif categories:
            slope["reason"] += f" 지목({', '.join(sorted(categories))})에 임야가 없어 산지 경사 기준은 해당하지 않습니다."
        slope["needs_manual_check"] = manual
        slope["label"] = LABELS[slope["result"]]
        slope["data_sources"] = list(dict.fromkeys(slope["data_sources"] + [vworld.SOURCE]))
    zoning = [zone["name"] for zone in zones if zone["grade"] == "계산용"]
    if zoning:
        for number in (10, 11):
            if "용도지역" not in by_id[number]["reason"]:
                by_id[number]["reason"] += f" 용도지역: {', '.join(zoning)}."
    for row in items:
        row["label"] = LABELS[row["result"]]


# 10-A 공통 기준: 조례에 생태자연도 1등급 보전(개발행위 불가)이 있는 곳(35판, 홍성은 2·3등급만 허용).
ECOLOGY_GRADE1_BLOCK = {"하남시", "경주시", "청도군", "칠곡군", "양양군", "홍성군"}  # 서울은 비오톱 기준(36판)


def _apply_ecology_and_landslide(items, site, land, ordinance=None):
    """생태자연도(부록 E ④, 항목 11)와 산지 산사태 위험(부록 E ⑤ WMS만일 때 규칙, 항목 8)."""
    by_id = {row["id"]: row for row in items}
    eia = by_id[11]
    try:
        eco = ecology.grades(site)
    except Exception as error:  # 판정 전체를 멈추지 않는다
        logger.warning("ecology failed: %s", error)
        eco = None
    if eco is None:
        eia["reason"] += (" 생태자연도 등급은 국립생태원 API 연결 전이라 미판정입니다."
                          if not ecology.configured() else " 생태자연도 등급을 받지 못해 미판정입니다.")
        eia["needs_manual_check"] = list(dict.fromkeys(eia["needs_manual_check"] + ["생태자연도 등급(환경공간정보서비스 EGIS)"]))
    elif eco["grade"] in (1, 2):
        text = {1: "생태자연도 1등급 권역과 겹칩니다.",
                2: "생태자연도 2등급 권역과 겹칩니다. 환경영향평가 대상이면 식생 등급에 따라 회피 또는 신중 검토 대상입니다."}[eco["grade"]]
        if eco["vegetation"]:
            text += f" 식생 평가 등급: {', '.join(eco['vegetation'])}."
        place = (ordinance or {}).get("name")
        if eco["grade"] == 1 and place == "서울특별시":
            # 36판: 서울은 생태자연도가 아니라 도시생태현황(비오톱) 1등급 기준
            eia["result"] = _stricter(eia["result"], "CHECK")
            text += (" 서울특별시 조례는 생태자연도가 아니라 도시생태현황(비오톱) 1등급 토지의 개발을 제한합니다. "
                     "비오톱 등급을 서울시 도시생태현황도로 확인해야 합니다.")
        elif eco["grade"] == 1 and place in ECOLOGY_GRADE1_BLOCK:
            eia["result"] = _stricter(eia["result"], "BLOCK")
            text += f" {place} 조례가 생태자연도 1등급 지역의 개발을 제한해 설치할 수 없습니다."
        elif eco["grade"] == 1:
            # 36판: 조건문으로 끝내지 않고 확정 문구
            text += (f" {place or '이 시·군'} 조례에는 생태자연도 1등급 입지 제한이 없습니다. "
                     "소규모 환경영향평가 대상이면 협의 지침상 회피지역입니다.")
            eia["result"] = _stricter(eia["result"], "CHECK")
        else:
            eia["result"] = _stricter(eia["result"], "CHECK")
        eia["reason"] += " " + text
        eia["data_sources"] = list(dict.fromkeys(eia["data_sources"] + [ecology.SOURCE]))
    else:
        eia["reason"] += " 생태자연도 1·2등급 권역과 겹치지 않습니다." if eco["features"] else " 생태자연도 등급 구역 자료가 없습니다(3등급·미지정)."
        eia["data_sources"] = list(dict.fromkeys(eia["data_sources"] + [ecology.SOURCE]))
    # 산사태위험지도: WFS 등급 연결 전(부록 E ⑤ 개발 단계 확인) → 산지면 CHECK + 재해위험성 검토의견서 안내
    forest = any(p.get("category") == "임" for p in land.get("parcels", []))
    if forest:
        slope = by_id[8]
        slope["result"] = _stricter(slope["result"], "CHECK")
        slope["reason"] += " 산지라 산사태 위험 확인이 필요하며, 허가 신청 시 재해위험성 검토의견서를 제출해야 합니다."
        slope["needs_manual_check"] = list(dict.fromkeys(slope["needs_manual_check"] + ["산사태위험지도 등급(산림청)"]))
    for row in (eia, by_id[8]):
        row["label"] = LABELS[row["result"]]


ROOFTOP_NOTE = ("기존 건축물 지붕 설치라 토지 형질변경이 없어 필지의 토지이용 행위제한(도로·철도 저촉 등)은 "
                "대개 적용되지 않습니다. 토지이용계획확인서로 확인합니다.")


def _soften_for_rooftop(items, area):
    """지붕형: 필지에 걸친 도로·철도 저촉 같은 토지 행위제한은 불가가 아니라 확인 대상으로 낮춘다."""
    by_id = {row["id"]: row for row in items}
    for number in (2, 4):
        row = by_id[number]
        if row["result"] in ("BLOCK", "CONSULT"):
            row["result"], row["label"] = "CHECK", LABELS["CHECK"]
            row["reason"] = " ".join(f"{ROOFTOP_NOTE} {row['reason']}".split())
    first = by_id[1]
    first["reason"] = (first["reason"].replace("지목에 따라 농지전용·산지일시사용 등 허가 경로가 갈립니다.",
                                               "지붕 설치는 지목 변경·전용 허가가 필요 없습니다.")
                       + " 건축물 소유자 동의 또는 지붕 임대차 계약을 확인합니다.")
    tenth = by_id[10]
    tenth.update(result="CHECK", label=LABELS["CHECK"],
                 reason="건축물 지붕 설치는 개발행위허가·농지·산지 전용 대상이 아닙니다. 건축법상 구조안전(하중) 확인과, "
                        "높이·면적에 따라 공작물 축조신고가 필요한지 확인합니다.",
                 needs_manual_check=["건축물 구조안전 확인(하중)", "공작물 축조신고 대상 여부"])
    eia = by_id[11]
    if eia["result"] == "CHECK" and "사업면적" in eia["reason"]:
        eia.update(result="PASS", label=LABELS["PASS"],
                   reason=f"지붕 설치는 토지 개발 면적이 없어 소규모 환경영향평가 대상이 아닙니다(필지 {area:,.0f} m²).",
                   needs_manual_check=[])


def _soften_shore_for_floating(items):
    """수상: 경계가 물가 필지(산지·농지)에 걸쳐 나온 육상 행위제한은 '불가'가 아니라 육상 시설 확인 대상."""
    row = next(row for row in items if row["id"] == 10)
    if row["result"] in ("BLOCK", "COND", "CONSULT"):
        row["result"], row["label"] = "CHECK", LABELS["CHECK"]
        row["reason"] += (" 사업구역 중 육지는 패널을 두지 않는 것으로 보았습니다. 인버터·관리동 등 육상 시설을 이곳에 두면 "
                          "산지일시사용허가(준보전산지만 가능, 공익용·임업용산지는 불가) 또는 농지전용허가가 필요합니다.")
        if any(word in row["reason"] for word in ("보전산지입니다", "공익용산지", "임업용산지입니다")):
            row["reason"] += " 공익용·임업용산지 부분에는 육상 시설을 둘 수 없습니다."
        row["needs_manual_check"] = list(dict.fromkeys(row.get("needs_manual_check", []) + ["육상 시설(계류·전기실) 위치"]))


def review(target, site_type="floating", capacity_kw=None, project=None):
    project = project or {}
    geometry = target.get("geometry")
    site = shape(geometry) if geometry else Point(target["longitude"], target["latitude"]).buffer(.0003)
    if site.is_empty or not site.is_valid:
        raise ValueError("판정할 부지 경계가 올바르지 않습니다.")
    land = _land_use(site, target, bool(geometry))
    if not geometry and land.get("point_parcel") is not None:
        site = land["point_parcel"]  # 점만 찍었으면 그 필지 경계로 판정
    area = abs(_projected(site).area)
    floating = site_type == "floating"
    first_pnu = next((p.get("pnu") for p in land.get("parcels", []) if p.get("pnu")), None)
    province, city, place_basis = place_from_pnu(first_pnu) or locate(target["latitude"], target["longitude"])
    ordinance = siting_ordinances.lookup(province, city) if province else None
    gg = _gyeonggi({"latitude": target["latitude"], "longitude": target["longitude"], "geometry": geometry})
    overlaps = [row["label"] for row in gg.get("items", []) if row.get("status") == "overlap"]
    water_source = "drinking_water_protection_area" in {row["id"] for row in gg.get("items", []) if row.get("status") == "overlap"}
    water_zones = [zone for zone in land.get("zones", []) if zone["code"] == "K06" and zone["result"] == "BLOCK"]
    water_source = water_source or bool(water_zones)
    gg_known = bool(gg.get("configured") and gg.get("items") and all(row.get("status") != "unknown" for row in gg["items"]))
    items = []

    # 1 지목
    items.append(item(1, "지목·소유·사용권", "INFO" if floating else "UNJUDGED",
                      "수면 유형(하천구역·댐·농업용 저수지·공유수면)에 따라 사용권 확보 경로가 다릅니다(항목 6)." if floating else
                      "지목(전·답·임야 등)에 따라 농지전용·산지일시사용 등 허가 경로가 갈립니다. " + NO_LAND_USE,
                      [law("공간정보의구축및관리등에관한법률", "제67조")],
                      manual=[] if floating else ["필지 지목·소유자(토지이음·등기)"]))
    # 2 보호지역 (경기 레이어)
    other = [label for label in overlaps if label != "상수원보호구역"]
    if other:
        items.append(item(2, "보호지역", "CONSULT", f"{', '.join(other)}과(와) 겹칩니다. 구역별 허가·협의가 필요하고 일부는 불가입니다.",
                          [law("국토의계획및이용에관한법률시행령", "별표1의2")], data=[regulations.SOURCE]))
    elif gg_known:
        items.append(item(2, "보호지역", "PASS", "경기기후플랫폼 규제 레이어와 겹치지 않습니다.", data=[regulations.SOURCE],
                          manual=["토지이용계획확인서(전국 공통 확인)"]))
    else:
        items.append(item(2, "보호지역", "UNJUDGED", NO_LAND_USE + " 토지이용계획확인서로 보호구역 여부를 확인하세요.",
                          manual=["토지이용계획확인서(토지이음)"]))
    # 3·4 군사·개발행위허가 제한 (VWorld)
    items.append(item(3, "군사시설보호구역·비행안전구역", "UNJUDGED", NO_LAND_USE + " "
                      "구역 안이면 군 협의, 일부 구역은 불가입니다.", [law("군사기지및군사시설보호법", "제13조")],
                      manual=["토지이용계획확인서 군사시설보호구역 표시"]))
    items.append(item(4, "개발행위허가 제한구역", "UNJUDGED", NO_LAND_USE + " 지정 기간 중이면 불가입니다.",
                      [law("국토의계획및이용에관한법률", "제63조")], manual=["토지이음 개발행위허가 제한 고시"]))
    # 5 상수원보호구역
    if water_source:
        if floating:
            items.append(item(5, "상수원보호구역", "COND", "상수원보호구역 안 수상태양광은 지자체·K-water·한수원·농어촌공사(또는 공동출자 SPC)가 "
                              "직접 설치·운영하고 주민이 참여할 때만 가능합니다(2026. 7. 21. 개정).",
                              [law("상수원관리규칙", "제12조")],
                              conditions=["공공기관 직접 설치·운영", "지방환경관서와 환경관리계획 협의", "주민 참여(법 제27조의2)"],
                              submit_to="지방환경청·관할 시·군", data=[regulations.SOURCE]))
        else:
            items.append(item(5, "상수원보호구역", "BLOCK", "상수원보호구역 안 민간 일반 지상 태양광은 허가 대상이 아닙니다.",
                              [law("수도법", "제7조"), law("상수원관리규칙", "제12조")],
                              conditions=["건축물·공작물 옥상, 도시·군계획시설 부지(형질변경 없음), 주택 대지면 조건부",
                                          "농협·산림조합·영농조합·주민 협동조합 등이 설치·운영하면 조건부"],
                              data=[regulations.SOURCE]))
    elif gg_known:
        items.append(item(5, "상수원보호구역", "PASS", "경기 상수원보호구역 레이어와 겹치지 않습니다.", data=[regulations.SOURCE]))
    else:
        items.append(item(5, "상수원보호구역", "UNJUDGED", NO_LAND_USE,
                          [law("수도법", "제7조")], manual=["토지이용계획확인서 상수원보호구역 표시"]))
    # 6 하천·수면
    if floating:
        rule = ordinance and ordinance.get("floating_rule")
        if rule and rule["result"] in ("BLOCK", "COND"):
            items.append(item(6, "하천구역·수면", rule["result"], f"{ordinance['name']} 조례: {rule['text']}. "
                              "이격이 아닌 입지 기준이라 법 개정 후에도 유효합니다(조례 개정 여부는 시·군에 확인).",
                              [law("하천법", "제33조"), law("농어촌정비법", "제23조")], submit_to=f"{ordinance['name']}·수면관리자"))
        else:
            extra = (f" 참고: {ordinance['name']} 조례 — {rule['text']}"
                     + ("(재생에너지법 제27조의3 범위 밖이라 판정에 쓰지 않음)." if "구 조례" in rule["text"] else ".")) if rule else ""
            items.append(item(6, "하천구역·수면", "CONSULT", "수면 관리주체(하천관리청·K-water·농어촌공사·공유수면관리청)의 점용·사용 허가와 "
                              "수면 사용권이 필요합니다. 협착부·수충부·합류부, 취수탑·보 인근은 피해야 합니다." + extra,
                              [law("하천법", "제33조"), law("공유수면관리및매립에관한법률", "제8조"), law("농어촌정비법", "제23조")],
                              conditions=["농어촌공사 저수지는 수면의 10%(담수호 20%) 이내 원칙"],
                              manual=["수면 유형·관리주체 확인"] + (["조례 수면 조항 확인"] if rule else []),
                              submit_to="수면 관리주체"))
    else:
        items.append(item(6, "하천구역·수면", "UNJUDGED", NO_LAND_USE + " 하천구역·구거가 포함되면 점용허가 또는 제척이 필요합니다.",
                          [law("하천법", "제33조"), law("소하천정비법", "제14조")]))
    # 7 이격거리
    first_parcel_pnu = next((p.get("pnu") for p in land.get("parcels", []) if p.get("pnu")), None)
    items.append(setback_item(site, ordinance, site_type, project, first_parcel_pnu, area))
    # 8 경사도
    items.append(slope_item(site, ordinance, site_type))
    # 9 발전사업 허가 (34판: 실제 기관 이름; 필지 PNU가 오면 그것으로 시·도를 정한다)
    items.append(permit_item(capacity_kw, province, first_pnu))
    # 10 개발행위허가·농지·산지
    items.append(item(10, "개발행위허가·산지·농지", "INFO" if floating else "UNJUDGED",
                      "수상은 점용·사용허가 경로를 따릅니다." if floating else
                      "지목·용도지역별로 개발행위허가, 농지 타용도 일시사용, 산지일시사용(준보전산지) 중 경로가 정해집니다. "
                      + NO_LAND_USE,
                      [law("국토의계획및이용에관한법률", "제56조"), law("산지관리법", "제15조의2"), law("농지법", "제36조")],
                      manual=[] if floating else ["지목·용도지역(토지이용계획확인서)"]))
    # 11 환경영향평가
    basis = [law("환경영향평가법시행령", "별표3"), law("환경영향평가법시행령", "별표4")]
    if capacity_kw and capacity_kw >= 100000:
        items.append(item(11, "환경영향평가", "CONSULT", "태양광 10만 kW 이상은 환경영향평가 대상입니다.", basis, submit_to="유역·지방환경청"))
    elif floating and area >= 10000:
        depth = target.get("water_depth_m")
        manual = ["설계최저수위 기준 여유수심 3m 이상", "취수탑 상류·인접 여부"]
        items.append(item(11, "환경영향평가", "CONSULT",
                          f"수상 사업면적 {area:,.0f} m² — 하천구역이면 1만 m² 이상 소규모 환경영향평가 대상이며, "
                          "환경부 수상태양광 협의 지침(여유수심 3m, 취수탑 이격)이 적용됩니다." +
                          (f" 입력 수심 {depth:g} m는 여유수심 3m 기준에 {'미달' if depth < 3 else '충족'}합니다." if depth is not None else ""),
                          basis, manual=manual, submit_to="유역·지방환경청"))
    elif not floating and area >= 5000:
        items.append(item(11, "환경영향평가", "CHECK", f"사업면적 {area:,.0f} m² — 용도지역에 따라 소규모 환경영향평가 대상일 수 있습니다"
                          "(보전관리·자연환경보전 5,000 m², 생산관리·농림 7,500 m², 계획관리 1만 m²).",
                          basis, manual=["용도지역", "주변 50m 안 기존 승인 사업(연접 합산)"]))
    else:
        items.append(item(11, "환경영향평가", "PASS", f"사업면적 {area:,.0f} m²로 일반적인 소규모 환경영향평가 기준 면적 미만입니다.",
                          basis, manual=["보호지역 안이면 기준 면적이 더 작음"]))
    # 12 계통
    items.append(item(12, "계통연계", "UNJUDGED", "한전 분산전원 연계정보 API 연결 전이라 판정하지 않았습니다(미판정). "
                      "한전ON 연계 가능 용량으로 변전소·배전선로 여유를 확인하세요. 접속 여유가 없으면 발전사업허가가 "
                      "불허될 수 있습니다(전기사업법 제7조제5항제4호의2).", [law("전기사업법", "제7조")],
                      manual=["한전ON 접속가능용량"]))

    if land["status"] == "ok":
        _apply_land_use(items, land, floating)
    if not floating:
        _apply_ecology_and_landslide(items, site, land, ordinance)
    if site_type == "building":
        _soften_for_rooftop(items, area)
    if floating:
        _soften_shore_for_floating(items)

    scope_note = ""
    if land["status"] == "ok" and not land.get("parcels"):
        # 36판: 클릭 지점에 지적 필지가 없으면(바다 등) 모든 항목 미판정 + 판정 범위 밖. 기본 면적으로 계산하지 않는다.
        for row in items:
            row.update(result="UNJUDGED", label=LABELS["UNJUDGED"], conditions_to_pass=[],
                       reason="이 위치에는 지적 필지가 없어 판정 범위 밖입니다(바다·미등록 수면 등). "
                              "해상 태양광은 이 서비스의 판정 범위가 아닙니다.")
        scope_note = "판정 범위 밖"
    elif floating and land["status"] == "ok" and land.get("parcels"):
        water_categories = {"유", "천", "구"}
        categories = {p.get("category") for p in land["parcels"]}
        water_zones = [z for z in land.get("zones", []) if z.get("code") in ("K09", "K10", "K11", "K12", "K112", "K114")
                       and z.get("relation") == "포함"]
        if not (categories & water_categories) and not water_zones:
            row = next(r for r in items if r["id"] == 6)
            shown = ", ".join(sorted(c for c in categories if c)) or "미확인"
            row.update(result="CHECK", label=LABELS["CHECK"], conditions_to_pass=[],
                       reason=f"선택한 위치가 수면이 아닙니다(지목 {shown}). 지도에서 수면을 다시 고르거나 사업 유형을 지상으로 바꾸세요.")
            scope_note = "확인 필요 · 선택한 위치가 수면이 아님"

    decisive = [row for row in items if row["result"] not in ("INFO", "UNJUDGED")]
    overall = max(decisive, key=lambda row: RANK[row["result"]])["result"] if decisive else "PASS"
    if scope_note.startswith("확인 필요"):
        overall = "CHECK"  # 36판: 수상 규칙으로 판정하지 않고 종합 CHECK
    unjudged = [row["id"] for row in items if row["result"] == "UNJUDGED"]
    return {"as_of": AS_OF, "reviewed_on": datetime.now(ZoneInfo("Asia/Seoul")).date().isoformat(), "site_type": site_type,
            "area_m2": round(area, 1), "capacity_kw": capacity_kw,
            "place": {"province": province, "city": city, "basis": place_basis,
                      "ordinance": ordinance and {k: ordinance[k] for k in ("name", "tiers", "slope_limit_deg", "note", "floating_rule")}},
            "overall": overall, "overall_label": (scope_note or LABELS[overall]) + (f" · 미판정 {len(unjudged)}개 항목" if unjudged else ""),
            "unjudged": unjudged, "items": items,
            "disclaimer": DISCLAIMER, "source": SOURCE,
            "land_use": {key: value for key, value in land.items() if key != "point_parcel"},
            "connections": {"gyeonggi_layers": gg.get("status"), "vworld": land["status"],
                            "law_api": bool(os.getenv("LAW_API_OC", "").strip())}}
