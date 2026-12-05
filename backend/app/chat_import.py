"""Map a table row to a project candidate and a validated design alternative."""
import hashlib
import io
import json
import math
import re
import unicodedata
from pathlib import Path
from itertools import chain
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import Field, ValidationError

from .engine import guideline, siting
from .engine.analysis import capacity_plan
from .legacy_data import readable
from .schemas import CandidateCreate, DesignCreate, StrictModel, defaults
from .solartech import angle
from .validation import MAX_BYTES, read_csv


# First alias is the user-facing label. Accept the identifiers from exported
# records as well as the Korean SolarTech workbook and common CSV headings.
HEADINGS = {
    "name": ("후보지명", "후보지", "부지명", "발전소명", "통합 발전소명", "site_name", "plant_name", "candidate_name"),
    "address": ("주소", "발전소 주소", "소재지"),
    "latitude": ("위도", "lat"), "longitude": ("경도", "lon", "lng"),
    "site_type": ("설치장소 유형", "후보지 유형", "부지유형", "설치유형", "유형"),
    "design_name": ("설계명", "설계안", "대안명"),
    "target_capacity_kw": ("설비용량(kW)", "전체 설치 용량 (kW)", "설치용량(kW)", "설치용량", "설비용량", "목표용량", "목표용량(kW)", "capacity_kw"),
    "module_power_w": ("모듈 출력용량 (W)", "모듈출력", "모듈출력(W)", "모듈정격출력(W)"),
    "module_count": ("모듈 수", "모듈 수량"), "module_model": ("모듈 모델", "모듈 모델명"),
    "site_area_m2": ("부지면적(㎡)", "부지면적", "설비 면적", "면적(m2)"),
    "tilt": ("경사각", "설치각 (˚)", "설치각", "경사각(°)", "tilt_deg"),
    "azimuth": ("방위각", "모듈 방향", "방위각(°)", "azimuth_deg"),
    "shading_loss_pct": ("음영손실(%)", "음영손실률"),
    "fixed_price": ("판매단가(원/kWh)", "판매단가"), "discount_pct": ("할인율(%)", "할인율"),
    "years": ("사업기간(년)", "사업기간"),
}
SITE_TYPES = {"land": "지상", "building": "건축물", "floating": "수상", "plant": "정수장", "basin": "침전지"}
SITE_ALIASES = {**{v: k for k, v in SITE_TYPES.items()}, **{k: k for k in SITE_TYPES},
                "육상": "land", "옥상": "building", "지붕": "building", "건물": "building", "rooftop": "building",
                "정수장부지": "plant", "침전지상부": "basin"}
SITE_FIELDS = {"name", "address", "latitude", "longitude", "site_type"}
TEXT_FIELDS = {"name", "address", "design_name", "module_model"}


def normalized(value):
    return re.sub(r"[\s_()]", "", unicodedata.normalize("NFKC", str(value)).casefold())


ALIASES = {normalized(label): key for key, names in HEADINGS.items() for label in (key, *names)}


def collect_rows(headers, rows, sheet, found):
    # Single-site specification sheets are often vertical (항목 / 값).
    if len(headers) == 2:
        rows = iter(rows)
        first = next(rows, ())
        titled = normalized(headers[0]) in {"항목", "구분", "field", "parameter"} and normalized(headers[1]) in {"값", "입력값", "value"}
        untitled = (normalized(headers[0]) in ALIASES and normalized(headers[1]) not in ALIASES
                    and first and normalized(first[0]) in ALIASES)
        rows = chain([first], rows) if first else rows
        if titled or untitled:
            cells = [r for r in chain([] if titled else [headers], rows) if len(r) >= 2 and normalized(r[0]) in ALIASES]
            headers = [r[0] for r in cells]
            rows = ([r[1] for r in cells],)
    columns = [(i, ALIASES[normalized(h)]) for i, h in enumerate(headers) if normalized(h) in ALIASES]
    if any(normalized(h) == normalized("설치장소 유형") for h in headers):
        # SolarTech has both site type and a separate installation method column.
        columns = [(i, key) for i, key in columns if normalized(headers[i]) != "설치유형"]
    if not columns:
        return
    if not any(key == "name" for _, key in columns):
        # A metering export can contain the same equipment for several plants.
        # Keep identifiers separate when turning that metadata into alternatives.
        columns += [(i, "name") for i, h in enumerate(headers) if normalized(h) in {"plantid", "발전소id"}][:1]
    if len(set(key for _, key in columns)) != len(columns):
        raise ValueError("같은 설계 항목을 나타내는 열이 두 개 있습니다. 사용할 열 하나만 남겨 주세요.")
    for line, row in enumerate(rows, 2):
        values = {key: str(row[i]).strip() for i, key in columns
                  if i < len(row) and row[i] is not None and str(row[i]).strip()}
        if not values:
            continue
        signature = tuple(sorted(values.items()))
        if signature not in found:
            found[signature] = {"location": f"{sheet} · {line}행", "values": values}
        if len(found) > 2000:
            raise ValueError("후보지·설계 조합이 2,000개를 넘습니다. 적용할 행을 별도 파일로 저장하세요.")


def preview(filename, content):
    if not content or len(content) > MAX_BYTES:
        raise ValueError("파일은 비어 있지 않은 5 MB 이하의 CSV 또는 XLSX여야 합니다.")
    found = {}
    ext = Path(filename).suffix.casefold()
    if ext == ".csv":
        headers, rows, _ = read_csv(content)
        collect_rows(headers, (tuple(row.values()) for row in rows), "CSV", found)
        keys = {normalized(h) for h in headers}
        is_meter = (keys & {"timestamp", "측정시각", "계측시각", "측정일시", "일시"}
                    and keys & {"value", "생산량", "전력량", "계량값", "발전량", "발전량kwh"})
        if is_meter or not found:
            result = {"kind": "measurement", "headers": headers, "row_count": len(rows)}
            if found:
                result["rows"] = list(found.values())
            return result
    elif ext == ".xlsx":
        try:
            with ZipFile(io.BytesIO(content)) as archive:
                if sum(item.file_size for item in archive.infolist()) > 50 * 1024 * 1024:
                    raise ValueError("압축 해제한 엑셀의 크기가 50 MB를 넘습니다. 검토할 시트만 저장하세요.")
            workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True, keep_links=False)
            try:
                for sheet in workbook.worksheets:
                    if (sheet.max_row or 0) > 100001 or (sheet.max_column or 0) > 300:
                        raise ValueError("엑셀 시트는 최대 100,000개 자료 행, 300열까지 읽을 수 있습니다.")
                    rows = sheet.iter_rows(values_only=True)
                    collect_rows(next(rows, ()), rows, sheet.title, found)
            finally:
                workbook.close()
        except (BadZipFile, InvalidFileException, KeyError, OSError, SyntaxError) as error:
            raise ValueError("엑셀 파일을 읽을 수 없습니다. XLSX 형식으로 다시 저장하세요.") from error
        if not found:
            raise ValueError("첫 행에 후보지명·위도·경도 또는 설비용량·경사각 같은 열 이름이 필요합니다.")
    else:
        raise ValueError("후보지·설계 파일은 CSV 또는 XLSX로 첨부하세요.")
    return {"kind": "sites", "rows": list(found.values())}


class ApplyRow(StrictModel):
    filename: str = Field(min_length=1, max_length=255)
    values: dict[str, str] = Field(min_length=1, max_length=len(HEADINGS))
    candidate_id: str = Field(default="", max_length=100)
    design_id: str = Field(default="", max_length=100)
    chosen_id: str = Field(default="", max_length=100)


def field_question(key, message=None, choices=None):
    label = HEADINGS[key][0] if key in HEADINGS else "후보지"
    return {"key": key, "label": label, "message": message or f"{label}을 입력하세요.",
            "choices": choices or []}


def parse_cell(key, raw):
    if key in TEXT_FIELDS:
        if len(raw) > 120:
            raise ValueError("120자 이내로 입력하세요.")
        return raw
    if key == "site_type":
        value = SITE_ALIASES.get(normalized(raw))
        if not value:
            raise ValueError("설치장소 유형을 선택하세요.")
        return value
    if key == "tilt":
        value = angle(raw)
        if value is not None:
            return value
    if key == "azimuth":
        directions = {"동": 90, "남동": 135, "남": 180, "남서": 225, "서": 270}
        if raw.removesuffix("향") in directions:
            return directions[raw.removesuffix("향")]
    units = {"target_capacity_kw": "kw", "module_power_w": "w", "tilt": "°", "azimuth": "°",
             "site_area_m2": "m2", "module_count": "장", "discount_pct": "%", "shading_loss_pct": "%",
             "years": "년", "fixed_price": "원/kwh"}
    token = unicodedata.normalize("NFKC", raw).casefold().strip()
    if key in units:
        token = token.removesuffix(units[key]).strip()
    if not re.fullmatch(r"[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?", token):
        raise ValueError("열에 표시된 단위로 숫자 하나를 입력하세요.")
    number = float(token.replace(",", ""))
    if not math.isfinite(number):
        raise ValueError("유한한 숫자를 입력하세요.")
    if key in {"module_count", "years"}:
        if not number.is_integer():
            raise ValueError("정수로 입력하세요.")
        return int(number)
    return number


def clarification(fields):
    for field in fields:
        if field["key"] == "site_type":
            field["choices"] = list(SITE_TYPES.items())
    return {"kind": "questions", "fields": fields}


def prepare(repo, project_id, payload):
    """Return a clarification or validated inputs. No writes during resolution."""
    values, issues = {}, []
    for key, raw in payload.values.items():
        if key not in HEADINGS:
            raise ValueError("지원하지 않는 열입니다.")
        if raw.strip():
            try:
                values[key] = parse_cell(key, raw.strip())
            except ValueError as exc:
                issues.append(field_question(key, str(exc)))
    for key, low, high in (("latitude", 33, 39), ("longitude", 124, 132)):
        if key in values and not low <= values[key] <= high:
            issues.append(field_question(key, f"{low}~{high} 범위의 국내 좌표를 입력하세요."))
    if issues:
        return clarification(issues)
    if not values:
        raise ValueError("적용할 후보지 또는 설계 값이 없습니다.")
    if not values.get("name") and (("latitude" in values) != ("longitude" in values)):
        return clarification([field_question("longitude" if "latitude" in values else "latitude")])

    sites = [readable("candidates", c) for c in repo.list("candidates") if c["project_id"] == project_id]
    has_identity = any(k in values for k in ("name", "latitude", "longitude", "address"))
    matches = [c for c in sites if has_identity and
               all(k not in values or abs(c[k] - values[k]) < 0.00001 for k in ("latitude", "longitude")) and
               ("name" not in values or normalized(c["name"]) == normalized(values["name"])) and
               ("site_type" not in values or c["site_type"] == values["site_type"]) and
               ("address" not in values or "name" in values or "latitude" in values or c.get("file_address") == values["address"])]
    if not has_identity:
        if payload.candidate_id and not any(c["id"] == payload.candidate_id for c in sites):
            raise ValueError("파일을 첨부할 때 선택한 후보지를 찾을 수 없습니다. 대상 후보지를 다시 선택하세요.")
        matches = [c for c in sites if c["id"] == payload.candidate_id
                   and ("site_type" not in values or c["site_type"] == values["site_type"])]
        if not matches:
            matches = [c for c in sites if "site_type" not in values or c["site_type"] == values["site_type"]]
    if payload.chosen_id:
        matches = [c for c in matches if c["id"] == payload.chosen_id]
        if not matches:
            raise ValueError("선택한 후보지를 현재 프로젝트에서 다시 확인하세요.")
    if len(matches) > 1:
        choices = [(c["id"], f"{c['name']} ({c['latitude']}, {c['longitude']})") for c in matches]
        return clarification([field_question("chosen_id", "어느 후보지에 적용할까요?", choices)])
    existing = matches[0] if matches else None
    if existing:
        candidate = existing
    else:
        missing = [field_question(k) for k in ("latitude", "longitude", "site_type") if k not in values]
        if missing:
            return clarification(missing)
        candidate = CandidateCreate(name=values.get("name") or values.get("address") or Path(payload.filename).stem[:120] or "파일 후보지",
                                    latitude=values["latitude"], longitude=values["longitude"], site_type=values["site_type"],
                                    source=f"챗봇 첨부 · {payload.filename}").model_dump()
        if values.get("address"):
            candidate["file_address"] = values["address"]

    alternatives = [readable("designs", d) for d in repo.list("designs")
                    if existing and d["project_id"] == project_id and d["candidate_id"] == existing["id"]]
    base = next((d for d in alternatives if d["id"] == payload.design_id), None)
    key = hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    already = next((d for d in alternatives if d.get("chat_row_key") == key), None)
    if not already and not (values.keys() - SITE_FIELDS):
        already = base or next(iter(alternatives), None)
    if already:
        return {"kind": "selected", "candidate": candidate, "design": already}

    settings = defaults(candidate["site_type"])
    if base:
        for group in settings:
            settings[group].update(base[group])
    eq = settings["equipment"]
    for field, value in values.items():
        if field in eq:
            eq[field] = value
        elif field in settings["finance"]:
            settings["finance"][field] = value
    if "fixed_price" in values:
        settings["finance"]["sale_mode"] = "fixed"
    if "tilt" in values:
        eq["tilt_mode"] = "manual"
    if "module_power_w" in values or "module_model" in values:
        eq.update(module_preset="custom", module_model=values.get("module_model") or f"파일 입력 {eq['module_power_w']:g} W",
                  module_manufacturer="", module_source="챗봇 첨부 · 미입력 제원은 설계 초기값")
        if "module_power_w" in values:
            eq["module_price"] = eq["module_power_w"] * (500 if candidate["site_type"] == "floating" else 480)
    for field, mode in (("target_capacity_kw", "capacity"), ("module_count", "count"), ("site_area_m2", "site_area")):
        if field in values:
            eq["capacity_mode"] = mode
            break
    try:
        design = DesignCreate(name=values.get("design_name") or f"{Path(payload.filename).stem[:106]} · 파일 설계",
                              candidate_id=candidate.get("id", "pending"), **settings).model_dump()
    except ValidationError as exc:
        return clarification([field_question(str(e["loc"][-1]), e["msg"]) for e in exc.errors()])
    if eq["capacity_mode"] != "area":
        factors = guideline.site_factors(candidate["latitude"], candidate["longitude"])
        resolved, pitch, _ = siting.resolve(candidate, eq, factors)
        try:
            capacity_plan(resolved, pitch)
        except ValueError as exc:
            field = {"capacity": "target_capacity_kw", "site_area": "site_area_m2", "count": "module_count"}[eq["capacity_mode"]]
            return clarification([field_question(field, str(exc))])
    return {"kind": "new", "candidate": candidate, "design": design, "key": key, "new_site": not existing}
