import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { DesignEditor } from "../src/Editors";
import type { Catalog, CatalogInverter, CatalogModule, Design } from "../src/types";

afterEach(cleanup);

const modules: CatalogModule[] = [
  { id: "senergy_sl85_66hdx_730u", label: "에스에너지 730", manufacturer: "에스에너지", series: "SL85-66HDX-730U",
    module_power_w: 730, module_width_m: 1.303, module_height_m: 2.384, thickness_mm: 33, gamma_pdc: -.0024,
    vmp_v: 42.32, voc_v: 50.37, imp_a: 17.26, isc_a: 18.27, voltage_temp_coeff_pct: -.22, vmp_temp_coeff_pct: -.28,
    vmp_temp_coeff_estimated: true, weight_kg: 37.9, front_load_pa: 5400, rear_load_pa: 2400, max_system_voltage_v: 1500,
    bifaciality_pct: 84, bifaciality_note: "실측 84.30%", floating: "unconfirmed", floating_note: "일반모듈",
    module_price: 365000, price_basis: "사용자 제공 표의 가정 단가", source: "원문 대조 완료", source_verified: true,
    warnings: ["KS 정기심사 기한(2026-11-14)이 지났습니다."], missing_electrical: [] },
  { id: "ls_pvm_s350f4b", label: "LS 350", manufacturer: "LS ELECTRIC", series: "PVM S350F4B",
    module_power_w: 350, module_width_m: .996, module_height_m: 1.972, thickness_mm: 40, module_price: 175000,
    vmp_v: 38.96, voc_v: 47.53, voltage_temp_coeff_pct: -.2794, gamma_pdc: -.003479, weight_kg: 23,
    front_load_pa: 5400, rear_load_pa: null, floating: "suitable",
    price_basis: "사용자 제공 표의 가정 단가", source: "카탈로그 사양표(2차 자료)", missing_electrical: [] },
  { id: "lg_lg340s2w_w4", label: "LG 340 (단종)", manufacturer: "LG전자", series: "LG340S2W-G4",
    module_power_w: 340, module_width_m: 1., module_height_m: 1.96, thickness_mm: 46, gamma_pdc: -.0042,
    vmp_v: 37.7, voc_v: 46.4, voltage_temp_coeff_pct: -.3, weight_kg: 20.3, front_load_pa: 5400, rear_load_pa: 2400,
    floating: "unsuitable", discontinued: "2022-06-30 사업 종료",
    module_price: 170000, price_basis: "단종 모델", source: "원문 대조 완료", missing_electrical: [] },
];
const inverter: CatalogInverter = {
  id: "dass_dsp_33125kshk_nj1", manufacturer: "다쓰테크", model: "DSP-33125KSHK-(NJ1)", kw: 125,
  rating: "125 kW · 380 Vac · 3상 4선식 · 60 Hz", max_efficiency_pct: 98, max_efficiency_qualifier: "이상",
  euro_efficiency_pct: null, certified_efficiency_pct: 97.61, mppt: 1, channels: 1, requires_combiner: true,
  weight_kg: 150, size_mm: "950 × 914 × 362.5", features: ["외부 접속반 필요"], unit_cost: 18750000,
  price_basis: "환산 단가 (견적 가정)", source: "사용자 제공 PDF", warranty: null,
  mppt_min_v: 200, mppt_max_v: 800, full_power_mppt_min_v: 395, max_dc_voltage_v: 1000,
  warnings: ["외부 접속반 수량·비용은 별도 견적이 필요합니다."],
};
const catalog: Catalog = { modules, inverters: [inverter], guideline: "test", defaults: { equipment: {}, costs: {}, finance: {} } };
function design(module: CatalogModule): Design {
  return { id: "d", project_id: "p", candidate_id: "c", name: "장비 검토", costs: {}, finance: {}, equipment: {
    module_preset: module.id, inverter_model: inverter.id, capacity_mode: "count", module_count: 100,
    array_rows: 1, spacing_mode: "guideline", inverter_configuration: "auto", energy_basis: "physics",
    system_loss_pct: 14, vmp_v: 44.81, voc_v: 53.61, voltage_temp_coeff_pct: -.27,
    gamma_pdc: -.0035, inverter_efficiency: .96,
  } };
}

it.each(modules)("shows the verified specs of $series without leftover 미제공 warnings", (module) => {
  const onChange = vi.fn();
  render(<DesignEditor design={design(module)} context={{ modules: catalog.modules, inverters: catalog.inverters }}
    onChange={onChange} onSave={() => {}} dirty={false} saving={false} />);
  expect(screen.getAllByText(module.label).length).toBeGreaterThan(0);
  expect(screen.getByText(`${module.module_power_w} W`)).toBeTruthy();
  expect(screen.getByText(`${module.module_price.toLocaleString("en-US")}원/장`)).toBeTruthy();
  expect(screen.getByText(`${module.weight_kg} kg`)).toBeTruthy();
  expect(document.body.textContent).toContain(`${module.vmp_v} V / ${module.voc_v} V`);
  expect(document.body.textContent).not.toMatch(/미제공|무게·허용하중·수상 적용성도 미확인|undefined|null%/);
  expect(screen.queryAllByRole("img")).toHaveLength(0);
  // 카탈로그에 확인된 Vmp·Voc가 있으면 고급 입력에 가정값 칸을 다시 띄우지 않는다.
  fireEvent.click(screen.getByText("전기 사양·발전량 모델 (고급)"));
  expect(screen.queryByRole("spinbutton", { name: "모듈 최대전압 Vmp" })).toBeNull();
});

it("marks the LG module as discontinued and the floating suitability of each module", () => {
  render(<DesignEditor design={design(modules[2])} context={{ modules: catalog.modules, inverters: catalog.inverters }}
    onChange={() => {}} onSave={() => {}} dirty={false} saving={false} />);
  expect(screen.getByText(/단종 모델: 2022-06-30 사업 종료/)).toBeTruthy();
  expect(screen.getByText(/수상 적용 불가/)).toBeTruthy();
  expect(screen.getByText(/후면\(풍하중\) 2,400 Pa/)).toBeTruthy();
});

it("separates NJ1 certified efficiency from the editable calculation assumption and exposes its wiring limits", () => {
  const onChange = vi.fn();
  render(<DesignEditor design={design(modules[0])} context={{ modules: catalog.modules, inverters: catalog.inverters }}
    onChange={onChange} onSave={() => {}} dirty={false} saving={false} />);
  expect(screen.getByText("97.61% (유로효율로 사용 안 함)")).toBeTruthy();
  expect(screen.getByText("200~800 V / 395~800 V")).toBeTruthy();
  expect(screen.getByText("외부 접속반 수량·비용은 별도 견적이 필요합니다.")).toBeTruthy();
  fireEvent.click(screen.getByText("전기 사양·발전량 모델 (고급)"));
  const efficiency = screen.getByRole("spinbutton", { name: "계산용 인버터 효율 · 유로효율 미확인" });
  expect((efficiency as HTMLInputElement).value).toBe("0.96");
  fireEvent.change(efficiency, { target: { value: "0.953" } });
  expect(onChange.mock.lastCall?.[0].equipment.inverter_efficiency).toBe(.953);
});
