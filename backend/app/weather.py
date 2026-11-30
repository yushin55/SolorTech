"""Observed-history weather from the Open-Meteo Historical Weather API (ECMWF ERA5).

Reanalysis is gridded (≈0.1–0.25°), not a point pyranometer: it is the
key-free, nationwide record used here in place of KMA ASOS, whose API needs a
data.go.kr key. Values are cached per grid point and year as CSV so that the
same request never hits the network twice and analyses are reproducible.

Open-Meteo radiation is the mean of the *preceding* hour, so each timestamp is
an interval end; it is shifted back one hour to the engine's interval-start
convention. Wind is requested in m/s at 10 m.
"""

import base64
import logging
import os
import threading
import time
from collections import OrderedDict, deque
from datetime import date
from pathlib import Path

import httpx
import pandas as pd

from . import memory, objectstore
from .engine.common import TIMEZONE

CACHE_DIR = Path(os.getenv("WEATHER_CACHE_DIR", Path(__file__).resolve().parents[1] / "data" / "weather-cache"))
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
SOURCE = "Open-Meteo Historical Weather API · ECMWF ERA5 재분석 시간자료 (CC BY 4.0)"
VARIABLES = {"shortwave_radiation": "ghi", "direct_normal_irradiance": "dni",
             "diffuse_radiation": "dhi", "temperature_2m": "temp_air", "wind_speed_10m": "wind_speed",
             "precipitation": "precip"}
# Cache files carry the variable set in their name: v2 added hourly precipitation
# (mm, used by the team's daily correction formula). Older v1 files are ignored.
CACHE_VERSION = "era5v2"
GRID = .1
logger = logging.getLogger(__name__)
_lock = threading.Lock()
# Parsed multi-year frames (≈10 MB for 30 years): parsing 30 CSV files takes
# about a second, so keep the last two sites in memory.
_frames = OrderedDict()
_FRAMES_SIZE = 2
memory.on_pressure(_frames.clear)


def grid_point(latitude, longitude):
    """Snap to a 0.1° cache key; reanalysis cells are at least this coarse."""
    return round(round(latitude / GRID) * GRID, 2), round(round(longitude / GRID) * GRID, 2)


def _path(latitude, longitude, year):
    return CACHE_DIR / f"{CACHE_VERSION}_{latitude:.2f}_{longitude:.2f}_{year}.csv.gz"


class RateLimited(ConnectionError):
    """Open-Meteo answered 429: its free API allows 600 weighted calls a minute."""

    def __init__(self, retry_after):
        self.retry_after = max(1., float(retry_after))
        super().__init__(f"기상자료 서버(Open-Meteo) 요청 한도에 걸렸습니다. {self.retry_after:.0f}초 뒤 이어서 받습니다.")


# Open-Meteo's free API allows 600 calls/min, 5,000/h and 10,000/day per IP, and a
# request covering more than two weeks counts as several calls. A 30-year hourly
# record for one site therefore costs hundreds of calls and cannot be fetched
# within one minute. Requests are kept small and paced against a per-minute
# budget below the limit; a 429 is reported with its Retry-After instead of
# failing the analysis.
YEARS_PER_REQUEST = 3
MINUTE_BUDGET = float(os.getenv("OPEN_METEO_MINUTE_BUDGET", "450"))
_ledger = deque()
_rate_lock = threading.Lock()


def _weight(start, end):
    return max(1., ((end - start).days + 1) / 14)


def _reserve(weight):
    """Seconds to wait before a request of ``weight`` fits the budget (0 = reserved now)."""
    with _rate_lock:
        now = time.monotonic()
        while _ledger and now - _ledger[0][0] >= 60:
            _ledger.popleft()
        used = sum(item[1] for item in _ledger)
        if used + weight <= MINUTE_BUDGET or not _ledger:
            _ledger.append((now, weight))
            return 0.
        for stamp, amount in _ledger:
            used -= amount
            if used + weight <= MINUTE_BUDGET:
                return max(.5, 60 - (now - stamp))
        return 60.


def _download(latitude, longitude, start, end):
    params = {"latitude": latitude, "longitude": longitude, "start_date": start.isoformat(),
              "end_date": end.isoformat(), "hourly": ",".join(VARIABLES), "timezone": TIMEZONE,
              "wind_speed_unit": "ms"}
    try:
        response = httpx.get(ARCHIVE_URL, params=params, timeout=120,
                             headers={"User-Agent": "Soomyeon-FPV-Review/2.0"})
    except httpx.HTTPError as error:
        raise ConnectionError("기상자료(Open-Meteo ERA5)를 내려받지 못했습니다. 네트워크를 확인하세요.") from error
    if response.status_code == 429:
        header = response.headers.get("Retry-After", "")
        raise RateLimited(float(header) if header.replace(".", "", 1).isdigit() else 60.)
    if response.status_code != 200:
        raise ConnectionError(f"기상자료 서버 응답 오류 {response.status_code}: {response.text[:200]}")
    payload = response.json()["hourly"]
    frame = pd.DataFrame({name: payload[key] for key, name in VARIABLES.items()})
    end_stamps = pd.DatetimeIndex(pd.to_datetime(payload["time"])).tz_localize(
        TIMEZONE, ambiguous="raise", nonexistent="raise")
    frame.index = end_stamps - pd.Timedelta(hours=1)
    frame.index.name = "interval_start"
    return frame


# Shared cache for downloaded years, so a site is fetched from Open-Meteo once
# and survives restarts and redeploys: Cloudflare R2 when configured, otherwise
# the app's repository when it is persistent (Firestore — free on the Spark plan,
# no card needed). One year is ~150 KB compressed: one document, two reads.
STORE_KIND = "weather_cache"
_store = None


def configure_store(repository):
    """Use ``repository`` (get/put of JSON documents) as the shared weather cache."""
    global _store
    _store = repository


def _remote_key(path):
    return f"weather/{path.name}"


def _from_remote(path):
    """Fill a local cache file from the shared cache (R2, else the repository)."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    if objectstore.enabled():
        return objectstore.download(_remote_key(path), str(path))
    store = _store
    if store is None:
        return False
    try:
        record = store.get(STORE_KIND, path.name)
        if not record or "data" not in record:
            return False
        temporary = path.with_name(path.name + ".part")
        temporary.write_bytes(base64.b64decode(record["data"]))
        os.replace(temporary, path)
        return True
    except Exception as error:  # quota, network, corrupt record: a cache miss
        logger.warning("weather cache read failed for %s: %s", path.name, error)
        return False


def _to_remote(path):
    if objectstore.enabled():
        objectstore.upload(path, _remote_key(path))
        return
    store = _store
    if store is None:
        return
    try:
        store.put(STORE_KIND, {"id": path.name, "data": base64.b64encode(path.read_bytes()).decode("ascii")})
    except Exception as error:  # e.g. the free daily write quota: keep going
        logger.warning("weather cache write failed for %s: %s", path.name, error)


def _missing(latitude, longitude, years, today):
    """Complete years not cached locally (the shared R2 cache is tried first)."""
    return [year for year in sorted(years) if year < today.year and not _path(latitude, longitude, year).exists()
            and not _from_remote(_path(latitude, longitude, year))]


def _chunks(years):
    runs, run = [], []
    for year in years:
        if run and (year != run[-1] + 1 or len(run) >= YEARS_PER_REQUEST):
            runs.append(run)
            run = []
        run.append(year)
    return runs + ([run] if run else [])


def _fetch(latitude, longitude, chunk):
    """Download consecutive years in one request and store them as per-year files.

    Rows are interval starts; a row belongs to the year of its interval end,
    exactly as a single-year request returns it, so the files are identical
    however the years were grouped.
    """
    frame = _download(latitude, longitude, date(chunk[0], 1, 1), date(chunk[-1], 12, 31))
    owner = (frame.index + pd.Timedelta(hours=1)).year
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    for year in chunk:
        part = frame[owner == year]
        if len(part):
            path = _path(latitude, longitude, year)
            part.to_csv(path, float_format="%.2f")
            _to_remote(path)


def prepare(latitude, longitude, years, budget_seconds=None, wait=False):
    """Fetch the missing complete years of a site step by step.

    ``budget_seconds`` bounds the time spent (an API request then returns
    progress instead of hitting a proxy timeout); ``wait`` sleeps through rate
    limits instead of returning (build scripts, background runs). Returns
    ``{"total_years", "ready_years", "complete", "retry_after_s"}``.
    """
    latitude, longitude = grid_point(latitude, longitude)
    today = date.today()
    wanted = sorted(set(int(y) for y in years))
    total = len([year for year in wanted if year < today.year])
    deadline = None if budget_seconds is None else time.monotonic() + budget_seconds
    retry_after = 0.
    with _lock:
        missing = _missing(latitude, longitude, wanted, today)
    queue = _chunks(missing)
    while queue:
        if deadline is not None and time.monotonic() >= deadline:
            break
        chunk = queue[0]
        pause = _reserve(_weight(date(chunk[0], 1, 1), date(chunk[-1], 12, 31)))
        if not pause:
            try:
                with _lock:
                    _fetch(latitude, longitude, chunk)
                queue.pop(0)
                continue
            except RateLimited as error:
                pause = error.retry_after
        if wait and (deadline is None or time.monotonic() + pause < deadline):
            time.sleep(pause)
            continue
        retry_after = pause
        break
    with _lock:
        remaining = len(_missing(latitude, longitude, wanted, today))
    return {"total_years": total, "ready_years": total - remaining, "complete": remaining == 0,
            "retry_after_s": round(retry_after, 1) if remaining else 0.}


def hourly(latitude, longitude, years):
    """Hourly interval-start frame (W/m², °C, m/s, mm) for the given calendar years.

    A year is cached only when complete; the current partial year is fetched
    up to five days ago (ERA5 latency) and cached under a dated name.
    """
    latitude, longitude = grid_point(latitude, longitude)
    frames = []
    today = date.today()
    wanted = sorted(set(int(y) for y in years))
    memo_key = (latitude, longitude, tuple(wanted), today, str(CACHE_DIR))
    with _lock:
        cached = _frames.get(memo_key)
        if cached is not None:
            _frames.move_to_end(memo_key)
            frame = cached.copy()
            frame.attrs = dict(cached.attrs)
            return frame
    status = prepare(latitude, longitude, wanted, wait=True,
                     budget_seconds=float(os.getenv("WEATHER_MAX_WAIT_SECONDS", "900")))
    if not status["complete"]:
        raise ConnectionError(f"기상자료를 아직 다 받지 못했습니다({status['ready_years']}/{status['total_years']}년). "
                              "Open-Meteo 무료 요청 한도 때문이며, 받은 연도는 저장되므로 잠시 후 다시 실행하면 이어서 받습니다.")
    for year in wanted:
        if year > today.year:
            raise ValueError(f"{year}년 기상자료는 아직 없습니다.")
        path = _path(latitude, longitude, year)
        if year == today.year:
            path = path.with_name(path.name.replace(".csv.gz", f"_to{today.isoformat()}.csv.gz"))
        with _lock:
            complete = year < today.year
            if path.exists() or (complete and _from_remote(path)):
                frame = pd.read_csv(path, index_col=0)
                frame.index = pd.to_datetime(frame.index, utc=True).tz_convert(TIMEZONE)
            else:
                end = date(year, 12, 31) if complete else date.fromordinal(today.toordinal() - 6)
                frame = _download(latitude, longitude, date(year, 1, 1), end)
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                frame.to_csv(path, float_format="%.2f")
                if complete:  # partial current-year files are dated and short-lived
                    _to_remote(path)
        frames.append(frame)
    frame = pd.concat(frames)
    frame = frame[~frame.index.duplicated(keep="first")].sort_index()
    if frame.isna().any().any():
        # Rare upstream gaps: drop rather than invent values (the engine then
        # integrates only the hours that exist and reports reduced coverage).
        frame = frame.dropna()
    frame.attrs.update(source=SOURCE, latitude=latitude, longitude=longitude, interval_minutes=60,
                       time_convention="start")
    with _lock:
        _frames[memo_key] = frame
        while len(_frames) > _FRAMES_SIZE:
            _frames.popitem(last=False)
    result = frame.copy()
    result.attrs = dict(frame.attrs)
    return result


def scale_irradiance(frame, factors):
    """Multiply GHI/DNI/DHI by a calendar-month factor (station-observed correction)."""
    if not factors:
        return frame
    scaled = frame.copy()
    multiplier = scaled.index.month.map(lambda month: factors.get(month, factors.get(str(month), 1.))).to_numpy(float)
    for column in ("ghi", "dni", "dhi"):
        scaled[column] = scaled[column].to_numpy() * multiplier
    scaled.attrs = dict(frame.attrs)
    return scaled


# KMA climate normals period (평년 1991~2020); the guideline asks for 30-year values.
NORMAL_PERIOD = (1991, 2020)


def long_term_years(count=None):
    """Years for the long-term (평년) energy: 1991–2020 unless WEATHER_YEARS sets the
    number of most recent complete years instead."""
    count = count or os.getenv("WEATHER_YEARS")
    if not count:
        return list(range(NORMAL_PERIOD[0], NORMAL_PERIOD[1] + 1))
    last = date.today().year - 1
    return list(range(last - int(count) + 1, last + 1))
