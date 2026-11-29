import type { Result } from "./types";

/** The validated range behind the energy used for the business case, if any. */
export function energyBand(result: Result) {
  if (result.energy_basis === "team" && result.team_model) {
    const t = result.team_model;
    return { p10: t.annual_p10_kwh, p90: t.annual_p90_kwh, basis: t.band_basis, source: "팀 실측 보정식 검증" };
  }
  if (result.energy_basis === "calibrated" && result.calibration) {
    const c = result.calibration;
    return { p10: c.annual_p10_kwh, p90: c.annual_p90_kwh, basis: c.band_basis, source: "K-water 운영실적 검증" };
  }
  return null;
}

/** Short name of the energy basis shown next to annual energy. */
export function basisLabel(result: Result) {
  if (result.energy_basis === "team") return "팀 실측 보정식";
  if (result.energy_basis === "calibrated") return "운영실적 보정";
  return "물리 모델 단독";
}
