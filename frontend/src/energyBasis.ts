import type { Result } from "./types";

/**
 * The range behind the energy used for the business case, if any.
 * `p10` is always the low end and `p90` the high end; `name` says what the range means.
 */
export function energyBand(result: Result) {
  const v = result.team_v8;
  if (result.energy_basis === "v8" && v && v.annual_conservative_kwh != null && v.annual_optimistic_kwh != null) {
    return { p10: v.annual_conservative_kwh as number, p90: v.annual_optimistic_kwh as number, basis: v.range_basis,
             source: "과거 관측소 기상", name: "보수적·낙관적 예상 발전량", low: "보수적 예상 P90" };
  }
  if (result.energy_basis === "team" && result.team_model) {
    const t = result.team_model;
    return { p10: t.annual_p10_kwh, p90: t.annual_p90_kwh, basis: t.band_basis, source: "팀 실측 보정식 검증",
             name: "P10–P90", low: "검증 하한 P10" };
  }
  if (result.energy_basis === "calibrated" && result.calibration) {
    const c = result.calibration;
    return { p10: c.annual_p10_kwh, p90: c.annual_p90_kwh, basis: c.band_basis, source: "K-water 운영실적 검증",
             name: "P10–P90", low: "검증 하한 P10" };
  }
  return null;
}

/** Short name of the energy basis shown next to annual energy. */
export function basisLabel(result: Result) {
  if (result.energy_basis === "v8") return "팀 v8 예측식";
  if (result.energy_basis === "team") return "팀 실측 보정식";
  if (result.energy_basis === "calibrated") return "운영실적 보정";
  return "물리 모델 단독";
}
