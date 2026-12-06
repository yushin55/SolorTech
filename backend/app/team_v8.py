"""팀 v8 예측식을 분석에 연결한다.

계산은 ``app.v8.solartech_pv_forecast`` (팀 원본 코드)의 함수를 그대로 쓴다.
서버에서 달라지는 점은 세 가지다.

* 관측 자료: 33개 관측소 ZIP을 서버가 켜질 때마다 읽으면 메모리가 230MB 넘게
  늘어나 512MB 무료 서버에 맞지 않는다. ``scripts/build_v8_weather.py``
  등으로 필요한 열만 뽑은 numpy 파일(4MB, 96개 ASOS 중 일사 자료가 있는 88곳, ``app/v8/observations.npz``)만 읽는다. parquet은
  읽을 때 pyarrow 메모리 풀이 30MB 넘게 남아 쓰지 않는다.
* 관측소 선택: 같은 달 자료가 ``min_history_years`` (기본 10)년 이상인 가장
  가까운 관측소. 원본 기본값(3)은 최근 관측을 시작한 관측소를 골라 몇 년치
  평균만 쓰게 된다.
* 예상 범위: 후보지 설비를 고정하고 과거 12개월 기상을 기간별로 넣어 기간마다
  12개월 발전량을 하나씩 구한 뒤, 그 분포의 P90(보수적)~P10(낙관적)을 보여 준다.
"""

import json
import os
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .v8 import solartech_pv_forecast as v8

SPEC_FILE = Path(__file__).with_name("team_v8.json")
# 기상청 공개 관측자료(ASOS 33곳 + 63곳 일자료)를 변환한 파일을 코드에 함께 둔다(4MB).
# 빌드 때 데이터 레포에서 새로 만든 파일(data/v8)이 있으면 그것을 먼저 쓴다.
BUNDLED_FILE = Path(__file__).with_name("v8") / "observations.npz"
BUILT_FILE = Path(__file__).resolve().parents[1] / "data" / "v8" / "observations.npz"
DATA_FILE = Path(os.getenv("V8_WEATHER_FILE") or (BUILT_FILE if BUILT_FILE.exists() else BUNDLED_FILE))
SEASON_OF = {month: season for season, months in
             {"spring": (3, 4, 5), "summer": (6, 7, 8), "autumn": (9, 10, 11), "winter": (12, 1, 2)}.items()
             for month in months}
MIN_PERIODS = 5  # 범위를 보여 줄 최소 기간 수
RANGE_LABEL = "과거 관측소 기상으로 시뮬레이션한 신규 후보지의 12개월 예상 발전량 범위"


@lru_cache(maxsize=1)
def spec():
    return json.loads(SPEC_FILE.read_text(encoding="utf-8"))


def compact(frame):
    """``v8._load_weather`` 결과에서 계산에 쓰는 열만 남긴 배열과 관측소 이름."""
    frame = frame.dropna(subset=v8.WEATHER_COLS).sort_values(["station_id", "date"])
    arrays = {"station_id": frame.station_id.to_numpy("int16"),
              "date": pd.to_datetime(frame.date).to_numpy("datetime64[D]").astype("int32")}
    for column in v8.WEATHER_COLS:
        arrays[column] = frame[column].to_numpy("float32")
    names = frame.groupby("station_id").station_name.agg(lambda s: s.dropna().iloc[-1] if s.notna().any() else None)
    return arrays, {str(int(k)): v for k, v in names.items() if v}


def write(frame, path=None):
    path = Path(path or BUILT_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    arrays, names = compact(frame)
    np.savez_compressed(path, **arrays, names=np.array(json.dumps(names, ensure_ascii=False)))
    return arrays


def _table(path):
    with np.load(path) as data:
        names = json.loads(str(data["names"]))
        table = pd.DataFrame({"station_id": data["station_id"].astype(int),
                              "date": pd.to_datetime(data["date"].astype("datetime64[D]"))})
        for column in v8.WEATHER_COLS:
            table[column] = data[column].astype(float)
    return table, names


def _complete_months(table, first_year):
    """관측소별 ``v8._complete_months`` 와 같은 결과(날이 하나도 빠지지 않은 달만)를 numpy로 한 번에 만든다.

    원본은 관측소·달마다 pandas로 묶어 88곳에 10초 넘게 걸렸다(무료 서버에서는 그 몇 배).
    """
    table = table.dropna(subset=v8.WEATHER_COLS)
    table = table[table.date.dt.year >= first_year].sort_values(["station_id", "date"])
    stations = table.station_id.to_numpy()
    dates = table.date.to_numpy("datetime64[D]")
    month_index = dates.astype("datetime64[M]")
    values = table[v8.WEATHER_COLS].to_numpy(float)
    keys = stations.astype(np.int64) * 100000 + month_index.astype(np.int64)
    starts = np.flatnonzero(np.r_[True, keys[1:] != keys[:-1]])
    ends = np.r_[starts[1:], len(keys)]
    result = {}
    for start, end in zip(starts, ends):
        month = month_index[start]
        days = int(((month + 1).astype("datetime64[D]") - month.astype("datetime64[D]")).astype(int))
        if end - start != days:
            continue  # 날짜 중복은 빌드 때 없앴으므로 개수가 같으면 모든 날이 있다
        year, number = int(str(month)[:4]), int(str(month)[5:7])
        last = (month + 1).astype("datetime64[D]") - 1
        result.setdefault(int(stations[start]), []).append(
            v8._HistoricalMonth(year, number, last.astype(object), values[start:end].copy()))
    return {station: tuple(months) for station, months in result.items()}


@lru_cache(maxsize=1)
def forecaster():
    """팀 ``PVForecaster`` 객체 (ZIP 대신 빌드 때 만든 작은 파일에서). 자료가 없으면 None."""
    if not DATA_FILE.exists():
        return None
    model_spec = spec()
    table, names = _table(DATA_FILE)
    model = v8.PVForecaster.__new__(v8.PVForecaster)
    model.coefficients = v8.Coefficients(**model_spec["coefficients"])
    model.lookback_years = int(model_spec["lookback_years"])
    model.min_history_months = int(model_spec["min_history_years"])
    model.station_coords = dict(v8.STATION_COORDS)
    model.histories = {}
    # 예측에는 최근 lookback_years 년의 같은 달만 쓰이므로 그보다 오래된 달은 메모리에 두지 않는다.
    # 같은 달이 기준 연수에 못 미치는 관측소도 어차피 고를 수 없으니 뺀다(관측소 88곳 → 메모리 절약).
    first_year = datetime.now(ZoneInfo(v8.TZ)).year - model.lookback_years - 1
    for station_id, months in _complete_months(table, first_year).items():
        if int(station_id) not in model.station_coords:
            continue
        counts = np.bincount([row.month for row in months], minlength=13)[1:]
        if months and counts.min() >= model.min_history_months:
            model.histories[int(station_id)] = (names.get(str(int(station_id)), str(int(station_id))), months)
    return model if model.histories else None


def _station(model, latitude, longitude, cutoff):
    """원본 ``predict`` 와 같은 순서: 가까운 관측소부터, 12개월 모두 기준 연수 이상인 첫 곳."""
    first_year = cutoff.year - model.lookback_years
    distances = sorted((v8._distance_km(latitude, longitude, model.station_coords[sid]), sid) for sid in model.histories)
    for distance, station_id in distances:
        name, history = model.histories[station_id]
        analogs = {month: [] for month in range(1, 13)}
        for observed in history:
            if observed.end < cutoff and observed.year >= first_year:
                analogs[observed.month].append(observed)
        analogs = {m: rows[-model.lookback_years:] for m, rows in analogs.items()}
        if all(len(rows) >= model.min_history_months for rows in analogs.values()):
            return station_id, name, distance, analogs
    return None


def forecast(latitude, longitude, capacity_kw, tilt, azimuth, seasonal_tilts=None, factor=1., as_of=None):
    """다음 달부터 12개월 예측. 자료나 조건이 맞지 않으면 None."""
    model = forecaster()
    if model is None or capacity_kw <= 0:
        return None
    cutoff = as_of or datetime.now(ZoneInfo(v8.TZ)).date()
    if isinstance(cutoff, str):
        cutoff = date.fromisoformat(cutoff)
    chosen = _station(model, latitude, longitude, cutoff)
    if chosen is None:
        return None
    station_id, station_name, distance, analogs = chosen
    start = pd.Period(cutoff, freq="M") + 1
    months = pd.period_range(start, periods=12, freq="M")
    days = pd.date_range(start.start_time, months[-1].end_time.normalize(), freq="D")
    tilt_of = {m: float((seasonal_tilts or {}).get(SEASON_OF[m], tilt)) for m in range(1, 13)}
    ratios = {value: pd.Series(v8._clear_sky_ratio(days, latitude, longitude, value, float(azimuth) % 360), index=days)
              for value in sorted(set(tilt_of.values()))}

    monthly, by_period = [], {}
    for month in months:
        history = analogs[month.month]
        weather = np.stack([row.for_target(month.days_in_month) for row in history])
        ratio = ratios[tilt_of[month.month]].loc[month.start_time:month.end_time].to_numpy()
        energy = v8._daily_kwh(capacity_kw, weather, ratio, model.coefficients).sum(axis=1) * factor
        for row, value in zip(history, energy):
            by_period.setdefault(month.year - row.year, {})[str(month)] = float(value)
        monthly.append({
            "period": str(month), "month": month.month, "energy_kwh": float(energy.mean()),
            "conservative_kwh": float(np.percentile(energy, 10)), "optimistic_kwh": float(np.percentile(energy, 90)),
            "temp_air": float(weather[..., 0].mean()), "ghi_kwh_m2": float(weather[..., 1].sum(axis=1).mean()),
            "precip_mm": float(weather[..., 2].sum(axis=1).mean()), "sunshine_ratio": float(weather[..., 3].mean()),
            "tilt": tilt_of[month.month], "years": [row.year for row in history],
        })

    # 기간 = 과거 연속 12개월 기상 묶음 (예: 2024-12~2025-11). 12개월이 다 있는 기간만.
    periods = []
    for shift, values in sorted(by_period.items()):
        if len(values) == 12:
            first = months[0] - 12 * shift
            periods.append({"period": f"{first} ~ {first + 11}", "energy_kwh": sum(values.values())})
    annual = sum(row["energy_kwh"] for row in monthly)
    totals = np.array([row["energy_kwh"] for row in periods])
    has_range = len(totals) >= MIN_PERIODS
    model_spec = spec()
    lat, lon = model.station_coords[station_id]
    return {
        "model": model_spec["id"], "model_label": model_spec["label"], "formula": model_spec["formula"],
        "terms": model_spec["terms"], "coefficients": model_spec["coefficients"], "fitted_on": model_spec["fitted_on"],
        "source": model_spec["source"], "validation": model_spec["validation"], "limits": model_spec["limits"],
        "as_of": cutoff.isoformat(), "period": f"{months[0]} ~ {months[-1]}",
        "station": {"id": int(station_id), "name": station_name, "distance_km": round(distance, 1),
                    "latitude": lat, "longitude": lon, "min_history_years": model.min_history_months,
                    "latest_day": max(row.end for rows in analogs.values() for row in rows).isoformat()},
        "annual_kwh": annual,
        "annual_conservative_kwh": float(np.percentile(totals, 10)) if has_range else None,
        "annual_optimistic_kwh": float(np.percentile(totals, 90)) if has_range else None,
        "periods": periods, "range_label": RANGE_LABEL,
        "range_basis": (f"과거 관측소 기상 {len(periods)}개 기간(연속 12개월)을 후보지 설비에 넣은 결과의 "
                        "P90(보수적)~P10(낙관적)" if has_range else "기간이 적어 범위를 계산하지 않았습니다."),
        "monthly": monthly,
    }
