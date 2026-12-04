export type Polygon = { type: "Polygon"; coordinates: number[][][] };
export type SiteType = "land" | "building" | "floating" | "plant" | "basin";
/** 설치장소 유형 선택지 (plant/basin은 K-water 정수장·침전지 기존 시설). */
export const SITE_TYPE_OPTIONS: { value: SiteType; label: string }[] = [
  { value: "land", label: "지상 (평지·경사지)" },
  { value: "building", label: "건축물 (옥상·지붕)" },
  { value: "floating", label: "수상 (댐·저수지)" },
];
export const siteTypeLabel = (t: SiteType) =>
  SITE_TYPE_OPTIONS.find((o) => o.value === t)?.label ??
  (t === "plant" ? "정수장 부지 (K-water 시설)" : "침전지 상부 (K-water 시설)");
export type WeatherStation = {
  stn: number;
  name: string;
  latitude: number;
  longitude: number;
  elevation_m: number;
  distance_km?: number;
};
export type SiteInfo = {
  province?: string;
  nearest_city?: string;
  optimal_tilt?: number;
  tilt_basis?: string;
  weather_station?: WeatherStation;
  nearby_stations?: WeatherStation[];
  station_source?: string;
  irradiance_station?: { stn: number; name: string; distance_km: number } | null;
};
export type CapacityPlan = {
  mode: string;
  mode_label: string;
  module_power_w: number;
  module_footprint_m2: number;
  module_area_m2: number;
  row_pitch_m: number;
  row_gap_m: number;
  pitch_basis?: string;
  array_rows: number;
  requested_modules: number;
  requested_dc_kw: number;
  site_area_m2?: number;
  reserve_pct?: number;
  usable_area_m2?: number;
  ground_coverage_pct?: number;
  target_capacity_kw?: number;
  modules_used?: number;
  dc_kw?: number;
  tilt?: number;
  string_warnings?: string[];
};
export type AngleRow = {
  tilt: number;
  azimuth: number;
  poa_kwh_m2: number;
  ratio: number;
  annual_kwh: number;
  selected: boolean;
};
export type PriceScenario = {
  label: string;
  kind: "reference" | "user" | "scenario";
  price_per_kwh: number;
  first_year_revenue: number;
  total_revenue: number;
  net_profit: number;
  npv: number;
  bc: number | null;
  irr_pct: number | null;
  payback_years: number | null;
};
export type AssumptionRow = {
  group: string;
  label: string;
  value: number | string;
  unit: string;
  source: string;
};
export type Candidate = {
  id: string;
  project_id: string;
  name: string;
  latitude: number;
  longitude: number;
  /** Null only for an existing plant reproduced by capacity (no boundary). */
  geometry: Polygon | null;
  exclusions: Polygon[];
  grid_point: number[] | null;
  cable_distance_m: number | null;
  water_depth_m: number | null;
  water_level_m: number | null;
  site_type: SiteType;
  /** 지상·건축물 현장 조건 (null = 조사값 미입력). 이전 데이터에는 없을 수 있다. */
  boundary_setback_m?: number;
  terrain_slope_deg?: number | null;
  slope_limit_deg?: number;
  roof_mount?: "rack" | "flush";
  roof_tilt_deg?: number;
  roof_azimuth_deg?: number;
  roof_allowable_load_kg_m2?: number | null;
  roof_system_load_kg_m2?: number | null;
  solartech_asset_id?: string | null;
  reference_plant_id: string | null;
  source: string;
};
export type MappedCandidate = Candidate & { geometry: Polygon };
export const hasGeometry = (c: Candidate): c is MappedCandidate =>
  c.geometry != null;
export type Settings = Record<string, number | string>;
export type FinanceSettings = Record<string, number | string | number[]>;
export type Design = {
  id: string;
  project_id: string;
  candidate_id: string;
  name: string;
  updated_at?: string;
  equipment: Settings;
  costs: Settings;
  finance: FinanceSettings;
};
export type Project = {
  id: string;
  name: string;
  description: string;
  demo: boolean;
  start?: boolean;
  candidate_count?: number;
  design_count?: number;
  last_analysis_at?: string;
  status?: string;
};
export type Financing = {
  loan_pct: number;
  loan_rate_pct: number;
  loan_years: number;
  grace_years: number;
  loan_amount: number;
  equity: number;
  annual_debt_service: number;
  total_interest: number;
  equity_irr_pct: number | null;
  equity_payback_years: number | null;
  min_dscr: number | null;
  schedule: {
    year: number;
    interest: number;
    principal: number;
    debt_service: number;
    balance: number;
    equity_cf: number;
    dscr: number | null;
  }[];
  warnings: string[];
  basis: string;
};
export type Economics = {
  capex: number;
  annual_opex: number;
  first_year_sales_kwh: number;
  first_year_revenue: number;
  pv_inflow: number;
  pv_outflow: number;
  npv: number;
  bc: number | null;
  irr_pct: number | null;
  payback_years: number | null;
  effective_price_per_kwh: number;
  required_price_per_kwh: number | null;
  total_revenue?: number;
  total_opex?: number;
  net_profit?: number;
  financing?: Financing | null;
  cashflows: {
    year: number;
    generation_kwh: number;
    sales_kwh: number;
    self_use_kwh: number;
    revenue: number;
    opex: number;
    replacement: number;
    net: number;
    discounted_net: number;
    cumulative: number;
  }[];
};
export type ModelMetrics = {
  months: number;
  plants: number;
  mape_pct: number;
  bias_pct: number;
  rmse_pct: number;
  plant_total_abs_error_pct: number;
};
export type MonthRow = {
  month: number;
  energy_kwh: number;
  physics_kwh: number;
  calibrated_kwh?: number;
  team_kwh?: number;
  v8_kwh?: number;
  /** v8: forecast month this calendar month stands for, e.g. "2027-01" */
  period?: string;
  precip_mm?: number;
  p10_kwh?: number;
  p90_kwh?: number;
  ratio?: number;
  poa_kwh_m2: number;
  ghi_kwh_m2: number;
  temp_air: number;
};
export type TeamModel = {
  model: string;
  model_label: string;
  formula: string;
  terms: Record<string, string>;
  coefficients: { a: number; gamma: number; eta: number; beta: number };
  fitted_on: string;
  source: string;
  limits: string[];
  annual_kwh: number;
  annual_p10_kwh: number;
  annual_p90_kwh: number;
  annual_by_year: { year: number; energy_kwh: number }[];
  band_basis: string;
  validation: {
    method: string;
    plants: number;
    plant_days: number;
    daily_wape_pct: number;
    baseline_daily_wape_pct: number;
    monthly_wape_pct: number;
    annual_wape_pct: number;
    bias_pct: number;
  };
};
export type TeamV8 = {
  model: string;
  model_label: string;
  formula: string;
  terms: Record<string, string>;
  coefficients: { scale: number; beta0: number; beta1_per_hour: number; cloudy_weight: number };
  fitted_on: string;
  source: string;
  limits: string[];
  as_of: string;
  period: string;
  station: { id: number; name: string; distance_km: number; latitude: number; longitude: number; min_history_years: number; latest_day: string };
  annual_kwh: number;
  annual_conservative_kwh: number | null;
  annual_optimistic_kwh: number | null;
  periods: { period: string; energy_kwh: number }[];
  range_label: string;
  range_basis: string;
  validation: {
    monthly_wape_pct: number;
    daily_wape_pct: number;
    annual_wape_pct: number;
    plant_months: number;
    plants: number;
    weather: string;
    forecast_weather_validated: boolean;
  };
  monthly: { period: string; month: number; energy_kwh: number; conservative_kwh: number; optimistic_kwh: number; tilt: number; years: number[] }[];
};
export type CostItem = {
  key: string;
  label: string;
  category?: string;
  amount: number;
  basis: string;
  source: string;
};
export type Result = {
  capacity_dc_kw: number;
  capacity_ac_kw: number;
  annual_kwh: number;
  specific_yield: number;
  capacity_factor_pct: number;
  daily_hours: number;
  energy_basis: "v8" | "team" | "calibrated" | "physics";
  team_model?: TeamModel | null;
  team_v8?: TeamV8 | null;
  monthly: MonthRow[];
  physics: {
    annual_kwh: number;
    years: number[];
    annual_by_year: { year: number; energy_kwh: number }[];
  };
  calibration: {
    model: string;
    model_label: string;
    annual_kwh: number;
    annual_p10_kwh: number;
    annual_p90_kwh: number;
    annual_by_year: { year: number; energy_kwh: number }[];
    band_basis: string;
    band_plants: number;
    excluded_plant: string | null;
    validation: {
      label: string;
      all: ModelMetrics;
      floating: ModelMetrics | null;
    };
  } | null;
  steps: {
    site: {
      province: string;
      nearest_city: string;
      region_basis: string;
      optimal_tilt: number;
      tilt_basis: string;
      seasonal_tilts: Record<string, number>;
      seasonal_basis: string;
      azimuth_basis: string;
      wind_speed_ms: number;
      snow_load_kn_m2: number;
      seismic_zone: string;
      seismic_coeff_g: number;
      structural_basis: string;
      site_type: SiteType;
      structure_type: "fixed" | "seasonal";
      tilt: number;
      azimuth: number;
      tilt_mode: string;
      weather_station?: WeatherStation;
      nearby_stations?: WeatherStation[];
      irradiance_station?: { mode: "nearest" | "global"; stn: number | null; name: string | null; distance_km: number | null } | null;
      weather_basis?: string;
      angles?: {
        selected: { tilt: number; azimuth: number };
        rows: AngleRow[];
        best: { tilt: number; azimuth: number; ratio: number };
        seasonal: boolean;
        basis: string;
      } | null;
      climate: {
        station: KmaStation;
        distance_km: number;
        period: string;
        analysis_years: string;
        months: {
          month: number;
          normal_ta: number | null;
          normal_ta_min: number | null;
          normal_sunshine_hours: number | null;
          reanalysis_ta: number | null;
        }[];
        annual_sunshine_normal: number;
        temperature_bias_c: number;
        coldest_normal_min_c: number;
        basis: string;
      } | null;
    };
    equipment: {
      inverter_efficiency?: number;
      electrical_assumptions?: Record<string, number>;
      electrical_source?: string | null;
      inverter_catalog?: CatalogInverter | null;
      module: {
        module_model: string;
        module_power_w: number;
        module_width_m: number;
        module_height_m: number;
        module_price: number;
      };
      area_m2: number | null;
      usable_area_m2: number | null;
      max_modules_by_area: number | null;
      requested_modules: number;
      plan?: CapacityPlan;
      module_manufacturer?: string;
      module_source?: string;
      module_price_source?: string;
      shading_loss_pct?: number;
      system_loss_pct?: number;
      module_count: number;
      pitch: {
        array_length_m: number;
        plan_depth_m: number;
        gap_m: number;
        pitch_m: number;
        basis: string;
      };
      strings: {
        series: number;
        parallel: number;
        series_min: number;
        series_max: number;
        string_voc_v: number;
        basis: string;
        warnings: string[];
      };
      inverter: {
        units: { kw: number; count: number; unit_cost: number; model?: string }[];
        ac_capacity_kw: number;
        cost: number;
        rule: string;
        junction_boxes: { inverter_kw: number; channels: number; count: number }[];
        junction_box_count: number;
        requires_combiner?: boolean;
        basis: string;
      };
      grid: {
        voltage: string;
        network: string;
        voltage_variation_limit_pct: number | null;
      };
      purpose: "sale" | "self";
    };
    costs: {
      items: CostItem[];
      total: number;
      per_kw: number;
      annual_om: number;
      replacement_cost: number;
      replacement_year: number;
    };
    revenue: {
      purpose: "sale" | "self";
      price_per_kwh: number;
      first_year_revenue: number;
      first_year_sales_kwh: number;
      first_year_self_use_kwh: number;
      monthly?: { month: number; energy_kwh: number; revenue: number }[];
      scenarios?: PriceScenario[];
      total_revenue?: number;
      years?: number;
    };
    substitution: {
      households: number;
      oil_toe: number;
      pine_trees: number;
      co2_t: number;
      basis: string;
    };
  };
  economics: Economics;
  assumption_table?: AssumptionRow[];
  stress: {
    label: string;
    factor: number;
    annual_kwh: number;
    bc: number | null;
    npv: number;
    irr_pct: number | null;
    required_price_per_kwh: number | null;
  }[];
  layout: {
    module_count: number;
    requested_count: number;
    area_m2: number;
    usable_area_m2: number;
    coverage_pct: number;
    modules: Polygon[];
    warnings: string[];
  } | null;
  reference?: {
    plant: Plant;
    model_label: string;
    rows: {
      year: number;
      month: number;
      measured_kwh: number;
      predicted_kwh: number;
      physics_kwh: number;
    }[];
    metrics: Record<string, { mape_pct: number; bias_pct: number; plant_total_abs_error_pct: number; months: number }>;
    note: string;
  } | null;
  cable_distance_m: number;
  connection_distance_basis: string;
  provenance: {
    model: string;
    version: string;
    weather_source: string;
    period: { start: string; end: string };
    interval_minutes: number;
    assumptions: string[];
    warnings: string[];
  };
};
export type Run = {
  id: string;
  design_id: string;
  project_id: string;
  status: "running" | "completed" | "failed" | "pending";
  created_at: string;
  snapshot: { project: Project; candidate: Candidate; design: Design };
  result: Result | null;
  error: string | null;
};
export type Workspace = {
  project: Project;
  candidates: Candidate[];
  designs: Design[];
  runs: Run[];
};
export type CatalogInverter = {
  id: string;
  manufacturer: string;
  model: string;
  kw: number;
  max_kva?: number;
  rating?: string;
  max_efficiency_pct: number;
  euro_efficiency_pct: number | null;
  max_efficiency_qualifier?: string;
  certified_efficiency_pct?: number;
  mppt: number | string;
  channels: number | null;
  fuse_a?: string;
  weight_kg: number | string;
  size_mm: string;
  features: string[];
  unit_cost: number;
  price_basis: string;
  source: string;
  warranty: string | null;
  requires_combiner?: boolean;
  mppt_min_v?: number;
  mppt_max_v?: number;
  full_power_mppt_min_v?: number;
  max_dc_voltage_v?: number;
  startup_voltage_v?: number;
  nominal_dc_voltage_v?: number;
  max_input_current_a?: number;
  max_short_circuit_current_a?: number;
  max_dc_input_power_w?: number;
  max_pv_capacity_kwp?: number | null;
  ac_voltage_v?: number;
  ac_frequency_hz?: number;
  max_ac_current_a?: number;
  power_factor?: number;
  voc_limit_at_10c_v?: number;
  input_breaker_a?: number;
  output_breaker_a?: number;
  recommended_max_pv_kwp?: number;
  protection?: string;
  operating_temp_c?: string;
  ks_certificate?: string;
  warnings?: string[];
};
export type Catalog = {
  defaults: {
    equipment: Settings;
    costs: Settings;
    finance: FinanceSettings;
  };
  inverters?: CatalogInverter[];
  modules: {
    id: string;
    label: string;
    module_power_w: number;
    module_width_m: number;
    module_height_m: number;
    module_price: number;
    manufacturer?: string;
    source: string;
    source_url?: string;
    price_source?: string;
    thickness_mm?: number;
    missing_electrical?: string[];
    use?: string;
    vmp_v?: number;
    voc_v?: number;
    voltage_temp_coeff_pct?: number;
    gamma_pdc?: number;
    series?: string;
    short_label?: string;
    price_basis?: string;
    imp_a?: number;
    isc_a?: number;
    isc_temp_coeff_pct?: number;
    vmp_temp_coeff_pct?: number;
    vmp_temp_coeff_estimated?: boolean;
    efficiency_pct?: number;
    weight_kg?: number;
    front_load_pa?: number | null;
    rear_load_pa?: number | null;
    max_system_voltage_v?: number;
    max_series_fuse_a?: number;
    nmot_c?: string;
    bifaciality_pct?: number;
    bifaciality_note?: string;
    /** suitable: 수상 전용·가능, unsuitable: 지상·지붕용, unconfirmed: 제조사 확인 필요 */
    floating?: "suitable" | "unsuitable" | "unconfirmed";
    floating_note?: string;
    discontinued?: string;
    source_verified?: boolean;
    warnings?: string[];
  }[];
  guideline: string;
};
export type CatalogModule = Catalog["modules"][number];
export type WaterBody = {
  id: string;
  data_source?: string;
  name: string | null;
  kind: string;
  area_m2: number;
  latitude: number;
  longitude: number;
  geometry: Polygon;
  building_info?: {
    address: string | null;
    levels: string | null;
    height: string | null;
    roof_shape: string | null;
  };
};
export type WaterSearch = {
  results: WaterBody[];
  total: number;
  attribution: string;
  warning: string | null;
};
export type Plant = {
  id: string;
  name: string;
  type: SiteType | "unknown";
  type_label: string;
  capacity_kw: number;
  latitude: number;
  longitude: number;
  coordinate_basis: string;
  tilt: number;
  azimuth: number;
  orientation_basis: string;
  data_kind: "generation" | "settlement";
  source: string;
  months?: number;
  usable_months?: number;
  train_months?: number;
  availability_flagged?: number;
  outlier?: boolean;
  ratio?: number | null;
  zero_days?: number;
  spike_days?: number;
  first?: string;
  last?: string;
  specific_yield?: number | null;
};
export type PlantList = {
  plants: Plant[];
  qc: {
    spike_kwh_per_kwp: number;
    min_month_coverage: number;
    availability_factor: number;
    plant_outlier_factor: number;
  };
  weather_source: string;
};
export type PlantDetail = {
  plant: Plant;
  monthly: {
    year: number;
    month: number;
    days: number;
    valid_days: number;
    coverage: number;
    measured_kwh: number;
    physics_kwh: number;
    ratio: number | null;
    zero_days: number;
    spike_days: number;
    usable: boolean;
    availability_flag: boolean;
    train: boolean;
  }[];
  daily: {
    date: string;
    measured: number | null;
    physics: number | null;
    flag: "ok" | "zero" | "spike" | "missing";
  }[];
};
export type CalibrationSummary = {
  selected_model: string;
  selected_label: string;
  selection_rule: string;
  models: Record<
    string,
    {
      label: string;
      all: ModelMetrics;
      floating: ModelMetrics | null;
      non_floating: ModelMetrics | null;
    }
  >;
  per_plant: ({ model: string; plant_id: string; name: string } & ModelMetrics)[];
  band: {
    monthly: Record<string, { p10: number; p50: number; p90: number; n: number }>;
    annual: { p10: number; p50: number; p90: number; n_plants: number };
    basis: string;
  };
  dataset: {
    plants: number;
    plant_months: number;
    train_months: number;
    low_coverage_months: number;
    availability_flagged_months: number;
    outlier_plants: { plant_id: string; name: string; ratio: number; median_ratio: number }[];
    period: string;
  };
  weather_source: string;
  physics_reference: string;
};
export type PredictionRow = {
  model: string;
  plant_id: string;
  type: string;
  year: number;
  month: number;
  measured: number;
  physics: number;
  predicted: number;
};
export type KmaStation = {
  stn: number;
  name: string;
  latitude: number | null;
  longitude: number | null;
  coordinate_basis: string;
};
export type WeatherCheck = {
  irradiance: {
    station: KmaStation;
    days: number;
    period: string;
    daily_correlation: number;
    overall_ratio: number;
    daily_mape_pct: number;
    temperature_bias_c: number;
    factors: Record<string, number>;
    monthly: { month: string; observed_kwh_m2: number; reanalysis_kwh_m2: number }[];
    basis: string;
  } | null;
  applied: boolean;
  mode?: "global" | "nearest" | null;
  selected?: string | null;
  stations?: {
    stn: number;
    station: KmaStation;
    days: number;
    daily_correlation: number;
    overall_ratio: number;
    factors: Record<string, number>;
  }[];
  variants: Record<string, { score: number; label: string }> | null;
  rule: string | null;
  normals: {
    station: KmaStation;
    period: string;
    months: {
      month: number;
      ta: number | null;
      ta_max: number | null;
      ta_min: number | null;
      hm: number | null;
      ss_hours: number | null;
    }[];
  } | null;
  long_term_years: number[];
  weather_source: string;
};
