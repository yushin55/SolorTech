"""Six-step review following the guideline tool (부록 2.1), on real records.

① 설치대상지 선정 → ② 부지면적·기자재 → ③ 설치용량·연간발전량 → ④ 개략공사비
→ ⑤ 예상수익 → ⑥ 재무성 분석·에너지 대체효과. Step ③ runs pvlib on multi-year
reanalysis weather and, when a calibration exists, corrects it with the model
validated on K-water operating records.
"""

import logging
import math

import pvlib

from .. import calibration, energy_cache, kma, stations, team_model, team_v8, weather
from . import catalog, guideline, siting
from .common import ENGINE_VERSION, integer, number
from .energy import long_term_energy, orientation_poa
from .finance import calculate_finance
from .geometry import calculate_layout, connection_distance

log = logging.getLogger(__name__)


def _layout(candidate, equipment, pitch):
    """Area, guideline maximum and conceptual placement of array units."""
    rows = integer(equipment, "array_rows", default=1, minimum=1, maximum=6)
    width = number(equipment, "module_width_m", minimum=.05, maximum=10)
    if candidate.get("geometry") is None:
        return None, None
    probe = calculate_layout(candidate, {"module_count": 0, "module_width_m": width,
                                         "module_height_m": pitch["plan_depth_m"],
                                         "row_spacing_m": pitch["gap_m"], "azimuth": equipment["azimuth"]})
    maximum = math.floor(probe["usable_area_m2"] / (pitch["pitch_m"] * width)) * rows
    return probe, maximum


def _place(candidate, equipment, pitch, module_count):
    rows = integer(equipment, "array_rows", default=1, minimum=1, maximum=6)
    layout = calculate_layout(candidate, {
        "module_count": math.ceil(module_count / rows),
        "module_width_m": number(equipment, "module_width_m", minimum=.05, maximum=10),
        "module_height_m": pitch["plan_depth_m"], "row_spacing_m": pitch["gap_m"],
        "azimuth": equipment["azimuth"]})
    layout["module_count"] = min(module_count, layout["module_count"] * rows)
    layout["requested_count"] = module_count
    layout["warnings"] = [warning for warning in layout["warnings"] if "요청" not in warning]
    if layout["module_count"] < module_count:
        layout["warnings"].append(f"가이드라인 이격거리로 {module_count:,}장 중 {layout['module_count']:,}장만 배치됩니다. "
                                  "발전량·비용은 입력 수량 기준이므로 수량 또는 경계를 조정하세요.")
    layout["array_rows"] = rows
    return layout


CAPACITY_MODE_LABELS = {"site_area": "부지 면적 입력", "capacity": "총 설비용량 입력",
                        "count": "모듈 수량 직접 입력", "area": "후보지 경계 면적 × 이용률"}


def capacity_plan(equipment, pitch, maximum=None):
    """Module count requested by the chosen input method, with the assumptions used.

    * site_area: 부지 면적 × (1 − 여유 면적 비율) ÷ 모듈 1장당 점유면적.
      점유면적 = 모듈 폭 × 어레이 행 피치 ÷ 어레이 단수(표 3-22 이격거리 포함).
    * capacity: 목표 총 설비용량 ÷ 모듈 정격출력 (올림).
    """
    mode = equipment.get("capacity_mode", "count")
    power = number(equipment, "module_power_w", minimum=1, maximum=2000)
    width = number(equipment, "module_width_m", minimum=.05, maximum=10)
    rows = integer(equipment, "array_rows", default=1, minimum=1, maximum=6)
    footprint = pitch["pitch_m"] * width / rows
    plan = {"mode": mode, "mode_label": CAPACITY_MODE_LABELS.get(mode, mode), "module_power_w": power,
            "module_footprint_m2": footprint, "module_area_m2": width * number(equipment, "module_height_m"),
            "row_pitch_m": pitch["pitch_m"], "row_gap_m": pitch["gap_m"], "pitch_basis": pitch.get("basis"),
            "array_rows": rows}
    if mode == "site_area":
        area = number(equipment, "site_area_m2", minimum=0)
        reserve = number(equipment, "reserve_pct", default=20, minimum=0, maximum=99.9)
        usable = area * (1 - reserve / 100)
        requested = math.floor(usable / (pitch["pitch_m"] * width)) * rows
        if requested < 1:
            raise ValueError(f"부지 면적 {area:,.0f} m²에서는 여유 면적을 빼면 모듈을 1장도 배치할 수 없습니다. "
                             "면적을 늘리거나 여유 면적 비율을 줄이세요.")
        plan.update(site_area_m2=area, reserve_pct=reserve, usable_area_m2=usable,
                    ground_coverage_pct=requested * plan["module_area_m2"] / area * 100)
    elif mode == "capacity":
        target = number(equipment, "target_capacity_kw", minimum=0)
        requested = math.ceil(target * 1000 / power - 1e-9)
        plan.update(target_capacity_kw=target)
    elif mode == "area":
        if maximum is None:
            raise ValueError("후보지 경계가 없으면 경계 면적 기준 용량을 계산할 수 없습니다. "
                             "부지 면적 입력 방식이나 총 설비용량 입력 방식을 쓰세요.")
        requested = math.floor(maximum * number(equipment, "area_use_pct", minimum=0, maximum=100) / 100)
    else:
        requested = integer(equipment, "module_count", minimum=1, maximum=200000)
    if requested > 200000:
        raise ValueError(f"계산된 모듈 수({requested:,}장)가 한도 200,000장을 넘습니다. 면적이나 용량을 줄이세요.")
    plan.update(requested_modules=requested, requested_dc_kw=requested * power / 1000)
    return plan


COST_CATEGORY = {"module": "설비(모듈)", "inverter": "설비(인버터)", "junction": "설비(접속반)",
                 "float": "부유체", "mooring": "계류장치", "structure": "구조물",
                 "electrical": "전기공사·자재", "cable": "케이블", "civil": "시공(토목)",
                 "design": "설계·인허가", "grid": "계통연계"}


def _apply_quotes(equipment, costs, inverter):
    """Quoted unit prices from step ④ replace guideline / converted catalog prices."""
    module_quote = number(costs, "module_unit_price", default=0, minimum=0)
    if module_quote:
        equipment["module_price"] = module_quote
    equipment["module_price_source"] = (
        "사용자 견적" if module_quote else
        catalog.MODULES[equipment["module_preset"]]["price_basis"] if equipment.get("module_preset") in catalog.MODULES else
        equipment.get("module_price_source", "사용자 입력"))
    inverter_quote = number(costs, "inverter_unit_price", default=0, minimum=0)
    if inverter.get("model_id") and inverter_quote:
        inverter["units"][0]["unit_cost"] = inverter_quote
        inverter["cost"] = inverter_quote * inverter["unit_count"]
    inverter["price_source"] = (
        "사용자 견적" if inverter.get("model_id") and inverter_quote else
        "카탈로그 · 표 3-12 kW당 단가 환산 (견적 가정)" if inverter.get("model_id") else "가이드라인 표 3-12")


def _costs(equipment, costs, dc_kw, inverter, distance, floating):
    items = [
        ("module", "태양광 모듈", equipment["module_count"] * number(equipment, "module_price", minimum=0),
         f"{equipment['module_count']:,}장 × {number(equipment, 'module_price', minimum=0):,.0f}원",
         equipment.get("module_price_source", "가이드라인 표 3-9")),
        ("inverter", "인버터", inverter["cost"],
         " + ".join(f"{unit.get('model', '')} {unit['kw']} kW × {unit['count']}대".strip() for unit in inverter["units"]), inverter.get("price_source", "가이드라인 표 3-12")),
    ]
    junction = number(costs, "junction_box_unit", default=0, minimum=0)
    if junction:
        items.append(("junction", "접속반", inverter["junction_box_count"] * junction,
                      f"{inverter['junction_box_count']}면 × {junction:,.0f}원", "표 3-14 수량 · 사용자 단가"))
    if floating:
        items += [("float", "부유체", dc_kw * number(costs, "float_per_kw", minimum=0), "DC kW × 단가", "사용자 견적 가정"),
                  ("mooring", "계류장치", dc_kw * number(costs, "mooring_per_kw", minimum=0), "DC kW × 단가", "사용자 견적 가정")]
    structure = number(costs, "structure_per_kw", default=0, minimum=0)
    if structure:
        items.append(("structure", "구조물(지상·건축물·침전지)", dc_kw * structure, "DC kW × 단가", "사용자 견적 가정"))
    items += [
        ("electrical", "전기공사·기타 자재", dc_kw * number(costs, "electrical_per_kw", minimum=0), "DC kW × 단가", "사용자 견적 가정"),
        ("cable", "수중·연계 케이블" if floating else "연계 케이블", distance * number(costs, "cable_per_m", minimum=0), f"{distance:,.0f} m × 단가", "한전 접속점 연계거리 (부록 2.5)"),
        ("civil", "토목공사", number(costs, "civil", minimum=0), "총액", "사용자 견적 가정"),
        ("design", "설계·인허가", number(costs, "design_permitting", minimum=0), "총액", "사용자 견적 가정"),
        ("grid", "계통연계(한전 공사비)", number(costs, "grid_connection", minimum=0), "총액", "사용자 견적 가정"),
    ]
    rows = [{"key": key, "label": label, "category": COST_CATEGORY.get(key, label), "amount": float(amount),
             "basis": basis, "source": source} for key, label, amount, basis, source in items]
    return rows, sum(row["amount"] for row in rows)


def design_strings(plan, equipment):
    """표 3-13 strings for the plan: a target capacity rounds up to whole series units, an area rounds down."""
    strings = guideline.string_design(plan["requested_modules"], equipment)
    if plan["mode"] == "capacity" and strings["modules_used"] < plan["requested_modules"]:
        series = strings["series"]
        rounded = math.ceil(plan["requested_modules"] / series) * series
        strings = guideline.string_design(rounded, equipment)
        strings["warnings"] = [w for w in strings["warnings"] if not w.startswith("직렬")]
        strings["warnings"].append(f"목표 용량을 채우도록 직렬 {series}장 단위로 올려 모듈 {rounded:,}장으로 계산했습니다.")
    return strings


def run_analysis(snapshot):
    """Calculate solely from the immutable snapshot supplied by the API."""
    candidate = snapshot["candidate"]
    design = snapshot["design"]
    costs, finance = design["costs"], design["finance"]
    latitude, longitude = candidate["latitude"], candidate["longitude"]
    floating = candidate.get("site_type", "floating") == "floating"
    warnings = []

    asset_source = candidate.get("solartech_source")
    if asset_source:
        asset = asset_source["asset"]
        warnings.append(f"SolarTech 제원 출처: {asset_source['file']} · {asset['source_sheet']} {asset['source_row']}행. "
                        "원본에 모듈 치수·전기특성·가격과 인버터 효율이 없어 해당 입력값은 별도 확인이 필요합니다. "
                        "인버터 원본 제원은 참조용이며 계산에는 선택한 인버터 모델을 사용합니다.")
        if asset.get("capacity_mismatch"):
            warnings.append(f"원본 전체 용량 {asset['capacity_kw']:g} kW와 모듈 합산 용량 "
                            f"{asset['calculated_module_capacity_kw']:g} kW가 다릅니다. 확인 입력한 목표 용량으로 계산합니다.")

    # ① 설치대상지 선정
    factors = guideline.site_factors(latitude, longitude)
    equipment, pitch, site_warnings = siting.resolve(candidate, design["equipment"], factors)
    warnings += site_warnings
    module_spec = catalog.MODULES.get(equipment.get("module_preset"))
    if module_spec:
        if module_spec.get("missing_electrical"):
            warnings.append(equipment["electrical_source"])
        warnings += module_spec.get("warnings", [])
        if floating and module_spec.get("floating") == "unsuitable":
            warnings.append(f"{module_spec['series']}는 수상용이 아닌 일반(지상·지붕)용 모듈입니다. {module_spec.get('floating_note', '')}".strip())
        elif floating and module_spec.get("floating") == "unconfirmed":
            warnings.append(f"{module_spec['series']} 수상 적용성: {module_spec.get('floating_note', '제조사 확인 필요')}")
    equipment["albedo"] = .06 if floating else .2

    # ② 부지면적·기자재 → 설치 용량
    probe, maximum = _layout(candidate, equipment, pitch)
    plan = capacity_plan(equipment, pitch, maximum)
    requested = plan["requested_modules"]
    strings = design_strings(plan, equipment)
    equipment["module_count"] = strings["modules_used"]
    dc_kw = equipment["module_count"] * equipment["module_power_w"] / 1000
    inverter = guideline.inverter_design(dc_kw, equipment.get("inverter_configuration", "auto"),
                                         equipment.get("inverter_model"), strings["parallel"])
    equipment["ac_capacity_kw"] = inverter["ac_capacity_kw"]
    if inverter["ac_capacity_kw"] and dc_kw / inverter["ac_capacity_kw"] < .5:
        warnings.append(f"인버터 용량(AC {inverter['ac_capacity_kw']:,.0f} kW)이 모듈 용량(DC {dc_kw:,.1f} kW)보다 매우 큽니다. "
                        "가이드라인 표 3-12의 최소 단위(100 kW) 때문이며, 소규모 설비는 실제 견적의 인버터 단가로 "
                        "공사비를 바꿔 넣어야 사업성이 왜곡되지 않습니다.")
    _apply_quotes(equipment, costs, inverter)
    purpose = equipment.get("purpose", "sale")
    grid = guideline.grid_connection(dc_kw, purpose)
    layout = _place(candidate, equipment, pitch, equipment["module_count"]) if probe else None
    if layout is None and plan["mode"] not in ("site_area", "capacity"):
        warnings.append("후보지 경계가 없어 지도 배치 검토를 생략했습니다(기존 발전소 재현 검토).")
    warnings += strings["warnings"] + inverter.get("warnings", [])

    # ③ 연간 발전량: 물리 모델 + 운영실적 보정
    years = snapshot.get("weather", {}).get("years") or weather.long_term_years()
    irradiance, irradiance_info = calibration.irradiance_correction(latitude, longitude)
    bundle = energy_bundle(equipment, latitude, longitude, years, irradiance, floating)
    physics, reference = bundle["physics"], bundle["reference"]
    # Equipment-sheet imports are reviewed with physics only (never fed to the calibration model).
    calibrated = None if asset_source else calibration.apply(reference, {"latitude": latitude, "longitude": longitude, "capacity_kw": dc_kw,
                                               "type": "floating" if floating else candidate.get("site_type", "plant")},
                                   exclude_plant=candidate.get("reference_plant_id"))
    shading = number(equipment, "shading_loss_pct", default=0, minimum=0, maximum=99.9)
    if shading:
        _scale_energy(physics, calibrated, 1 - shading / 100)
    # The team's daily correction formula on the same weather (팀 실측 보정식).
    team = team_model.scaled(bundle.get("team"), dc_kw, 1 - shading / 100)
    # 팀 v8 예측식: 기상청 관측소 기상으로 다음 달부터 12개월 (계산이 가벼워 캐시하지 않는다).
    try:
        v8 = None if asset_source else team_v8.forecast(
            latitude, longitude, dc_kw, equipment["tilt"], equipment["azimuth"], equipment.get("seasonal_tilts"),
            1 - shading / 100, snapshot.get("as_of"))
    except (ValueError, KeyError) as exc:
        log.warning("v8 forecast skipped: %s", exc)
        v8 = None
    requested_basis = equipment.get("energy_basis", "v8")
    basis = requested_basis
    if basis == "v8" and v8 is None:
        warnings.append("팀 v8 예측식에 쓸 기상청 관측 자료가 없어 팀 실측 보정식(v1)을 사용했습니다.")
        basis = "team"
    if basis == "team" and team is None:
        warnings.append("팀 실측 보정식에 필요한 강수 자료가 없어 운영실적 보정값(없으면 물리 모델)을 사용했습니다.")
        basis = "calibrated"
    if basis == "calibrated" and calibrated is None:
        if requested_basis == "calibrated":
            warnings.append("운영실적 보정 모델이 없어 물리 모델 발전량을 사용했습니다 (scripts/build_calibration.py 실행 필요).")
        basis = "physics"
    use_v8 = basis == "v8"
    use_team = basis == "team"
    use_calibrated = basis == "calibrated"
    banded = team if use_team else calibrated if use_calibrated else None
    v8_month = {row["month"]: row for row in v8["monthly"]} if v8 else {}
    monthly = []
    for index, row in enumerate(physics["monthly"]):
        item = {"month": row["month"], "physics_kwh": row["energy_kwh"], "poa_kwh_m2": row["poa_kwh_m2"],
                "ghi_kwh_m2": row["ghi_kwh_m2"], "temp_air": row["temp_air"]}
        if calibrated:
            match = calibrated["monthly"][index]
            item.update(calibrated_kwh=match["energy_kwh"], ratio=match["ratio"])
            if use_calibrated:
                item.update(p10_kwh=match["p10_kwh"], p90_kwh=match["p90_kwh"])
        if team:
            match = team["monthly"][index]
            item.update(team_kwh=match["energy_kwh"], precip_mm=match["precip_mm"])
            if use_team:
                item.update(p10_kwh=match["p10_kwh"], p90_kwh=match["p90_kwh"])
        if v8:
            match = v8_month[row["month"]]
            item.update(v8_kwh=match["energy_kwh"], period=match["period"])
            if use_v8:
                # 하한 = 보수적(P90), 상한 = 낙관적(P10): 과거 같은 달 기상별 결과의 분포
                item.update(p10_kwh=match["conservative_kwh"], p90_kwh=match["optimistic_kwh"],
                            precip_mm=match["precip_mm"])
        item["energy_kwh"] = (item["v8_kwh"] if use_v8 else item["team_kwh"] if use_team
                              else item["calibrated_kwh"] if use_calibrated else item["physics_kwh"])
        monthly.append(item)
    annual = sum(row["energy_kwh"] for row in monthly)
    hours = 8760

    # ④ 개략공사비
    distance, distance_basis = connection_distance(candidate)
    breakdown, capex = _costs(equipment, costs, dc_kw, inverter, distance, floating)
    operating = {"annual_om": dc_kw * number(costs, "annual_om_per_kw", minimum=0),
                 "replacement_cost": inverter["cost"], "replacement_year": costs.get("replacement_year", 12)}

    # ⑤ 예상수익 · ⑥ 재무성 분석
    economics = calculate_finance(annual, capex, operating, finance, purpose)
    stress = []
    cases = [(f"발전량 −{pct:g}%", 1 - pct / 100) for pct in finance.get("stress_pcts", [5, 10])]
    if use_v8 and v8["annual_conservative_kwh"]:
        cases.insert(0, ("보수적 예상 P90", v8["annual_conservative_kwh"] / v8["annual_kwh"]))
    elif banded:
        cases.insert(0, ("검증 하한 P10", banded["annual_p10_kwh"] / banded["annual_kwh"]))
    for label, factor in cases:
        case = calculate_finance(annual * factor, capex, operating, finance, purpose)
        stress.append({"label": label, "factor": factor, "annual_kwh": annual * factor, "bc": case["bc"],
                       "npv": case["npv"], "irr_pct": case["irr_pct"],
                       "required_price_per_kwh": case["required_price_per_kwh"]})
    substitution = guideline.energy_substitution(annual)
    scenarios = _price_scenarios(annual, capex, operating, finance, purpose, economics)
    first_revenue = economics["first_year_revenue"]
    monthly_revenue = [{"month": row["month"], "energy_kwh": row["energy_kwh"],
                        "revenue": first_revenue * row["energy_kwh"] / annual if annual else 0.} for row in monthly]
    angles = _orientation_table(equipment, bundle["orientation"], annual)
    nearby = stations.nearest(latitude, longitude, 3)

    result = {
        "capacity_dc_kw": dc_kw, "capacity_ac_kw": inverter["ac_capacity_kw"],
        "annual_kwh": annual, "specific_yield": annual / dc_kw,
        "capacity_factor_pct": annual / (dc_kw * hours) * 100,
        "daily_hours": annual / dc_kw / 365,
        "energy_basis": basis,
        "monthly": monthly,
        "physics": {"annual_kwh": physics["annual_kwh"], "annual_by_year": physics["annual_by_year"],
                    "years": physics["years"]},
        "calibration": None if calibrated is None else {
            key: calibrated[key] for key in ("model", "model_label", "annual_kwh", "annual_p10_kwh", "annual_p90_kwh",
                                             "annual_by_year", "band_basis", "band_plants", "excluded_plant", "validation")},
        "team_model": None if team is None else {key: value for key, value in team.items() if key != "monthly"},
        "team_v8": v8,
        "steps": {
            "site": {**factors, "climate": kma.climate_check(latitude, longitude, monthly, physics["years"]),
                     "weather_station": nearby[0], "nearby_stations": nearby,
                     "irradiance_station": irradiance_info,
                     "weather_basis": "시간별 일사·기온·풍속: 후보지 좌표의 ERA5 재분석(1991~2020, Open-Meteo). "
                                      "가장 가까운 기상청 ASOS 관측소는 좌표 거리로 찾고, 관측 자료가 있는 관측소는 "
                                      "일사량 보정·평년값 비교에 사용합니다.",
                     "angles": angles,
                     "site_type": candidate.get("site_type", "floating"),
                     "structure_type": equipment.get("structure_type", "fixed"), "tilt": equipment["tilt"],
                     "azimuth": equipment["azimuth"], "tilt_mode": equipment.get("tilt_mode", "guideline")},
            "equipment": {
                "module": {key: equipment[key] for key in ("module_model", "module_power_w", "module_width_m",
                                                            "module_height_m", "module_price")},
                "module_preset": equipment.get("module_preset"),
                "inverter_catalog": catalog.INVERTERS.get(equipment.get("inverter_model")),
                "inverter_efficiency": equipment.get("inverter_efficiency", .96),
                "electrical_assumptions": {key: equipment[key] for key in (module_spec or {}).get("missing_electrical", [])},
                "electrical_source": equipment.get("electrical_source"),
                "area_m2": probe["area_m2"] if probe else None,
                "usable_area_m2": probe["usable_area_m2"] if probe else None,
                "max_modules_by_area": maximum, "requested_modules": requested, "plan": plan,
                "module_manufacturer": equipment.get("module_manufacturer", ""),
                "module_source": equipment.get("module_source", ""),
                "module_price_source": equipment.get("module_price_source", ""),
                "shading_loss_pct": shading, "system_loss_pct": equipment.get("system_loss_pct", 14),
                "module_count": equipment["module_count"], "pitch": pitch,
                "strings": strings, "inverter": inverter, "grid": grid, "purpose": purpose,
            },
            "costs": {"items": breakdown, "total": capex, "per_kw": capex / dc_kw,
                      "annual_om": operating["annual_om"], "replacement_cost": operating["replacement_cost"],
                      "replacement_year": operating["replacement_year"]},
            "revenue": {"purpose": purpose, "price_per_kwh": economics["effective_price_per_kwh"],
                        "first_year_revenue": economics["first_year_revenue"],
                        "first_year_sales_kwh": economics["first_year_sales_kwh"],
                        "first_year_self_use_kwh": economics["first_year_self_use_kwh"],
                        "monthly": monthly_revenue, "scenarios": scenarios,
                        "total_revenue": economics["total_revenue"], "years": finance.get("years", 20)},
            "substitution": substitution,
        },
        "economics": economics, "stress": stress, "layout": layout,
        "assumption_table": _assumption_table(equipment, costs, finance, plan, floating, distance, inverter, distance_basis),
        "cable_distance_m": distance, "connection_distance_basis": distance_basis,
    }
    if candidate.get("reference_plant_id"):
        result["reference"] = reference_backtest(candidate["reference_plant_id"])
    assumptions = physics["provenance"]["assumptions"] + [
        f"설계 기준: {guideline.SOURCE} (부록 개략공사비 산정 Tool 절차).",
        "모듈 단가는 표 3-9, 인버터 구매비·구성은 표 3-12, 직렬 수는 표 3-13, 이격거리는 표 3-22를 따릅니다.",
        "부유체·계류·전기·토목·설계·계통 단가와 유지관리비는 가이드라인에 없는 사용자 견적 가정입니다.",
        "인버터 교체비는 표 3-12 구매비를 교체연도에 1회 반영합니다.",
        "B/C = 유입 현재가치 ÷ 유출 현재가치. 연말 세전 비차입 현금흐름이며 금융·세금·물가·잔존가치는 제외합니다.",
        "필요 판매단가 = 유출 현재가치 ÷ 할인 판매전력량 (B/C = 1이 되는 단가). 입찰가 결정이 아닌 후보지 비교용입니다.",
        distance_basis,
    ]
    if module_spec and module_spec.get("missing_electrical"):
        assumptions.append(equipment["electrical_source"] + " · 계산 입력 " +
                           ", ".join(f"{key}={equipment[key]}" for key in module_spec["missing_electrical"]))
    elif module_spec and module_spec.get("vmp_temp_coeff_estimated"):
        assumptions.append(f"{module_spec['series']} Vmp 온도계수 {module_spec['vmp_temp_coeff_pct']} %/°C는 원문에 없어 "
                           "'Pmax 계수 − Isc 계수'로 추정한 값입니다(스트링 최소 직렬 수 계산).")
    inverter_spec = catalog.INVERTERS.get(equipment.get("inverter_model"))
    if inverter_spec:
        assumptions.append(f"{inverter_spec['model']} 유로효율 미확인: 계산용 효율 {equipment['inverter_efficiency'] * 100:g}%는 사용자 입력 가정입니다. 인증서 97.61%와 구분합니다.")
    if shading:
        assumptions.append(f"주변 장애물 음영 손실 {shading:g}%를 월별 발전량에 일괄 반영했습니다(사용자 입력 가정).")
    if use_calibrated:
        assumptions.append(f"발전량은 {calibrated['model_label']} 결과이며, 범위는 {calibrated['band_basis']}입니다.")
    if use_v8:
        c = v8["coefficients"]
        assumptions.append(f"발전량은 {v8['model_label']}: {v8['formula']} (scale={c['scale']:.4f}, β0={c['beta0']:.4f}, "
                           f"β1={c['beta1_per_hour']:.4f}, 흐린 날 가중치={c['cloudy_weight']}). "
                           f"{v8['period']} 12개월 예측, 기상청 {v8['station']['name']} 관측소({v8['station']['distance_km']}km) "
                           f"같은 달 과거 기상 평균. 12개월 합계를 1년차 발전량으로 재무 분석에 씁니다.")
        assumptions.append(f"예상 범위: {v8['range_basis']}.")
        assumptions += v8["limits"]
    if use_team:
        assumptions.append(f"발전량은 {team['model_label']}: {team['formula']} "
                           f"(a={team['coefficients']['a']}, γ={team['coefficients']['gamma']}, "
                           f"η={team['coefficients']['eta']}, β={team['coefficients']['beta']}). "
                           f"범위는 {team['band_basis']}입니다.")
        assumptions += team["limits"]
    if irradiance:
        where = (f"후보지에서 가장 가까운 일사계 관측소인 {irradiance_info['name']}({irradiance_info['stn']}, "
                 f"{irradiance_info['distance_km']:.1f} km)" if irradiance_info.get("mode") == "nearest"
                 else f"기상청 {irradiance_info.get('name') or ''} 관측소")
        assumptions.append(f"ERA5 일사량에 {where}의 ASOS 일사계 기반 월별 보정계수를 곱했습니다"
                           "(장소 분리 검증에서 오차가 줄어 채택).")
    provenance = physics["provenance"]
    provenance.update(assumptions=assumptions, version=ENGINE_VERSION,
                      warnings=list(dict.fromkeys(provenance["warnings"] + warnings + economics["warnings"]
                                                  + (layout["warnings"] if layout else []))))
    if floating and (candidate.get("water_depth_m") is None or candidate.get("water_level_m") is None):
        provenance["warnings"].append("수심·수위 조사값이 없습니다. 계류 설계·수위 변동 검토가 필요합니다.")
    result["provenance"] = provenance
    return result


def _scale_energy(physics, calibrated, factor):
    """Apply a uniform loss (e.g. shading) to physics and calibrated energy outputs."""
    physics["annual_kwh"] *= factor
    for row in physics["monthly"]:
        row["energy_kwh"] *= factor
    for row in physics["annual_by_year"]:
        row["energy_kwh"] *= factor
    if calibrated:
        for key in ("annual_kwh", "annual_p10_kwh", "annual_p90_kwh"):
            calibrated[key] *= factor
        for row in calibrated["monthly"]:
            for key in ("energy_kwh", "p10_kwh", "p90_kwh", "physics_kwh"):
                if key in row:
                    row[key] *= factor
        for row in calibrated.get("annual_by_year", []):
            for key in ("energy_kwh", "calibrated_kwh", "kwh"):
                if key in row:
                    row[key] *= factor


def _price_scenarios(annual, capex, operating, finance, purpose, economics):
    """Revenue and returns when the sale price changes (fixed price per kWh)."""
    cases = []
    required = economics.get("required_price_per_kwh")
    if required is not None:
        cases.append(("최소 필요 판매단가 (B/C = 1)", required, "reference"))
    cases.append(("사용자 설정 판매단가", economics["effective_price_per_kwh"], "user"))
    for price in finance.get("price_scenarios", []) or []:
        cases.append((f"시나리오 {price:,.1f}원/kWh", float(price), "scenario"))
    rows, seen = [], set()
    for label, price, kind in cases:
        if round(price, 6) in seen and kind == "scenario":
            continue
        seen.add(round(price, 6))
        result = calculate_finance(annual, capex, operating, {**finance, "sale_mode": "fixed", "fixed_price": price},
                                   purpose)
        rows.append({"label": label, "kind": kind, "price_per_kwh": price,
                     "first_year_revenue": result["first_year_revenue"], "total_revenue": result["total_revenue"],
                     "net_profit": result["net_profit"], "npv": result["npv"], "bc": result["bc"],
                     "irr_pct": result["irr_pct"], "payback_years": result["payback_years"]})
    return rows


def _orientation_combos(equipment):
    tilt = float(equipment["tilt"])
    azimuth = float(equipment["azimuth"])
    tilts = sorted({0., 10., 20., 30., 40., 50., round(tilt, 1)})
    azimuths = sorted({90., 135., 180., 225., 270., round(azimuth, 1)})
    return [(t, a) for t in tilts for a in azimuths]


def energy_bundle(equipment, latitude, longitude, years, irradiance, floating):
    """Step ③'s weather-driven outputs, reused when the energy inputs repeat.

    Physics, the 1 kWp calibration reference and the orientation comparison
    depend only on the site, the non-price equipment inputs, the weather years
    and the engine; cost and finance edits (steps ④~⑥) therefore reuse them
    instead of re-running 30 years of hourly physics (see app.energy_cache).
    """
    reference_equipment = (calibration.standard_equipment(equipment["tilt"], equipment["azimuth"], floating)
                           | ({"seasonal_tilts": equipment["seasonal_tilts"]} if equipment.get("seasonal_tilts") else {}))
    key = energy_cache.make_key(
        engine=ENGINE_VERSION, pvlib=pvlib.__version__, weather=weather.SOURCE,
        latitude=latitude, longitude=longitude, years=sorted(int(year) for year in years),
        irradiance=irradiance, floating=floating, reference=reference_equipment,
        equipment={key: value for key, value in equipment.items() if "price" not in key})

    def compute():
        frame = weather.scale_irradiance(weather.hourly(latitude, longitude, years), irradiance)
        physics = long_term_energy(equipment, latitude, longitude, frame)
        reference = long_term_energy(reference_equipment, latitude, longitude, frame)
        try:  # the comparison is auxiliary; never fail the run for it
            orientation = orientation_poa(latitude, longitude, frame, _orientation_combos(equipment),
                                          equipment.get("albedo", .2))
        except Exception:
            orientation = None
        try:  # needs hourly precipitation; older caches fall back to the other bases
            team = team_model.per_kw(frame)
        except Exception:
            team = None
        return {"physics": physics, "reference": reference, "orientation": orientation, "team": team}

    return energy_cache.get_or_compute(key, compute)


def _orientation_table(equipment, rows, annual):
    """Estimated annual energy for other tilt/azimuth choices on the same weather.

    Scales the analysed annual energy by the ratio of plane-of-array irradiation.
    Seasonal (가변형) structures are compared on their fixed-equivalent tilt.
    """
    try:
        if not rows:
            return None
        tilt = float(equipment["tilt"])
        azimuth = float(equipment["azimuth"])
        base = next(row["poa_kwh_m2"] for row in rows if row["tilt"] == round(tilt, 1) and row["azimuth"] == round(azimuth, 1))
        if base <= 0:
            return None
        for row in rows:
            row["ratio"] = row["poa_kwh_m2"] / base
            row["annual_kwh"] = annual * row["ratio"]
            row["selected"] = row["tilt"] == round(tilt, 1) and row["azimuth"] == round(azimuth, 1)
        best = max(rows, key=lambda row: row["poa_kwh_m2"])
        return {"selected": {"tilt": tilt, "azimuth": azimuth}, "rows": rows,
                "best": {"tilt": best["tilt"], "azimuth": best["azimuth"], "ratio": best["ratio"]},
                "seasonal": equipment.get("structure_type") == "seasonal",
                "basis": "같은 30년 기상에서 경사면 일사량(등방성 전이) 비율로 분석 발전량을 환산한 추정값입니다. "
                         "온도·입사각·음영 차이는 다시 계산하지 않았습니다."}
    except Exception:  # comparison is auxiliary; never fail the run for it
        return None


def _assumption_table(equipment, costs, finance, plan, floating, distance, inverter, distance_basis):
    """Assumed values with unit and source, for the result screen and the report."""
    estimate = "사용자 견적 가정"
    user = "사용자 입력"
    rows = [
        ("설비", "모듈", f"{equipment.get('module_manufacturer') or '-'} {equipment['module_model']}", "",
         equipment.get("module_source") or user),
        ("설비", "모듈 정격출력", equipment["module_power_w"], "W/장", "모듈 제원 출처와 같음"),
        ("설비", "모듈 크기(가로×세로)", f"{equipment['module_width_m']:.3f} × {equipment['module_height_m']:.3f}", "m",
         "모듈 제원 출처와 같음"),
        ("설비", "모듈 단가", equipment["module_price"], "원/장", equipment.get("module_price_source", user)),
        ("설비", "인버터 구매비", inverter["cost"], "원", inverter.get("price_source", "가이드라인 표 3-12")),
        ("배치", "용량 산정 방식", plan["mode_label"], "", user),
        ("배치", "어레이 행 피치(모듈 깊이+이격)", round(plan["row_pitch_m"], 2), "m", plan.get("pitch_basis") or "가이드라인 표 3-22"),
        ("배치", "모듈 1장당 점유면적", round(plan["module_footprint_m2"], 2), "m²/장", "모듈 폭 × 행 피치 ÷ 어레이 단수"),
    ]
    if plan["mode"] == "site_area":
        rows += [("배치", "부지 면적", plan["site_area_m2"], "m²", user),
                 ("배치", "여유 면적(통로·유지보수·외곽 이격)", plan["reserve_pct"], "%", "초기 데모 가정값 · 사용자 수정 가능")]
    if plan["mode"] == "capacity":
        rows.append(("배치", "목표 총 설비용량", plan["target_capacity_kw"], "kW", user))
    rows += [
        ("발전량", "시스템 손실(배선·오염·불일치 등)", equipment.get("system_loss_pct", 14), "%", "PVWatts 기본 손실 가정"),
        ("발전량", "주변 장애물 음영 손실", equipment.get("shading_loss_pct", 0), "%", user),
    ]
    if floating:
        rows += [("공사비", "부유체 단가", costs.get("float_per_kw", 0), "원/kW", estimate),
                 ("공사비", "계류장치 단가", costs.get("mooring_per_kw", 0), "원/kW", estimate)]
    else:
        rows.append(("공사비", "구조물 단가", costs.get("structure_per_kw", 0), "원/kW", estimate))
    rows += [
        ("공사비", "전기공사·기타 자재 단가", costs.get("electrical_per_kw", 0), "원/kW", estimate),
        ("공사비", "케이블 단가", costs.get("cable_per_m", 0), "원/m", estimate),
        ("공사비", "케이블 연계거리", round(distance), "m", distance_basis or "연결점 지정값"),
        ("공사비", "토목공사", costs.get("civil", 0), "원", estimate),
        ("공사비", "설계·인허가", costs.get("design_permitting", 0), "원", estimate),
        ("공사비", "계통연계(한전 공사비)", costs.get("grid_connection", 0), "원", estimate),
        ("운영", "유지관리비", costs.get("annual_om_per_kw", 0), "원/kW·년", estimate),
        ("운영", "인버터 교체 시점", costs.get("replacement_year", 12), "년차", "표 3-12 구매비 1회 반영"),
        ("재무", "사업 기간", finance.get("years", 20), "년", user),
        ("재무", "할인율", finance.get("discount_pct", 4.5), "%", user),
        ("재무", "연간 발전량 감소율(열화)", finance.get("degradation_pct", .5), "%/년", user),
        ("재무", "출력제한률", finance.get("curtailment_pct", 0), "%", user),
    ]
    if finance.get("sale_mode", "fixed") == "fixed":
        rows.append(("재무", "판매단가", finance.get("fixed_price", 150), "원/kWh", "사용자 설정(상·하한 없음)"))
    else:
        rows += [("재무", "SMP", finance.get("smp_price", 0), "원/kWh", user),
                 ("재무", "REC 가격", finance.get("rec_price", 0), "원/REC", user),
                 ("재무", "REC 가중치", finance.get("rec_weight", 1), "", user)]
    if finance.get("loan_pct", 0):
        rows += [("자금 조달", "융자 비율 (총 공사비 대비)", finance["loan_pct"], "%", "사용자 가정 · 자기자본 IRR·DSCR에만 사용"),
                 ("자금 조달", "융자 금리", finance.get("loan_rate_pct", 4.5), "%/년", user),
                 ("자금 조달", "상환 기간", finance.get("loan_years", 10), "년", "원리금균등 상환 가정"),
                 ("자금 조달", "거치 기간", finance.get("grace_years", 0), "년", "거치 중 이자만 상환 가정")]
    return [{"group": g, "label": label, "value": value, "unit": unit, "source": source}
            for g, label, value, unit, source in rows]


def period_model_rows(run, years):
    """Hourly model energy of a completed run's resolved design for given years.

    Used to compare uploaded measurements on the *same* dates: physics on the
    actual reanalysis weather, scaled by the run's monthly calibration factor
    (calibrated ÷ physics) when the run used the calibrated basis.
    """
    from .energy import interval_energy

    snapshot, result = run["snapshot"], run["result"]
    candidate = snapshot["candidate"]
    steps = result["steps"]
    resolved, _, _ = siting.resolve(candidate, snapshot["design"]["equipment"], steps["site"])
    equipment = {**resolved, "tilt": steps["site"]["tilt"],
                 "module_count": steps["equipment"]["module_count"], "ac_capacity_kw": result["capacity_ac_kw"],
                 **{key: steps["equipment"]["module"][key] for key in ("module_power_w", "module_width_m", "module_height_m")},
                 "azimuth": steps["site"].get("azimuth", snapshot["design"]["equipment"].get("azimuth", 180)),
                 "albedo": .06 if candidate.get("site_type", "floating") == "floating" else .2}
    if candidate.get("site_type") in ("land", "building"):
        flush = candidate.get("site_type") == "building" and candidate.get("roof_mount") == "flush"
        equipment["temperature_model"] = "close_mount_glass_glass" if flush else "open_rack_glass_glass"
    if steps["site"].get("structure_type") == "seasonal":
        equipment["seasonal_tilts"] = steps["site"]["seasonal_tilts"]
    frame = weather.scale_irradiance(weather.hourly(candidate["latitude"], candidate["longitude"], years),
                                     calibration.irradiance_factors(candidate["latitude"], candidate["longitude"]))
    series, *_ = interval_energy(equipment, candidate["latitude"], candidate["longitude"], frame)
    factor = {row["month"]: (row["energy_kwh"] / row["physics_kwh"] if row["physics_kwh"] else 1.)
              for row in result["monthly"]}
    return [{"timestamp": stamp.isoformat(), "energy_kwh": float(kwh) * factor[stamp.month], "interval_minutes": 60}
            for stamp, kwh in series.kwh.items()]


def reference_backtest(plant_id):
    """Held-out (leave-one-plant-out) predictions of the selected model for one plant."""
    from .. import kwater

    stored = calibration.load_result()
    plant = kwater.plant(plant_id)
    if stored is None or plant is None:
        return None
    selected = stored["selected_model"]
    capacity = plant["capacity_kw"]
    rows = [{"year": row["year"], "month": row["month"], "measured_kwh": row["measured"] * capacity,
             "predicted_kwh": row["predicted"] * capacity, "physics_kwh": row["physics"] * capacity}
            for row in stored["predictions"] if row["plant_id"] == plant_id and row["model"] == selected]
    metrics = {item["model"]: {key: item[key] for key in ("mape_pct", "bias_pct", "plant_total_abs_error_pct", "months")}
               for item in stored["per_plant"] if item["plant_id"] == plant_id}
    return {"plant": plant, "model": selected, "model_label": stored["selected_label"], "rows": rows, "metrics": metrics,
            "note": "같은 날짜의 유효 실적일만 비교한 값입니다. 이 발전소를 학습에서 제외한 모델의 예측입니다."}
