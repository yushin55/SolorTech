"""The team's daily correction formula (발전량 예측 '결과식').

Daily energy = a × capacity(kW) × H × K_T × K_H × K_R, with H the daily
horizontal irradiation (kWh/m²), T the daily mean air temperature and R the
daily precipitation. Coefficients and their leave-one-plant-out validation
live in ``team_model.json`` so a re-fitted version from the team's notebooks
can be swapped in without code changes (``TEAM_MODEL_FILE`` overrides the path).

Applied to a new site on the same long-term hourly weather as the physics
model: hours are summed to local days, each day is evaluated, and the result
is reported per calendar month as the mean over complete years (like
``long_term_energy``).
"""

import json
import os
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

DEFAULT_FILE = Path(__file__).with_name("team_model.json")


@lru_cache(maxsize=1)
def spec():
    path = Path(os.getenv("TEAM_MODEL_FILE", DEFAULT_FILE))
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def daily_inputs(frame):
    """Local-day H (kWh/m²), mean T (°C) and R (mm) from an hourly interval-start frame.

    Returns None when the frame has no precipitation column (weather cached
    before precipitation was requested). Only days with all 24 hours count.
    """
    if "precip" not in frame.columns:
        return None
    hours = frame.index.to_series().diff().dt.total_seconds().div(3600).fillna(1.).clip(upper=1.)
    day = frame.index.tz_localize(None).normalize() if frame.index.tz is not None else frame.index.normalize()
    grouped = pd.DataFrame({"H": frame.ghi.to_numpy() * hours.to_numpy() / 1000, "T": frame.temp_air.to_numpy(),
                            "R": frame.precip.clip(lower=0).to_numpy(), "n": 1}, index=day).groupby(level=0)
    days = pd.DataFrame({"H": grouped.H.sum(), "T": grouped["T"].mean(), "R": grouped.R.sum(), "n": grouped.n.sum()})
    return days[days.n >= 24].drop(columns="n")


def daily_kwh_per_kw(days, coefficients):
    c = coefficients
    k_t = np.maximum(0., 1 - c["gamma"] * (days["T"] - 20))
    k_h = np.exp(c["eta"] * (days["H"] - 4))
    k_r = np.power(1 + days["R"], c["beta"])
    return c["a"] * days["H"] * k_t * k_h * k_r


def per_kw(frame):
    """1 kW result on ``frame``: monthly typical kWh/kW, annual by year. None if unavailable."""
    model = spec()
    if model is None:
        return None
    days = daily_inputs(frame)
    if days is None or days.empty:
        return None
    energy = daily_kwh_per_kw(days, model["coefficients"])
    table = pd.DataFrame({"kwh": energy, "H": days["H"], "T": days["T"], "R": days["R"]})
    table["year"], table["month"] = table.index.year, table.index.month
    months = table.groupby(["year", "month"]).agg(kwh=("kwh", "sum"), days=("kwh", "size"),
                                                   H=("H", "sum"), R=("R", "sum")).reset_index()
    expected = pd.to_datetime(dict(year=months.year, month=months.month, day=1)).dt.days_in_month
    months["complete"] = months.days >= expected - 1  # the shifted first hour may cost one day
    complete_years = [year for year, rows in months.groupby("year") if len(rows) == 12 and rows.complete.all()]
    if not complete_years:
        return None
    full = months[months.year.isin(complete_years)]
    typical = full.groupby("month").agg(kwh=("kwh", "mean"), H=("H", "mean"), R=("R", "mean"))
    annual = full.groupby("year").kwh.sum()
    return {"monthly": [{"month": int(m), "kwh_per_kw": float(r.kwh), "ghi_kwh_m2": float(r.H), "precip_mm": float(r.R)}
                        for m, r in typical.iterrows()],
            "annual_kwh_per_kw": float(annual.mean()),
            "annual_by_year": [{"year": int(y), "kwh_per_kw": float(v)} for y, v in annual.items()],
            "years": complete_years}


def scaled(unit, capacity_kw, factor=1.):
    """``per_kw`` output for an installed capacity, with the validation band attached."""
    model = spec()
    if unit is None or model is None:
        return None
    validation = model["validation"]
    scale = capacity_kw * factor
    annual = unit["annual_kwh_per_kw"] * scale
    low, high = validation["annual_ratio_p10"], validation["annual_ratio_p90"]
    return {
        "model": model["id"], "model_label": model["label"], "formula": model["formula"], "terms": model["terms"],
        "coefficients": model["coefficients"], "fitted_on": model["fitted_on"], "source": model["source"],
        "validation": validation, "limits": model["limits"],
        "annual_kwh": annual, "annual_p10_kwh": annual * low, "annual_p90_kwh": annual * high,
        "monthly": [{"month": row["month"], "energy_kwh": row["kwh_per_kw"] * scale,
                     "p10_kwh": row["kwh_per_kw"] * scale * low, "p90_kwh": row["kwh_per_kw"] * scale * high,
                     "precip_mm": row["precip_mm"]} for row in unit["monthly"]],
        "annual_by_year": [{"year": row["year"], "energy_kwh": row["kwh_per_kw"] * scale} for row in unit["annual_by_year"]],
        "band_basis": f"발전소 단위 분리 검증 연간 실측/예측 비율의 P10–P90 (발전소-연 {validation['annual_samples']}건)",
    }
