"""국립생태원 생태자연도 WFS (공공데이터포털, 법령정리 35판 부록 E ④).

GET https://apis.data.go.kr/B553084/ecoapi/EcologyzmpService/wfs/getEcologyzmpWFS
    ServiceKey · typeName=tbl_opn_eczm · bbox(EPSG:5186 중부원점, 필지 범위) · maxFeatures ≤ 500

판정에 쓰는 값: eczm_grad(생태자연도 1·2·3등급, 부지와 겹치는 가장 높은 등급), vtn_evl_grad(식생 평가 등급),
frph_agcl_code(임상 영급). 키는 환경변수 ``ECOLOGY_API_KEY``(공공데이터포털 일반 인증키, Decoding).
키가 없거나 호출이 실패하면 None을 돌려주고 입지 판정은 '생태자연도 미판정'으로 안내한다.
"""

import logging
import os
import re

import httpx
from pyproj import Transformer
from shapely.ops import transform

logger = logging.getLogger(__name__)
URL = "https://apis.data.go.kr/B553084/ecoapi/EcologyzmpService/wfs/getEcologyzmpWFS"
SOURCE = "국립생태원 생태자연도 WFS (공공데이터포털)"
TIMEOUT = 12
CONNECT_TIMEOUT = 4
ATTEMPTS = 2
_cache = {}
_last = {"ok": None, "detail": "아직 호출 안 함"}
_to_5186 = Transformer.from_crs("EPSG:4326", "EPSG:5186", always_xy=True).transform


def _relay():
    """VWorld와 같은 서울 중계(frontend/api/vworld-relay.js) — (url, secret) 또는 None."""
    url = os.getenv("VWORLD_RELAY_URL", "").strip()
    secret = os.getenv("VWORLD_RELAY_SECRET", "").strip()
    return (url, secret) if url and secret else None


def configured():
    return bool(os.getenv("ECOLOGY_API_KEY", "").strip())


def _values(text, name):
    """Every <…name>value</…name> in a GML/XML response (namespace prefix ignored)."""
    return [value.strip() for value in re.findall(rf"<(?:\w+:)?{name}>\s*([^<]*?)\s*</(?:\w+:)?{name}>", text)]


def grades(site):
    """{'grade': 1|2|3|None, 'vegetation': [...], 'stand_age': [...], 'features': n} or None when unavailable."""
    key = os.getenv("ECOLOGY_API_KEY", "").strip()
    if not key:
        return None
    xmin, ymin, xmax, ymax = transform(_to_5186, site).bounds
    params = {"ServiceKey": key, "typeName": "tbl_opn_eczm", "bbox": f"{xmin:.1f},{ymin:.1f},{xmax:.1f},{ymax:.1f}",
              "maxFeatures": 500}
    cache_key = params["bbox"]
    if cache_key in _cache:
        return _cache[cache_key]
    text = None
    for attempt in range(ATTEMPTS):  # 공공데이터포털 게이트웨이가 가끔 끊겨 한 번 더 시도
        relay = _relay() if attempt else None  # 첫 시도는 직접, 실패하면 서울 중계(Vercel)로
        try:
            if relay:
                response = httpx.get(relay[0], params={"path": URL.removeprefix("https://apis.data.go.kr"), **params},
                                     headers={"x-relay-secret": relay[1]}, timeout=TIMEOUT)
            else:
                response = httpx.get(URL, params=params, timeout=httpx.Timeout(TIMEOUT, connect=CONNECT_TIMEOUT))
        except httpx.HTTPError as error:
            _last.update(ok=False, detail=f"연결 실패({'중계' if relay else '직접'}): {type(error).__name__}")
            logger.warning("ecology WFS failed (try %d): %s", attempt + 1, error)
            continue
        body = response.text
        if response.status_code != 200 or ("ERROR" in body.upper() and "eczm" not in body):
            # 키·트래픽 오류 메시지는 키 값이 들어 있지 않은 짧은 문장이라 그대로 남긴다.
            reason = re.search(r"<(?:\w+:)?(?:returnAuthMsg|errMsg|resultMsg)>([^<]+)<", body)
            _last.update(ok=False, detail=f"HTTP {response.status_code} {reason.group(1) if reason else body[:120]}")
            logger.warning("ecology WFS error (try %d): %s", attempt + 1, _last["detail"])
            if response.status_code < 500:
                break
            continue
        text = body
        via = "중계" if relay else "직접"
        break
    if text is None:
        return None
    _last.update(ok=True, detail=f"정상({via})")
    levels = [int(value) for value in _values(text, "eczm_grad") if value.isdigit()]
    result = {"grade": min(levels) if levels else None,  # 1등급이 가장 엄격
              "vegetation": sorted(set(_values(text, "vtn_evl_grad")) - {""}),
              "stand_age": sorted(set(_values(text, "frph_agcl_code")) - {""}),
              "features": len(levels)}
    if len(_cache) > 500:
        _cache.clear()
    _cache[cache_key] = result
    return result


def status():
    """마지막 호출 결과(키 값은 담지 않음) — /api/ecology/status 진단용."""
    return {"configured": configured(), **_last}
