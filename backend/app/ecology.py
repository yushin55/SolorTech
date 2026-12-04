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
TIMEOUT = 10
_to_5186 = Transformer.from_crs("EPSG:4326", "EPSG:5186", always_xy=True).transform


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
    try:
        response = httpx.get(URL, params=params, timeout=TIMEOUT)
        response.raise_for_status()
    except httpx.HTTPError as error:
        logger.warning("ecology WFS failed: %s", error)
        return None
    text = response.text
    if "SERVICE_KEY" in text.upper() and "ERROR" in text.upper():
        logger.warning("ecology WFS key error: %s", text[:200])
        return None
    levels = [int(value) for value in _values(text, "eczm_grad") if value.isdigit()]
    return {"grade": min(levels) if levels else None,  # 1등급이 가장 엄격
            "vegetation": sorted(set(_values(text, "vtn_evl_grad")) - {""}),
            "stand_age": sorted(set(_values(text, "frph_agcl_code")) - {""}),
            "features": len(levels)}
