"""팀 v8 예측식용 기상청 관측 일자료를 작은 numpy 파일로 만든다.

코드에 들어 있는 app/v8/observations.npz 를 새 관측소 자료로 바꿀 때 쓴다:
    python scripts/build_v8_weather.py <ZIP> app/v8/observations.npz
    python scripts/build_v8_weather.py <폴더(ZIP 여러 개)> app/v8/observations.npz   # 33곳 + 63곳을 합칠 때
빌드 중 데이터 레포에 관측소 ZIP이 있으면 data/v8/observations.npz 로 만들어 그것을 먼저 쓴다.

데이터 레포 어딘가에 있는 '33개관측소…zip' (또는 v8/ 폴더의 관측소 일자료 CSV·ZIP)을
팀 원본 코드의 읽기 함수로 읽고, 계산에 쓰는 열(날짜·관측소·기온·일사·강수·일조율)만
data/v8/observations.npz 에 저장한다. 서버는 이 파일만 읽어 메모리를 적게 쓴다.

Usage:
    python scripts/build_v8_weather.py <데이터 레포 폴더 | ZIP 파일> [저장 경로]
"""

import sys
import re
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import team_v8  # noqa: E402
from app.v8 import solartech_pv_forecast as v8  # noqa: E402


def sources(root):
    root = Path(root)
    if root.is_file():
        return [root]
    named = lambda path: unicodedata.normalize("NFC", path.name)  # noqa: E731
    zips = sorted(path for path in root.rglob("*.zip") if "관측소" in named(path))
    folders = sorted(path for path in root.rglob("v8") if path.is_dir())
    # 기간을 이어 붙이는 추가 자료(예: 추가ASOS_33곳_20260701_20261130.csv)는 맨 뒤에 둬 겹치는 날에 우선한다.
    # 이름에 ASOS와 '시작일_종료일'(8자리_8자리)이 함께 있는 일자료 CSV만 받는다(평년값·시간자료·검토표 제외).
    extra = sorted(path for path in root.rglob("*.csv")
                   if "ASOS" in named(path) and re.search(r"\d{8}_\d{8}", named(path)) and "v8" not in path.parts)
    return zips + folders + extra


# 기상청 포털에서 바로 받은 CSV는 날짜가 '일시', 기온 단위가 '°C'라 원본 v8 코드(일자·℃)가 읽지 못한다.
HEADER_FIXES = {"일시": "일자", "(°C)": "(℃)"}


def readable(path, scratch):
    """원본 v8 코드가 읽도록 CSV 머리글만 고친 사본 경로(ZIP·폴더·고칠 것 없는 CSV는 그대로)."""
    if path.suffix.lower() != ".csv":
        return path
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "cp949"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        return path
    head, _, body = text.partition("\n")
    fixed = head
    for before, after in HEADER_FIXES.items():
        fixed = fixed.replace(before, after)
    if fixed == head:
        return path
    copy = Path(scratch) / path.name
    copy.write_text(fixed + "\n" + body, encoding="utf-8-sig")
    return copy


def fill_dry_days(frame):
    """기상청 포털 일자료는 비가 오지 않은 날의 일강수량을 빈 칸으로 둔다(63개 관측소 자료 설명.txt).
    원본 코드는 빈 칸을 결측으로 보고 그 달을 통째로 빼므로, 그 날의 다른 값이 있으면 0 mm로 채운다."""
    frame = frame.copy()
    observed = frame[["temperature_c", "ghi_kwh_m2", "sunshine_ratio"]].notna().all(axis=1)
    frame.loc[observed & frame["rain_mm"].isna(), "rain_mm"] = 0.0
    return frame


def main(argv):
    if len(argv) not in (2, 3):
        raise SystemExit(__doc__)
    found = sources(argv[1])
    if not found:
        raise SystemExit("v8 관측소 자료(이름에 '관측소'가 들어간 ZIP, ASOS·관측소 CSV, 또는 v8/ 폴더)가 없습니다.")
    import tempfile

    import pandas as pd
    with tempfile.TemporaryDirectory() as scratch:
        frame = pd.concat([v8._load_weather(readable(path, scratch)) for path in found], ignore_index=True)
    # 같은 관측소·날짜가 여러 파일에 있으면 뒤 파일 값을 쓰되, 그 값이 빈 칸이면 앞 파일 값을 남긴다.
    frame = frame.groupby(["station_id", "date"], sort=True).last().reset_index()
    frame = fill_dry_days(frame)
    target = argv[2] if len(argv) == 3 else team_v8.BUILT_FILE
    arrays = team_v8.write(frame, target)
    stations = len(set(arrays["station_id"].tolist()))
    print(f"v8 관측 자료: {len(arrays['date']):,}일, 관측소 {stations}곳 → {target}")


if __name__ == "__main__":
    main(sys.argv)
