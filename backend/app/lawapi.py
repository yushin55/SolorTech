"""국가법령정보 공동활용 OPEN API (open.law.go.kr) — 조문 원문 조회.

The OC key (env LAW_API_OC) only works from the server IPs/domain registered
with the key, so calls stay on the server. Any failure returns the public
law.go.kr link alone; the siting review never depends on this lookup.
"""

import os
import re
import threading
from collections import OrderedDict

import httpx

SEARCH_URL = "https://www.law.go.kr/DRF/lawSearch.do"
SERVICE_URL = "https://www.law.go.kr/DRF/lawService.do"
PUBLIC_URL = "https://www.law.go.kr/법령/{law}/{article}"
LAW_URL = "https://www.law.go.kr/법령/{law}"
SITE = "https://www.law.go.kr"


def table_code(article):
    """'별표1의2' → ('0001', '02'), else None."""
    match = re.fullmatch(r"별표(\d+)(?:의(\d+))?", article.replace(" ", ""))
    return (f"{int(match[1]):04d}", f"{int(match[2] or 0):02d}") if match else None


def public_url(law_name, article_no):
    """law.go.kr page that opens. 한글주소 has no form for 별표 (it answers
    '해당 한글주소명을 찾을 수 없습니다'), so those go to the law's own page,
    where the table is under the 별표·서식 tab."""
    if table_code(article_no):
        return LAW_URL.format(law=law_name)
    return PUBLIC_URL.format(law=law_name, article=article_no)
_cache = OrderedDict()
_lock = threading.Lock()


def jo_code(article):
    """'제27조의3' → '002703' (조 4자리 + 가지 2자리), else None."""
    match = re.fullmatch(r"제(\d+)조(?:의(\d+))?", article.replace(" ", ""))
    return f"{int(match[1]):04d}{int(match[2] or 0):02d}" if match else None


def _texts(node):
    """Every article/paragraph/item text inside a lawService JSON node, in order."""
    if isinstance(node, dict):
        for key in ("조문내용", "항내용", "호내용", "목내용"):
            value = node.get(key)
            if isinstance(value, str) and value.strip():
                yield value.strip()
            elif isinstance(value, list):
                for part in value:
                    if isinstance(part, str) and part.strip():
                        yield part.strip()
                    elif isinstance(part, list):
                        yield from (p.strip() for p in part if isinstance(p, str) and p.strip())
        for key, value in node.items():
            if key not in ("조문내용", "항내용", "호내용", "목내용") and isinstance(value, (dict, list)):
                yield from _texts(value)
    elif isinstance(node, list):
        for value in node:
            yield from _texts(value)


def _units(node, key):
    """Every dict under ``key`` (a dict or a list of dicts) anywhere in the JSON."""
    if isinstance(node, dict):
        for name, value in node.items():
            if name == key:
                yield from (value if isinstance(value, list) else [value])
            else:
                yield from _units(value, key)
    elif isinstance(node, list):
        for value in node:
            yield from _units(value, key)


def _flat(value):
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "\n".join(filter(None, (_flat(part) for part in value)))
    return ""


def _table(payload, number, branch):
    """(title, text, pdf link) of 별표 number/branch in a lawService JSON, or None."""
    for unit in _units(payload, "별표단위"):
        if not isinstance(unit, dict) or unit.get("별표구분", "별표") not in ("별표", None):
            continue
        if str(unit.get("별표번호", "")).zfill(4) != number or str(unit.get("별표가지번호", "00")).zfill(2) != branch:
            continue
        link = unit.get("별표서식PDF파일링크") or unit.get("별표서식파일링크") or ""
        if isinstance(link, str) and link.startswith("/"):
            link = SITE + link
        return _flat(unit.get("별표제목")), _flat(unit.get("별표내용")), link or None
    return None


def article(law_name, article_no):
    """{"law", "article", "url", "text"?, "error"?} for one article of a current law."""
    url = public_url(law_name, article_no)
    result = {"law": law_name, "article": article_no, "url": url}
    table = table_code(article_no)
    key = (law_name, article_no)
    with _lock:
        if key in _cache:
            return dict(_cache[key])
    oc = os.getenv("LAW_API_OC", "").strip()
    jo = jo_code(article_no)
    if not oc:
        return {**result, "error": "법령 API 인증키(LAW_API_OC) 미설정"}
    if not jo and not table:
        return {**result, "error": "부칙은 원문 링크로 확인하세요."}
    try:
        with httpx.Client(timeout=10) as client:
            found = client.get(SEARCH_URL, params={"OC": oc, "target": "law", "type": "JSON", "query": law_name})
            found.raise_for_status()
            payload = found.json()
            laws = ((payload.get("LawSearch") or {}).get("law") or []) if isinstance(payload, dict) else []
            laws = laws if isinstance(laws, list) else [laws]
            plain = re.sub(r"[\sㆍ·]", "", law_name)
            match = next((row for row in laws if re.sub(r"[\sㆍ·]", "", row.get("법령명한글", "")) == plain), None)
            if match is None:
                # Unregistered IP/domain or a wrong key comes back as a short message, not a list.
                raise ValueError(f"법령을 찾지 못했습니다 (응답: {found.text[:160]})")
            params = {"OC": oc, "target": "law", "type": "JSON", "MST": match.get("법령일련번호")}
            body = client.get(SERVICE_URL, params=params if table else {**params, "JO": jo})
            body.raise_for_status()
            if table:
                found_table = _table(body.json(), *table)
                if found_table is None:
                    raise ValueError(f"{article_no}를 찾지 못했습니다.")
                title, text, pdf = found_table
                if pdf:
                    result["pdf_url"] = pdf
                text = "\n".join(part for part in (title, text) if part)
            else:
                text = "\n".join(dict.fromkeys(_texts(body.json())))
            if not text:
                raise ValueError("조문 내용이 비어 있습니다.")
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as error:
        return {**result, "error": f"원문 조회 실패 · {error}"}
    result.update(text=text[:4000], source="국가법령정보 공동활용 OPEN API")
    with _lock:
        _cache[key] = result
        while len(_cache) > 256:
            _cache.popitem(last=False)
    return dict(result)


IP_ECHO_URL = "https://api.ipify.org"


def status():
    """Server's current outbound IP and whether the law API accepts it.

    Render's free tier sends from shared /24 ranges that the law API form cannot
    take, so the single address in use must be registered (and re-registered if
    it changes after a redeploy). Article lookups fall back to links meanwhile.
    """
    result = {"configured": bool(os.getenv("LAW_API_OC", "").strip())}
    try:
        result["outbound_ip"] = httpx.get(IP_ECHO_URL, timeout=8).text.strip()
    except httpx.HTTPError as error:
        result["outbound_ip"] = None
        result["ip_error"] = str(error)
    probe = article("전기사업법", "제7조")
    with _lock:
        _cache.pop(("전기사업법", "제7조"), None)
    result["law_api_ok"] = "text" in probe
    if "error" in probe:
        result["law_api_error"] = probe["error"]
    return result
