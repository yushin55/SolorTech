"""SolarTech 후보지 12개월 발전량(kWh) 예측 · 웹 백엔드용.

Python 3.10+. 설치: python -m pip install "numpy<3" "pandas>=2.1,<4" pvlib==0.13.1 tzdata
서버 시작 시 기상정보 수집 및 정리 폴더의 33개관측소 ZIP을 한 번 읽습니다.
폴더 경로 또는 압축을 푼 CSV도 사용 가능합니다. 날짜가 있는 관측 일자료가 필요합니다.

    from solartech_pv_forecast import PVForecaster
    model = PVForecaster("/data/기상정보 수집 및 정리/33개관측소.zip")
    result = model.predict(latitude=37.46, longitude=126.65,
                           capacity_kw=1000, tilt_deg=25, azimuth_deg=180)
    # result["monthly"]: 다음 달부터 12개 행, result["annual_kwh"]: 12개월 합계

CLI: python solartech_pv_forecast.py WEATHER_ZIP --lat 37.46 --lon 126.65
     --capacity-kw 1000 --tilt-deg 25 --azimuth-deg 180 --start-month 2026-12
북=0°, 동=90°, 남=180°, 서=270°. 경사각은 수평면 기준. 후보지 설비용량(kW)과
설계 경사각(°)을 입력합니다. 방위각을 생략할 경우 정남향 가정을 응답에 표시합니다.

기상은 계절 전망의 앙상블 개념을 참고한 관측 기반 평년 전망입니다. 최근 20년
중 같은 달의 완전한 일자료 묶음을 사용해, 시나리오별 일 발전량을 먼저 계산합니다.
강수와 일사량의 일별 조합을 유지한 채 월 합계의 평균을 예측값으로 반환합니다.
https://www.ecmwf.int/en/forecasts/documentation-and-support/seasonal

출처: SolarTech_시간별일사량_각도환산_LOSO_1127.ipynb의 '기존 환산 + 흐린 날 가중치'.
13.715%는 관측 기상으로 검증한 1,958개 완전 발전소·월의 LOSO WAPE입니다.
미래 기상 입력의 발전량 오차는 별도 검증 대상입니다. 온도는 기상 전망에 출력되며
선택된 발전량식의 온도 보정계수는 1입니다.

E_day = capacity_kW × q_h × scale × (POA_clear / GHI_clear)^w × (1 + R_mm)^(beta0 + beta1 × q_h).
q_h = 관측 수평면 일누적 일사량(kWh/m²) / STC 일사강도(1 kW/m²).
w = cloudy_weight if 일조율 < 0.30 else 1. R_mm은 당일 강수량의 mm 수치입니다.
"""

from __future__ import annotations

import argparse
import calendar
from dataclasses import asdict, dataclass
from datetime import date, datetime
from io import BytesIO
from itertools import product
import json
from math import asin, cos, isfinite, radians, sin, sqrt
from pathlib import Path
import re
import unicodedata
from zoneinfo import ZoneInfo
from zipfile import ZipFile

import numpy as np
import pandas as pd


TZ = "Asia/Seoul"
STC_KW_M2 = 1.0
CLOUDY_THRESHOLD = 0.30
WEATHER_COLS = ["temperature_c", "ghi_kwh_m2", "rain_mm", "sunshine_ratio"]

# 실험 노트북 STATION_COORDS. 보유 일자료 안에 있는 관측소만 후보가 됩니다.
STATION_COORDS: dict[int, tuple[float, float]] = {
    90: (38.25085, 128.56473), 93: (37.94738, 127.75443), 95: (38.14787, 127.30420),
    98: (37.90188, 127.06070), 99: (37.88589, 126.76648), 100: (37.67713, 128.71834),
    101: (37.90262, 127.73570), 102: (37.97396, 124.71237), 104: (37.80456, 128.85535),
    105: (37.75147, 128.89099), 106: (37.50709, 129.12433), 108: (37.57142, 126.96580),
    112: (37.47772, 126.62490), 114: (37.33749, 127.94659), 115: (37.48129, 130.89864),
    119: (37.25746, 126.98300), 121: (37.18126, 128.45743), 127: (36.97045, 127.95250),
    129: (36.77658, 126.49390), 130: (36.99176, 129.41278), 131: (36.63924, 127.44066),
    133: (36.37199, 127.37210), 135: (36.22025, 127.99458), 136: (36.57293, 128.70734),
    137: (36.40837, 128.15741), 138: (36.03201, 129.38002), 140: (36.00530, 126.76135),
    143: (35.87797, 128.65295), 146: (35.84092, 127.11718), 152: (35.58237, 129.33469),
    155: (35.17019, 128.57281), 156: (35.17294, 126.89156), 159: (35.10468, 129.03203),
    162: (34.84541, 128.43561), 165: (34.81732, 126.38151), 168: (34.73929, 127.74063),
    169: (34.68719, 125.45105), 170: (34.39590, 126.70182), 172: (35.34824, 126.59900),
    174: (35.02040, 127.36940), 177: (36.65759, 126.68772), 181: (36.63994, 127.38458),
    184: (33.51411, 126.52969), 185: (33.29382, 126.16283), 188: (33.38677, 126.88020),
    189: (33.24616, 126.56530), 192: (35.16378, 128.04004), 201: (37.70739, 126.44634),
    202: (37.48863, 127.49446), 203: (37.26399, 127.48421), 211: (38.05991, 128.16810),
    212: (37.68360, 127.88043), 216: (37.17038, 128.98929), 217: (37.38071, 128.67313),
    221: (37.15928, 128.19434), 226: (36.48761, 127.73415), 232: (36.76217, 127.29282),
    235: (36.32724, 126.55744), 236: (36.27242, 126.92079), 238: (36.10563, 127.48175),
    239: (36.48522, 127.24438), 243: (35.72961, 126.71657), 244: (35.61203, 127.28556),
    245: (35.56333, 126.83904), 247: (35.42130, 127.39652), 248: (35.65696, 127.52031),
    252: (35.28366, 126.47784), 253: (35.22981, 128.89075), 254: (35.37131, 127.12860),
    255: (35.22655, 128.67260), 257: (35.30737, 129.02010), 258: (34.76335, 127.21226),
    259: (34.64457, 126.78408), 260: (34.68886, 126.91951), 261: (34.55375, 126.56907),
    262: (34.61826, 127.27572), 263: (35.32258, 128.28812), 264: (35.51138, 127.74538),
    266: (34.94340, 127.69140), 268: (34.47296, 126.25846), 271: (36.94361, 128.91449),
    272: (36.87183, 128.51688), 273: (36.62727, 128.14879), 276: (36.43510, 129.04005),
    277: (36.53337, 129.40926), 278: (36.35610, 128.68864), 279: (36.13055, 128.32056),
    281: (35.97742, 128.95140), 283: (35.81747, 129.20123), 284: (35.66739, 127.90990),
    285: (35.56505, 128.16994), 288: (35.49147, 128.74413), 289: (35.41300, 127.87910),
    294: (34.88818, 128.60458), 295: (34.81662, 127.92641), 296: (35.21778, 128.96024),
}


@dataclass(frozen=True)
class Coefficients:
    scale: float
    beta0: float
    beta1_per_hour: float
    cloudy_weight: float

    def __post_init__(self) -> None:
        scale = _number("scale", self.scale, 0, float("inf"))
        if scale == 0:
            raise ValueError("scale must be positive")
        _number("beta0", self.beta0, -0.50, 0.50)
        _number("beta1_per_hour", self.beta1_per_hour, -0.10, 0.10)
        _number("cloudy_weight", self.cloudy_weight, 0, 1)


def _number(name: str, value: float, minimum: float, maximum: float) -> float:
    value = float(value)
    if not isfinite(value) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be finite and in [{minimum}, {maximum}]")
    return value


# 운영 계수는 노트북과 같은 공통 표본 28개 발전소, 79,345 발전소·일 전체로 재학습했습니다.
DEFAULT_COEFFICIENTS = Coefficients(
    scale=0.7052742054862867,
    beta0=-0.06640625,
    beta1_per_hour=0.012890625000000001,
    cloudy_weight=0.50,
)


def _header(name: str) -> str:
    return re.sub(r"[^a-z0-9가-힣]", "", unicodedata.normalize("NFKC", str(name)).casefold())


def _column(columns: dict[str, str], *aliases: str) -> str | None:
    return next((columns[_header(alias)] for alias in aliases if _header(alias) in columns), None)


def _read_csv(data: bytes) -> pd.DataFrame | None:
    for encoding in ("utf-8-sig", "cp949", "euc-kr"):
        try:
            return pd.read_csv(BytesIO(data), encoding=encoding, low_memory=False)
        except UnicodeDecodeError:
            continue
        except pd.errors.EmptyDataError:
            return None
    return None


def _number_series(series: pd.Series) -> pd.Series:
    return pd.to_numeric(
        series.astype("string").str.strip().str.replace(",", "", regex=False), errors="coerce"
    ).astype(float).replace([np.inf, -np.inf], np.nan)


def _weather_frame(data: bytes) -> pd.DataFrame | None:
    csv = _read_csv(data)
    if csv is None:
        return None
    headers = {_header(col): col for col in csv.columns}
    aliases = {
        "date": ("일자", "날짜", "관측일자", "date"),
        "station_id": ("관측소번호", "관측소ID", "지점번호", "지점", "station_id"),
        "station_name": ("관측소명", "지점명", "관측소 지역명", "station_name"),
        "temperature_c": ("평균기온(℃)", "일평균기온(℃)", "일평균외기온도_C", "temperature_c"),
        "ghi_kwh_m2": ("일사합계(MJ/㎡)", "합계 일사량(MJ/m2)", "일사량(MJ/m2)",
                       "일사합계(kWh/m2)", "일사량(kWh/m2)", "ghi_kwh_m2"),
        "rain_mm": ("일강수량(mm)", "합계 강수량(mm)", "일강수량 합계(mm)", "강수량(mm)", "rain_mm"),
    }
    cols = {key: _column(headers, *names) for key, names in aliases.items()}
    sun_ratio = _column(headers, "일조율", "sunshine_ratio")
    sun = _column(headers, "일조시간(hr)", "일조시간(h)", "합계 일조시간(hr)", "일조합(hr)")
    daylight = _column(headers, "가조시간(hr)", "가조시간(h)", "가조시간")
    if any(col is None for col in cols.values()) or (sun_ratio is None and (sun is None or daylight is None)):
        return None

    date_text = csv[cols["date"]].astype("string").str.strip()
    normalized = date_text.str.replace(r"^(\d{4})(\d{2})(\d{2})$", r"\1-\2-\3", regex=True)
    daily_only = normalized.str.fullmatch(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}", na=False)
    dates = pd.to_datetime(normalized.where(daily_only), format="mixed", errors="coerce")
    station = _number_series(csv[cols["station_id"]])
    temperature = _number_series(csv[cols["temperature_c"]])
    ghi = _number_series(csv[cols["ghi_kwh_m2"]])
    if "mj" in _header(cols["ghi_kwh_m2"]):
        ghi = ghi / 3.6
    rain = _number_series(csv[cols["rain_mm"]])
    if sun_ratio is not None:
        sunshine = _number_series(csv[sun_ratio])
    else:
        hours = _number_series(csv[sun])
        possible = _number_series(csv[daylight])
        sunshine = hours / possible.where(possible.gt(0) & possible.le(24))
    valid = station.gt(0) & station.mod(1).eq(0) & dates.notna()
    return pd.DataFrame({
        "date": dates,
        "station_id": station,
        "station_name": csv[cols["station_name"]].astype("string").str.strip().replace("", pd.NA),
        "temperature_c": temperature.where(temperature.between(-70, 65)),
        "ghi_kwh_m2": ghi.where(ghi.ge(0)),
        "rain_mm": rain.where(rain.ge(0)),
        "sunshine_ratio": sunshine.where(sunshine.between(0, 1)),
    }).loc[valid]


def _load_weather(path: Path) -> pd.DataFrame:
    if path.is_dir():
        files = sorted(p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in {".csv", ".zip"})
    else:
        files = [path]
    frames = []
    for file in files:
        if file.suffix.lower() == ".zip":
            with ZipFile(file) as archive:
                members = [m for m in archive.infolist() if not m.is_dir() and m.filename.lower().endswith(".csv")]
                for member in members:
                    frame = _weather_frame(archive.read(member))
                    if frame is not None and not frame.empty:
                        frames.append(frame)
        elif file.suffix.lower() == ".csv":
            frame = _weather_frame(file.read_bytes())
            if frame is not None and not frame.empty:
                frames.append(frame)
        else:
            raise ValueError(f"Expected observed daily CSV, ZIP or directory: {path}")
    if not frames:
        raise ValueError(f"기온·일사·강수·일조율(또는 일조/가조 시간)을 갖춘 관측 일자료가 없습니다. {path}")

    raw = pd.concat(frames, ignore_index=True)
    raw["station_id"] = raw["station_id"].astype(int)
    grouped = raw.groupby(["station_id", "date"], sort=True)
    values = grouped[WEATHER_COLS].first()
    # 중복 관측이 서로 다르면 해당 일자·변수를 결측으로 취급합니다.
    values = values.mask(grouped[WEATHER_COLS].nunique().gt(1))
    values["station_name"] = grouped["station_name"].first()
    return values.reset_index()


def _distance_km(latitude: float, longitude: float, coords: tuple[float, float]) -> float:
    phi, station_phi = radians(latitude), radians(coords[0])
    dphi, dlambda = station_phi - phi, radians(coords[1] - longitude)
    term = sin(dphi / 2)**2 + cos(phi) * cos(station_phi) * sin(dlambda / 2)**2
    return 6371.0088 * 2 * asin(sqrt(min(1.0, term)))


def _clear_sky_ratio(
    dates: pd.DatetimeIndex, latitude: float, longitude: float, tilt: float, azimuth: float,
) -> np.ndarray:
    import pvlib

    # 실험과 동일하게 KST 매 시간의 중간(00:30~23:30)을 사용합니다.
    minutes = np.tile(np.arange(24) * 60 + 30, len(dates))
    times = pd.DatetimeIndex(
        np.repeat(dates.to_numpy(dtype="datetime64[ns]"), 24) + minutes.astype("timedelta64[m]")
    ).tz_localize(TZ)
    location = pvlib.location.Location(latitude, longitude, tz=TZ)
    sun = location.get_solarposition(times)
    clear = location.get_clearsky(times, model="ineichen", solar_position=sun)
    poa = pvlib.irradiance.get_total_irradiance(
        surface_tilt=tilt, surface_azimuth=azimuth, solar_zenith=sun["apparent_zenith"],
        solar_azimuth=sun["azimuth"], dni=clear["dni"], ghi=clear["ghi"],
        dhi=clear["dhi"], model="isotropic",
    )["poa_global"]
    horizontal = clear["ghi"].to_numpy().reshape(-1, 24).sum(axis=1)
    plane = poa.to_numpy().reshape(-1, 24).sum(axis=1)
    if np.any(horizontal <= 0) or not np.isfinite(plane).all():
        raise ValueError("후보지의 일별 경사면/수평면 일사량 비율을 계산할 수 없습니다.")
    return plane / horizontal


def _daily_kwh(
    capacity_kw: float, weather: np.ndarray, angle_ratio: np.ndarray, coefficients: Coefficients,
) -> np.ndarray:
    _, ghi, rain, sunshine = np.moveaxis(weather, -1, 0)
    q = ghi / STC_KW_M2
    exponent = np.where(sunshine < CLOUDY_THRESHOLD, coefficients.cloudy_weight, 1.0)
    angle_factor = np.power(angle_ratio, exponent)
    rain_factor = np.exp((coefficients.beta0 + coefficients.beta1_per_hour * q) * np.log1p(rain))
    energy = capacity_kw * q * coefficients.scale * angle_factor * rain_factor
    if not np.isfinite(energy).all():
        raise ValueError("계산한 발전량이 유한하지 않습니다. 입력 용량과 기상자료를 확인하세요.")
    return energy


def fit_coefficients(hourly_common: pd.DataFrame) -> Coefficients:
    """1127 노트북 11번 셀의 hourly_common으로 전체 재학습합니다.

    컬럼: 실제발전량_kWh, 이론발전량_kWh, 경사면_수평면_비율, 일조율,
    일강수량_mm, 강수식_q_시간. 반환값을 PVForecaster(..., coefficients=...)에 전달합니다.
    기존 실험 순서대로 기본 경사면에 배율·강수를 먼저 맞추고, 흐린 날 지수를 학습합니다.
    """
    columns = [
        "실제발전량_kWh", "이론발전량_kWh", "경사면_수평면_비율",
        "일조율", "일강수량_mm", "강수식_q_시간",
    ]
    values = hourly_common[columns].to_numpy(dtype=float)
    if not len(values) or not np.isfinite(values).all() or (values < 0).any():
        raise ValueError("보정계수 학습에 결측 없는 비음수 공통 표본이 필요합니다.")
    actual, theoretical, angle_ratio, sunshine, rain, q = values.T
    if (sunshine > 1).any():
        raise ValueError("일조율은 0부터 1까지의 비율입니다.")
    base = theoretical * angle_ratio
    actual_total = actual.sum()
    if actual_total <= 0 or base.sum() <= 0:
        raise ValueError("실제 발전량과 경사면 기준 발전량의 합계가 양수여야 합니다.")
    log_rain = np.log1p(rain)
    features = np.column_stack([log_rain, q * log_rain])
    low, high = np.array([[-0.50, 0.50], [-0.10, 0.10]]).T
    step = (high - low) / 4
    grids = [np.unique(np.r_[np.linspace(lo, hi, 5), 0.0]) for lo, hi in zip(low, high)]
    best_score = (np.inf, np.inf)
    best_beta = np.zeros(2)
    best_scale = actual_total / base.sum()
    for level in range(8):
        if level:
            step /= 2
            grids = np.clip(best_beta[:, None] + step[:, None] * [-1, 0, 1], low[:, None], high[:, None])
        for candidate in product(*grids):
            beta = np.asarray(candidate)
            adjusted = base * np.exp(np.einsum("ij,j->i", features, beta))
            scale = actual_total / adjusted.sum()
            score = (np.abs(actual - scale * adjusted).sum(), np.abs(beta).sum())
            if score < best_score:
                best_score, best_beta, best_scale = score, beta, scale

    cloudy = sunshine < CLOUDY_THRESHOLD
    without_angle = best_scale * theoretical[cloudy] * np.exp(features[cloudy] @ best_beta)
    weight = min(np.linspace(1.0, 0.0, 21), key=lambda w: np.abs(
        actual[cloudy] - without_angle * np.power(angle_ratio[cloudy], w)
    ).sum())
    return Coefficients(float(best_scale), float(best_beta[0]), float(best_beta[1]), float(weight))


@dataclass(frozen=True)
class _HistoricalMonth:
    year: int
    month: int
    end: date
    values: np.ndarray

    def for_target(self, target_days: int) -> np.ndarray:
        if target_days <= len(self.values):
            return self.values[:target_days]
        # 평년 2월을 윤년 2월에 대응시킬 때 2/28 관측 조합을 하루 더 사용합니다.
        return np.concatenate([self.values, self.values[-1:]], axis=0)


def _complete_months(history: pd.DataFrame) -> tuple[_HistoricalMonth, ...]:
    valid = history.dropna(subset=WEATHER_COLS)
    months = []
    for period, group in valid.groupby(valid["date"].dt.to_period("M"), sort=True):
        if len(group) == period.days_in_month:
            ordered = group.sort_values("date")[WEATHER_COLS].to_numpy(dtype=float)
            months.append(_HistoricalMonth(period.year, period.month, period.end_time.date(), ordered))
    return tuple(months)


class PVForecaster:
    """관측 파일을 서버 시작 시 읽고, 요청마다 후보지와 12개월을 계산합니다."""

    def __init__(
        self, weather_path: str | Path, *,
        coefficients: Coefficients | None = None,
        station_coords: dict[int, tuple[float, float]] | None = None,
        lookback_years: int = 20,
        min_history_months: int = 3,
    ) -> None:
        if type(lookback_years) is not int or type(min_history_months) is not int:
            raise ValueError("lookback_years and min_history_months must be integers")
        if not 1 <= min_history_months <= lookback_years <= 100:
            raise ValueError("Expected 1 <= min_history_months <= lookback_years <= 100")
        self.coefficients = coefficients if coefficients is not None else DEFAULT_COEFFICIENTS
        self.lookback_years = lookback_years
        self.min_history_months = min_history_months
        self.station_coords = dict(STATION_COORDS if station_coords is None else station_coords)
        stations = _load_weather(Path(weather_path))
        self.histories = {}
        for station_id, history in stations.groupby("station_id", sort=True):
            if station_id not in self.station_coords:
                continue
            lat, lon = self.station_coords[station_id]
            self.station_coords[station_id] = (
                _number("station latitude", lat, -90, 90), _number("station longitude", lon, -180, 180)
            )
            names = history["station_name"].dropna()
            name = str(names.iloc[-1]) if len(names) else str(station_id)
            self.histories[int(station_id)] = (name, _complete_months(history))
        if not self.histories:
            raise ValueError("관측 일자료에 좌표가 알려진 관측소가 없습니다.")

    def predict(
        self, *, latitude: float, longitude: float, capacity_kw: float, tilt_deg: float,
        azimuth_deg: float | None = None, start_month: str | None = None,
        as_of: date | str | None = None,
    ) -> dict:
        """JSON 응답을 반환합니다. as_of는 KST 기준일이며 당일 관측값은 제외합니다."""
        lat = _number("latitude", latitude, 33, 39)
        lon = _number("longitude", longitude, 124, 132)
        capacity = _number("capacity_kw", capacity_kw, 0, float("inf"))
        if capacity == 0:
            raise ValueError("capacity_kw must be positive")
        tilt = _number("tilt_deg", tilt_deg, 0, 90)
        azimuth = 180.0 if azimuth_deg is None else _number("azimuth_deg", azimuth_deg, 0, 360) % 360
        cutoff = (
            datetime.now(ZoneInfo(TZ)).date() if as_of is None else
            date.fromisoformat(as_of) if isinstance(as_of, str) else as_of
        )
        if isinstance(cutoff, datetime) or not isinstance(cutoff, date):
            raise ValueError("as_of must be a date in YYYY-MM-DD format")
        if start_month is not None and not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", start_month):
            raise ValueError("start_month must be in YYYY-MM format")
        start = pd.Period(start_month, freq="M") if start_month else pd.Period(cutoff, freq="M") + 1
        if start.start_time.date() < cutoff:
            raise ValueError("start_month must start on or after as_of")
        months = pd.period_range(start, periods=12, freq="M")
        first_year = cutoff.year - self.lookback_years
        # 가장 가까운 지점부터 확인합니다. 같은 지점으로 12개월을 모두 예측합니다.
        distances = sorted(
            (_distance_km(lat, lon, self.station_coords[station_id]), station_id)
            for station_id in self.histories
        )
        for distance, station_id in distances:
            station_name, history = self.histories[station_id]
            analogs = {month: [] for month in range(1, 13)}
            for observed in history:
                if observed.end < cutoff and observed.year >= first_year:
                    analogs[observed.month].append(observed)
            analogs = {m: rows[-self.lookback_years:] for m, rows in analogs.items()}
            if all(len(rows) >= self.min_history_months for rows in analogs.values()):
                break
        else:
            raise ValueError(
                f"12개월 모두에 유효한 과거 같은 달이 {self.min_history_months}개 이상인 관측소가 없습니다."
            )

        days = pd.date_range(start.start_time, months[-1].end_time.normalize(), freq="D")
        angle = pd.Series(_clear_sky_ratio(days, lat, lon, tilt, azimuth), index=days)
        monthly = []
        for month in months:
            history = analogs[month.month]
            weather = np.stack([row.for_target(month.days_in_month) for row in history])
            target_ratio = angle.loc[month.start_time:month.end_time].to_numpy()
            energy_by_year = _daily_kwh(capacity, weather, target_ratio, self.coefficients).sum(axis=1)
            monthly.append({
                "month": str(month),
                "predicted_kwh": round(float(energy_by_year.mean()), 3),
                "mean_temperature_c": round(float(weather[..., 0].mean()), 3),
                "horizontal_irradiation_kwh_m2": round(float(weather[..., 1].sum(axis=1).mean()), 3),
                "rainfall_mm": round(float(weather[..., 2].sum(axis=1).mean()), 3),
                "mean_sunshine_ratio": round(float(weather[..., 3].mean()), 4),
                "historical_years": [row.year for row in history],
                "feb29_proxy_years": (
                    [row.year for row in history if not calendar.isleap(row.year)]
                    if month.month == 2 and month.days_in_month == 29 else []
                ),
            })
        station_lat, station_lon = self.station_coords[station_id]
        return {
            "model": "solartech_1127_cloudy_angle_rain",
            "weather_model": "same_calendar_month_historical_ensemble",
            "as_of_kst": cutoff.isoformat(),
            "site": {
                "latitude": lat, "longitude": lon, "capacity_kw": capacity, "tilt_deg": tilt,
                "azimuth_deg": azimuth, "azimuth_assumed_south": azimuth_deg is None,
            },
            "station": {
                "id": station_id, "name": station_name, "distance_km": round(distance, 3),
                "latitude": station_lat, "longitude": station_lon,
                "latest_historical_day_used": max(row.end for rows in analogs.values() for row in rows).isoformat(),
                "nearer_stations_without_sufficient_history": [
                    other_id for other_distance, other_id in distances
                    if (other_distance, other_id) < (distance, station_id)
                ],
            },
            "coefficients": asdict(self.coefficients),
            "monthly": monthly,
            "annual_kwh": round(sum(row["predicted_kwh"] for row in monthly), 3),
            "experiment_reference": {
                "observed_weather_loso_monthly_wape_pct": 13.715,
                "complete_plant_months": 1958,
                "plant_count": 28,
                "forecast_weather_wape_pct": None,
            },
        }


def _main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("weather_path", help="관측 일자료 ZIP, CSV, 또는 기상정보 수집 및 정리 폴더")
    parser.add_argument("--lat", type=float, required=True)
    parser.add_argument("--lon", type=float, required=True)
    parser.add_argument("--capacity-kw", type=float, required=True)
    parser.add_argument("--tilt-deg", type=float, required=True)
    parser.add_argument("--azimuth-deg", type=float)
    parser.add_argument("--start-month")
    parser.add_argument("--as-of")
    parser.add_argument("--training-csv", help="선택 사항. 1127 노트북 hourly_common CSV로 계수 재학습")
    args = parser.parse_args()
    coefficients = fit_coefficients(pd.read_csv(args.training_csv, encoding="utf-8-sig")) if args.training_csv else None
    model = PVForecaster(args.weather_path, coefficients=coefficients)
    result = model.predict(
        latitude=args.lat, longitude=args.lon, capacity_kw=args.capacity_kw, tilt_deg=args.tilt_deg,
        azimuth_deg=args.azimuth_deg, start_month=args.start_month, as_of=args.as_of,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    _main()
