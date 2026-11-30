"""VWorld 국가중점데이터: 연속지적도 WFS(점·구역 → 필지)와 토지이용계획속성조회(필지 → 용도지역·지구).

인증키는 Render 환경변수 ``VWORLD_API_KEY``, 키를 발급받을 때 등록한 서비스 URL은
``VWORLD_DOMAIN`` (기본: 배포 주소). 키가 없거나 VWorld가 응답하지 않으면 None/오류를
돌려주고, 입지 판정은 해당 항목을 CHECK로 남긴다(판정 자체는 멈추지 않는다).

* 연속지적도WFS조회  GET /ned/wfs/getCtnlgsSpceWFS  (bbox는 EPSG:4326일 때 위도,경도 순서)
  응답이 없으면 2D 데이터 API(LP_PA_CBND_BUBUN, geomFilter=POINT)로 한 번 더 찾는다.
* 토지이용계획속성조회 GET /ned/data/getLandUseAttr?pnu=…&format=json → landUses.field[]
"""

import logging
import os
import re
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import httpx
from shapely.geometry import Point, shape

from . import memory

logger = logging.getLogger(__name__)
BASE = "https://api.vworld.kr"
PARCEL_WFS = f"{BASE}/ned/wfs/getCtnlgsSpceWFS"
PARCEL_DATA = f"{BASE}/req/data"
LAND_USE = f"{BASE}/ned/data/getLandUseAttr"
SOURCE = "VWorld 국가중점데이터 (연속지적도·토지이용계획, 국토교통부)"
MAX_PARCELS = 12  # 큰 구역은 겹치는 면적이 큰 필지부터 이만큼만 조회
TIMEOUT = 8
_cache = OrderedDict()
_lock = threading.Lock()
memory.on_pressure(_cache.clear)


class VWorldError(Exception):
    pass


def configured():
    return bool(os.getenv("VWORLD_API_KEY", "").strip())


def _auth():
    return {"key": os.getenv("VWORLD_API_KEY", "").strip(),
            "domain": os.getenv("VWORLD_DOMAIN", "https://solartech-gold.vercel.app").strip()}


def _relay():
    """(url, secret) of the Seoul-region relay on Vercel, or None to call VWorld directly.

    VWorld refuses servers outside Korea; Render runs in Singapore, so in production the
    calls go through frontend/api/vworld-relay.js (Vercel icn1) with a shared secret.
    """
    url = os.getenv("VWORLD_RELAY_URL", "").strip()
    secret = os.getenv("VWORLD_RELAY_SECRET", "").strip()
    return (url, secret) if url and secret else None


def _get(url, params):
    auth = _auth()
    relay = _relay()
    try:
        if relay:
            response = httpx.get(relay[0], params={"path": url.removeprefix(BASE), **params, **auth}, timeout=TIMEOUT + 2,
                                 headers={"x-relay-secret": relay[1]})
        else:
            response = httpx.get(url, params={**params, **auth}, timeout=TIMEOUT, headers={"Referer": auth["domain"]})
        response.raise_for_status()
        payload = response.json()
    except httpx.HTTPStatusError as error:
        code = error.response.status_code
        snippet = error.response.text[:120].replace("\n", " ")
        where = "중계(Vercel)" if relay else "VWorld"
        hint = " 해외 서버 접속 제한일 수 있어 VWORLD_RELAY_URL·VWORLD_RELAY_SECRET 설정이 필요합니다." if not relay else ""
        raise VWorldError(f"{where} 응답 {code}: {snippet}.{hint}") from error
    except httpx.HTTPError as error:
        raise VWorldError(f"VWorld 연결 실패({type(error).__name__}). 해외 서버 접속 제한이나 점검일 수 있습니다.") from error
    except ValueError as error:
        text = response.text[:160].replace("\n", " ")
        raise VWorldError(f"VWorld 응답을 읽지 못했습니다 (인증키·서비스 URL 확인): {text}") from error
    # 오류는 HTTP 200에 메시지로 온다 (예: response.status = ERROR, INCORRECT_KEY)
    status = ((payload.get("response") or {}).get("status") if isinstance(payload, dict) else None)
    if status in ("ERROR",):
        error = (payload["response"].get("error") or {})
        raise VWorldError(f"VWorld 오류: {error.get('text') or error.get('code') or status}")
    return payload


def _cached(key, compute):
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    value = compute()
    with _lock:
        _cache[key] = value
        while len(_cache) > 256:
            _cache.popitem(last=False)
    return value


def _parcel(feature):
    props = {str(k).lower(): v for k, v in (feature.get("properties") or {}).items()}
    pnu = str(props.get("pnu") or "").strip()
    if len(pnu) != 19:
        return None
    # 2D 데이터 API는 jibun, 국가중점 WFS는 lnm_lndcgr_smbol — 둘 다 "31대"처럼 지번 뒤에 지목이 붙어 온다.
    jibun = props.get("jibun") or props.get("lnm_lndcgr_smbol") or props.get("jibun_nm") or ""
    found = re.search(r"([가-힣]+)\s*$", jibun) if isinstance(jibun, str) else None
    category = found[1] if found else props.get("lndcgr_code_nm") or None
    try:
        geometry = shape(feature["geometry"]) if feature.get("geometry") else None
    except (TypeError, ValueError, KeyError):
        geometry = None
    return {"pnu": pnu, "jibun": jibun or None, "category": category, "is_mountain": pnu[10] == "2",
            "address": props.get("addr") or props.get("ldcode_nm") or None, "geometry": geometry}


def _features(payload):
    if isinstance(payload, dict) and isinstance(payload.get("features"), list):
        return payload["features"]  # WFS GeoJSON
    result = ((payload.get("response") or {}).get("result") or {}) if isinstance(payload, dict) else {}
    return (result.get("featureCollection") or {}).get("features") or []


def parcels_in_box(west, south, east, north, limit=50):
    """Parcels whose boundary box meets the given box (EPSG:4326)."""
    payload = _get(PARCEL_WFS, {"bbox": f"{south},{west},{north},{east},EPSG:4326", "srsName": "EPSG:4326",
                                "maxFeatures": limit, "output": "application/json"})
    return [parcel for parcel in map(_parcel, _features(payload)) if parcel]


def parcel_at(latitude, longitude):
    """The parcel containing a point, or None. {pnu, jibun, category, address, geometry}."""
    def compute():
        point = Point(longitude, latitude)
        d = .00005
        try:
            found = parcels_in_box(longitude - d, latitude - d, longitude + d, latitude + d, limit=10)
        except VWorldError:
            found = []
        if not found:  # 2D 데이터 API(같은 키에 '2D 데이터 API'가 있을 때)
            payload = _get(PARCEL_DATA, {"service": "data", "request": "GetFeature", "data": "LP_PA_CBND_BUBUN",
                                         "geomFilter": f"POINT({longitude} {latitude})", "crs": "EPSG:4326",
                                         "format": "json", "size": 10, "geometry": "true"})
            found = [parcel for parcel in map(_parcel, _features(payload)) if parcel]
        inside = [parcel for parcel in found if parcel["geometry"] is not None and parcel["geometry"].covers(point)]
        return (inside or found or [None])[0]
    return _cached(("at", round(latitude, 6), round(longitude, 6)), compute)


def parcels_for(site):
    """Parcels covering a site polygon (largest overlap first, at most MAX_PARCELS)."""
    west, south, east, north = site.bounds
    found = parcels_in_box(west, south, east, north, limit=200)
    scored = []
    for parcel in found:
        geometry = parcel["geometry"]
        overlap = geometry.intersection(site).area if geometry is not None and geometry.is_valid else 0.
        if overlap > 0 or geometry is None:
            scored.append((overlap, parcel))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [parcel for _, parcel in scored[:MAX_PARCELS]], len(scored)


def land_use(pnu):
    """getLandUseAttr rows for one parcel (all pages up to 1,000 rows)."""
    def compute():
        payload = _get(LAND_USE, {"pnu": pnu, "format": "json", "numOfRows": 1000, "pageNo": 1})
        rows = ((payload.get("landUses") or {}).get("field")) if isinstance(payload, dict) else None
        if rows is None and isinstance(payload, dict) and "landUses" not in payload:
            raise VWorldError(f"토지이용계획 응답 형식이 다릅니다: {str(payload)[:160]}")
        rows = rows or []
        return rows if isinstance(rows, list) else [rows]
    return _cached(("use", pnu), compute)


def land_use_many(pnus):
    with ThreadPoolExecutor(max_workers=4) as pool:
        return [row for rows in pool.map(land_use, pnus) for row in rows]


def public(parcel):
    """JSON-safe parcel (geometry as GeoJSON)."""
    if parcel is None:
        return None
    from shapely.geometry import mapping

    return {**{k: v for k, v in parcel.items() if k != "geometry"},
            "geometry": mapping(parcel["geometry"]) if parcel["geometry"] is not None else None}


def status():
    """Whether the key works from this server (VWorld may refuse overseas servers)."""
    result = {"configured": configured(), "domain": _auth()["domain"], "relay": bool(_relay())}
    if not result["configured"]:
        return {**result, "ok": False, "error": "VWORLD_API_KEY 미설정"}
    try:
        parcel = parcel_at(37.5662952, 126.9779451)  # 서울특별시청
        rows = land_use(parcel["pnu"]) if parcel else []
        return {**result, "ok": parcel is not None, "parcel": public(parcel) and {k: v for k, v in public(parcel).items()
                                                                                  if k != "geometry"},
                "land_use_rows": len(rows)}
    except VWorldError as error:
        return {**result, "ok": False, "error": str(error)}
