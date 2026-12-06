"""토지이용계획(용도지역·지구) 판정 — VWorld 토지이용계획속성조회 결과를 매칭표로.

규칙은 ``landuse_rules.json`` (혜민 정리, 법령정리 36판 기준 매칭표 K01~K165)를 그대로 따른다.
화면 문구는 매칭표 D열 "사용자 화면 문구"(screen)만 쓰고, E열 개발자 메모(note)는 내보내지 않는다(36판).

1. 한 필지에 지역·지구 하나당 한 줄이 온다. 모든 줄을 판정한다.
2. 용도지역지구명(prposAreaDstrcCodeNm)에 키워드가 들어 있으면 그 판정. 여러 개가
   걸리면 가장 긴 키워드 하나만 (예: 습지주변관리지역 → K24, 관리지역 K60 아님).
3. 저촉여부(cnflcAt) 1 포함·2 저촉 → 판정 그대로, 3 접함 → INFO "경계에 접함".
4. 대표 판정은 가장 엄격한 것: BLOCK > COND > CONSULT > CHECK > INFO > PASS.
5. 매칭표에 없는 이름은 이름 그대로 CHECK. '무관' 데이터셋 이름과 메모가 "태양광 무관"인 키워드
   (K63·K64·K72~K75 등)는 대표 판정에서 빼고 숨긴다.
6. '계산용'은 판정이 아니라 면적 한도 계산용 값(PASS로 취급, 화면에는 표시).
"""

import json
import re
from functools import lru_cache
from pathlib import Path

RULES_FILE = Path(__file__).with_name("landuse_rules.json")
RANK = {"PASS": 0, "INFO": 1, "CHECK": 2, "CONSULT": 3, "COND": 4, "BLOCK": 5}
GRADES = ("BLOCK", "COND", "CONSULT", "CHECK", "INFO")
# 데이터셋 이름의 뒷부분이 이런 일반 명칭이면 키워드로 쓰지 않고 앞부분(법령 이름)을 쓴다.
GENERIC = {"용도지구", "용도구역", "용도지역", "기타용도지역지구", "기타용도지역", "기타용도지구", "용도권역",
           "구역", "개발구역", "사업구역", "사업지역"}
# 도시·군계획시설 도로(광로·대로·중로·소로 n류)는 시설 이름으로 온다 → K50 규칙.
ROAD = re.compile(r"^(광로|대로|중로|소로)\s*\d")
# 용도지역지구코드: UQS=교통시설(도로·철도…), UQT=공간시설(광장·공원…) — 도시·군계획시설 → K50
FACILITY_CODES = ("UQS", "UQT")
# PDF 항목 → 입지 판정 항목 번호
ITEM_OF = {"1": 1, "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7, "8": 8, "10": 10, "10-B": 10, "11": 11,
           "부록 A": 2, "부록 D": 2, "7, 10": 10}  # 36판: 전통사찰(K38)은 항목 2, 경지정리 농지(K134)는 입지 제외라 항목 10
MILITARY = ("군사", "비행안전", "대공방어")
# '무관' 데이터셋이 데이터셋 이름과 다른 구역 이름으로 보내는 것 (수도권정비권역 → 과밀억제권역 등)
HIDDEN_NAMES = {"과밀억제권역", "성장관리권역", "자연보전권역", "대기관리권역", "상대보호구역", "절대보호구역",
                "교육환경보호구역", "가축사육제한구역", "소음대책지역", "화재경계지구", "방화지구"}


def _plain(text):
    return re.sub(r"[\s·ㆍ]", "", text or "")


@lru_cache(maxsize=1)
def rules():
    """(keyword rules sorted longest first, hidden names) from the JSON."""
    spec = json.loads(RULES_FILE.read_text(encoding="utf-8"))
    by_code = {rule["code"]: rule for rule in spec["rules"]}
    keywords = [{**rule, "match": _plain(rule["keyword"]), "derived": False} for rule in spec["rules"]]
    known = {rule["match"] for rule in keywords}
    hidden = {_plain(name) for name in HIDDEN_NAMES}
    for dataset in spec["datasets"]:
        law, _, name = dataset["name"].partition("/")
        handling = (dataset["rule"] or "").strip()
        keyword = _plain(law if name in GENERIC or not name else name)
        if handling.startswith("무관"):
            hidden.add(_plain(name))
            continue
        grade = next((g for g in GRADES if handling.startswith(g) or f"같게 {g}" in handling), None)
        code = re.match(r"(K\d+)", handling)
        if grade is None and code and "같게" in handling and code[1] in by_code:
            grade = by_code[code[1]]["grade"]
        if grade is None or keyword in known or len(keyword) < 3:
            continue  # K-code rows are covered by the 매칭표 keywords; 기타(CHECK) is the default
        keywords.append({"code": code[1] if code else dataset["file"], "keyword": keyword, "grade": grade,
                         "note": f"{dataset['name']} 데이터셋: {handling}",
                         "screen": by_code[code[1]].get("screen", "") if code and code[1] in by_code else "", "pdf_item": by_code[code[1]]["pdf_item"]
                         if code and code[1] in by_code else None, "match": keyword, "derived": True})
        known.add(keyword)
    keywords.sort(key=lambda rule: len(rule["match"]), reverse=True)
    return keywords, hidden, spec["source"]


def match(name, code=None):
    """The 매칭표 rule for one zone name, or None (→ CHECK, rule 5)."""
    plain = _plain(name)
    keywords, _, _ = rules()
    found = next((rule for rule in keywords if rule["match"] and rule["match"] in plain), None)
    if found is None and (ROAD.match(name or "") or str(code or "").startswith(FACILITY_CODES)):
        found = next(rule for rule in keywords if rule["code"] == "K50")
    return found


def judge_row(row):
    """One getLandUseAttr row → judged zone, or None when hidden ('무관')."""
    name = (row.get("prposAreaDstrcCodeNm") or "").strip()
    if not name:
        return None
    _, hidden, _ = rules()
    rule = match(name, row.get("prposAreaDstrcCode"))
    if rule is None and _plain(name) in hidden:
        return None
    if rule is not None and ("태양광 무관" in (rule.get("note") or "") or (rule.get("screen") or "").startswith("(숨김")):
        return None  # 사용법 5: 태양광과 무관한 구역은 대표 판정에서 빼고 숨긴다
    contact = str(row.get("cnflcAt") or "").strip()
    relation = {"1": "포함", "2": "저촉", "3": "접함"}.get(contact, row.get("cnflcAtNm") or "")
    if rule is None:
        grade, code, note, pdf_item = "CHECK", None, "판정 목록에 없는 지역·지구 이름 — 토지이용계획확인서로 행위제한 확인", None
        screen = f"{name}: 판정 목록에 없는 지역·지구입니다. 토지이용계획확인서로 행위제한을 확인해야 합니다."
        if any(word in name for word in MILITARY):
            note, pdf_item = "군사 관련 구역 — 관할 부대 협의 필요 여부 확인(PDF 항목 3)", "3"
            screen = f"{name}: 군사 관련 구역입니다. 관할 부대와 협의가 필요한지 확인해야 합니다."
    else:
        grade, code, note, pdf_item = rule["grade"], rule["code"], rule["note"], rule["pdf_item"]
        screen = screen_text(rule.get("screen"), name)
        if code == "K43" and "핵심" in name:
            grade = "BLOCK"
        if code in ("K68", "K113") and re.search(r"제?1구역", name) and not re.search(r"제?1[0-9]구역", name):
            grade = "BLOCK"  # 비행안전구역 제1구역
        if code == "K93" and "군용통신" in name:
            grade = "BLOCK"  # 군용통신 제한보호구역(관할부대장 허가 시 예외)
        if code == "K109" and contact == "3":
            return None  # 영농여건불리농지 '접함'은 숨김(35판)
    calc = grade == "계산용"
    effective = "PASS" if calc else grade
    shown = "" if calc else screen
    if contact == "3" and not calc:
        # 36판: '접함'이면 문구 대신 "○○ 경계에 접해 있습니다(참고)."만
        effective, note = "INFO", f"경계에 접함 (포함·저촉이면 {grade})" + (f" · {note}" if note else "")
        shown = f"{name} 경계에 접해 있습니다(참고)."
    return {"name": name, "relation": relation, "grade": grade, "result": effective, "code": code,
            "note": note, "display_note": shown, "pdf_item": pdf_item, "item": ITEM_OF.get((pdf_item or "").split(",")[0].strip()),
            "pnu": row.get("pnu"), "updated": row.get("lastUpdtDt")}


_USER_TEXT = re.compile(r'사용자 화면[^"“]*["“]([^"”]+)["”]')
_DEV_MEMO = re.compile(r"K\d{2,3}|키워드|매칭|우선|계산용|숨김|시나리오표|묶어 부르는|같음|같게 처리|문구 사용|판정에 사용|계산에 사용|에만 사용|함께 표시|개발자")


def display_note(note):
    """매칭표 메모 중 화면에 보여도 되는 문장(매칭표 머리글: '개발자 메모 — 화면에 그대로 내보내지 말 것').

    '사용자 화면 문구: "…"'가 있으면 그 문장만, 매칭 규칙·코드 설명뿐인 메모는 숨기고, 나머지(허가 조건 요지)는 그대로.
    """
    if not note:
        return ""
    found = _USER_TEXT.search(note)
    if found:
        return found.group(1).strip()
    return "" if _DEV_MEMO.search(note) else note.strip()


def screen_text(screen, name):
    """매칭표 D열 → 화면 문장. '(숨김 …)'·'(카드에 따로 표시하지 않음 …)'은 빈 문자열, '(참고 — …)'는 참고 문장."""
    screen = (screen or "").strip()
    if not screen or screen.startswith(("(숨김", "(카드에")):
        return ""
    if screen.startswith("(참고"):
        detail = screen.strip("()").replace("참고 — ", "").strip()
        return f"{name}: {detail}입니다(참고)."
    return screen


def judge(rows):
    """All rows of every parcel → zones (deduplicated by name, strictest kept) and the overall grade."""
    zones = {}
    for row in rows:
        zone = judge_row(row)
        if zone is None:
            continue
        key = zone["name"]
        if key not in zones or RANK[zone["result"]] > RANK[zones[key]["result"]]:
            zones[key] = {**zone, "pnus": sorted({*(zones.get(key, {}).get("pnus") or []), zone["pnu"]} - {None})}
        else:
            zones[key]["pnus"] = sorted({*zones[key]["pnus"], zone["pnu"]} - {None})
    ordered = sorted(zones.values(), key=lambda zone: (-RANK[zone["result"]], zone["name"]))
    overall = ordered[0]["result"] if ordered else "PASS"
    return {"zones": ordered, "overall": overall, "source": rules()[2]}


def for_item(judged, number):
    """Zones that decide one siting item (by the 매칭표 'PDF 항목')."""
    return [zone for zone in judged["zones"] if zone["item"] == number and zone["result"] != "PASS"]
