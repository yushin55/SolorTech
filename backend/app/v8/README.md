# 팀 v8 예측식

- `solartech_pv_forecast.py`: 팀 원본 코드 (서경, 2026-11-30). 식·계수 이력을 맞추기 위해 수정하지 않는다.
- `observations.npz`: 33개 관측소 일자료 ZIP에서 날짜·관측소·평균기온·일사량·강수량·일조율만 뽑은 파일.
  - 출처: 기상청 기상자료개방포털 종관기상관측(ASOS) 일자료 (공공누리 출처표시)
  - 마지막 관측일: 2026-07-31
  - 새 자료로 바꾸기: `python scripts/build_v8_weather.py <관측소 ZIP> app/v8/observations.npz`
- 서버 연결과 계수: `app/team_v8.py`, `app/team_v8.json`
