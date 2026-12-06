"""농촌진흥청 농업기상 관측지점 일 자료(지점별 CSV ZIP) → 지점별 기상 요약 (지도 좌표 기상정보용).

일 자료 300MB를 서버에 두지 않고, 지점마다 월 평년값·연도별 합계·최근 12개월만 남긴
app/rda/stations.json.gz (수백 KB)를 만든다. 서버는 이 파일만 읽는다.

규칙
- 품질 표시 열에 해당 항목(일사·기온·풍속 등)이 적힌 날은 그 항목만 뺀다. 일사 35 MJ/㎡ 초과는 뺀다.
- 한 달 값은 그 항목의 유효한 날이 그 달 일수의 80% 이상일 때만 쓴다(합계는 유효일 평균 × 일수로 채움).
- 월 평년값 = 쓸 수 있는 해들의 그 달 값 평균(해 수를 함께 기록).

Usage:
    python scripts/build_rda_weather.py <농진청 ZIP> [저장 경로]
"""

import gzip
import io
import json
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path(__file__).resolve().parents[1] / "app" / "rda" / "stations.json.gz"
COLUMNS = {"평균기온(℃)": "temp", "최고기온(℃)": "temp_max", "최저기온(℃)": "temp_min", "평균습도(%)": "humidity",
           "평균풍속(m/s)": "wind", "일강수량(mm)": "precip", "일사합계(MJ/㎡)": "solar", "일조시간(hr)": "sunshine"}
SUMS = {"precip", "solar", "sunshine"}
FLAG_OF = {"temp": "기온", "temp_max": "기온", "temp_min": "기온", "humidity": "습도", "wind": "풍속",
           "precip": "강수", "solar": "일사", "sunshine": "일조"}
COVERAGE = .8
MAX_SUNSHINE = 14.8
# 국내 연 수평면 일사량은 대략 1,200~1,600 kWh/㎡. 이 범위를 크게 벗어나면 센서 이상일 수 있어 표시만 한다.
SOLAR_RANGE = (1150, 1700)


def _round(value, digits=1):
    return None if value is None or not np.isfinite(value) else round(float(value), digits)


def _monthly(frame):
    """(year, month) table of every variable; NaN where coverage is below 80%."""
    month = frame.index.to_period("M")
    days = pd.Series(frame.index.days_in_month, index=frame.index).groupby(month).first()
    table = {}
    for name in COLUMNS.values():
        grouped = frame[name].groupby(month)
        count, mean = grouped.count(), grouped.mean()
        value = mean * days if name in SUMS else mean
        table[name] = value.where(count >= days * COVERAGE)
    out = pd.DataFrame(table)
    out.index = out.index.to_timestamp()
    return out


def summarise(frame, meta):
    frame = frame.sort_index()
    flags = frame.pop("flag").fillna("")
    for name, word in FLAG_OF.items():
        frame.loc[flags.str.contains(word), name] = np.nan
    frame.loc[frame.solar > 35, "solar"] = np.nan
    frame.loc[frame.sunshine > MAX_SUNSHINE, "sunshine"] = np.nan  # 하루 가조시간(국내 최대 약 14.8시간) 초과
    frame["solar"] = frame.solar / 3.6  # MJ/㎡ → kWh/㎡
    monthly = _monthly(frame)
    normals = []
    for number in range(1, 13):
        rows = monthly[monthly.index.month == number]
        normals.append({"month": number, **{name: _round(rows[name].mean()) for name in COLUMNS.values()},
                        "years": {name: int(rows[name].notna().sum()) for name in ("temp", "precip", "solar")}})
    complete = {}
    for name in ("temp", "precip", "solar", "sunshine"):
        by_year = monthly[name].groupby(monthly.index.year)
        full = by_year.count() == 12
        values = (by_year.sum() if name in SUMS else by_year.mean())[full]
        complete[name] = {int(year): _round(value) for year, value in values.items()}
    years = sorted(set().union(*[set(v) for v in complete.values()]))
    last = frame.index.max()
    end = (last + pd.Timedelta(days=1)).to_period("M").to_timestamp() if last.is_month_end else last.to_period("M").to_timestamp()
    recent = monthly[(monthly.index < end) & (monthly.index >= end - pd.DateOffset(months=12))]

    def annual(name):
        values = [row[name] for row in normals]
        if any(value is None for value in values):
            return None
        return _round(sum(values) if name in SUMS else sum(values) / 12)

    solar = annual("solar")
    checks = []
    if solar is not None and not SOLAR_RANGE[0] <= solar <= SOLAR_RANGE[1]:
        checks.append(f"연 일사량 {solar:,.0f} kWh/㎡는 국내 일반 범위(약 {SOLAR_RANGE[0]:,}~{SOLAR_RANGE[1]:,})를 벗어나 "
                      "센서 이상일 수 있습니다. 기상청 관측값과 비교하세요.")
    return {**meta, "first_day": frame.index.min().date().isoformat(), "last_day": last.date().isoformat(),
            "checks": checks,
            "normals": normals, "annual": {name: annual(name) for name in COLUMNS.values()},
            "by_year": [{"year": year, **{name: complete[name].get(year) for name in complete}} for year in years],
            "recent": [{"month": stamp.strftime("%Y-%m"), **{name: _round(row[name]) for name in COLUMNS.values()}}
                       for stamp, row in recent.iterrows()]}


def read(raw):
    frame = pd.read_csv(io.BytesIO(raw), encoding="utf-8-sig", dtype={"지점코드": str})
    meta = {"id": str(frame["지점코드"].iloc[0]), "name": str(frame["지점명"].iloc[0]), "province": str(frame["도명"].iloc[0]),
            "latitude": float(frame["위도"].iloc[0]), "longitude": float(frame["경도"].iloc[0]),
            "altitude_m": _round(pd.to_numeric(frame["고도(m)"], errors="coerce").iloc[0], 0)}
    data = pd.DataFrame({short: pd.to_numeric(frame[long], errors="coerce") for long, short in COLUMNS.items()})
    data["flag"] = frame.get("결측·품질 표시", pd.Series("", index=frame.index)).astype("string")
    data.index = pd.to_datetime(frame["일자"])
    return summarise(data[~data.index.duplicated(keep="last")], meta)


def main(argv):
    if len(argv) not in (2, 3):
        raise SystemExit(__doc__)
    target = Path(argv[2]) if len(argv) == 3 else OUT
    stations = []
    with zipfile.ZipFile(argv[1]) as archive:
        for info in archive.infolist():
            if info.filename.startswith("농진청기상일자료_") and info.filename.endswith(".csv"):
                stations.append(read(archive.read(info)))
    stations.sort(key=lambda row: row["id"])
    payload = {"source": "농촌진흥청 농업기상정보서비스(농업날씨365) 농업기상관측자료 일 자료, https://weather.rda.go.kr",
               "collected": "2026-11-30", "stations": stations,
               "notes": ["값은 관측 원본(보정·보간 없음). 품질 표시가 붙은 값과 일사 35 MJ/㎡ 초과는 뺐습니다.",
                         "한 달 값은 유효한 날이 80% 이상일 때만 씁니다. 일사량은 센서 결측·이상이 섞여 기상청 값과 비교가 필요합니다."]}
    target.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(target, "wt", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    print(f"농진청 관측지점 {len(stations)}곳 요약 → {target} ({target.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main(sys.argv)
