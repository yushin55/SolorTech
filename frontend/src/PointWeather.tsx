import { useEffect, useState } from "react";
import { api, num } from "./api";

type Values = { temp: number | null; temp_max: number | null; temp_min: number | null; humidity: number | null;
  wind: number | null; precip: number | null; solar: number | null; sunshine: number | null };
type Station = Values & {
  id: string; name: string; province: string; latitude: number; longitude: number; altitude_m: number | null;
  distance_km: number; first_day: string; last_day: string;
  annual: Values; normals: (Values & { month: number })[]; recent: (Values & { month: string })[];
};
export type PointWeatherResult = {
  station: Station; nearby: { id: string; name: string; province: string; distance_km: number }[];
  source: string; collected: string; notes: string[];
};

const show = (value: number | null | undefined, digits = 1) => value == null ? "—" : num(value, digits);

/** 지도에서 누른 좌표의 기상정보: 가장 가까운 농진청 농업기상 관측지점 요약. */
export default function PointWeather({ latitude, longitude }: { latitude: number; longitude: number }) {
  const [result, setResult] = useState<PointWeatherResult | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    setResult(null);
    setError("");
    void api<PointWeatherResult>(`/weather/point?latitude=${latitude}&longitude=${longitude}`, { signal: controller.signal })
      .then((value) => {
        if (controller.signal.aborted) return;
        if (!value?.station?.annual || !Array.isArray(value.station.normals)) throw new Error("기상정보 응답 형식이 올바르지 않습니다.");
        setResult(value);
      })
      .catch((e) => { if (!controller.signal.aborted) setError(e.message || "기상정보를 불러오지 못했습니다."); });
    return () => controller.abort();
  }, [latitude, longitude]);
  if (error) return <section className="point-weather"><h4>선택 위치 기상</h4><p className="rank-note">기상정보 미확인 · {error}</p></section>;
  if (!result) return <section className="point-weather" role="status"><h4>선택 위치 기상</h4><p className="rank-note">가까운 관측지점 자료를 찾는 중…</p></section>;
  const s = result.station;
  const a = s.annual;
  return <section className="point-weather" aria-label="선택 위치 기상">
    <h4>선택 위치 기상</h4>
    <p className="rank-note">농진청 <b>{s.name}</b> 관측지점 · {num(s.distance_km, 1)} km · {s.first_day.slice(0, 4)}~{s.last_day} 자료</p>
    <dl className="selected-site-metrics">
      <div><dt>연평균 기온</dt><dd>{show(a.temp)} <small>℃</small></dd></div>
      <div><dt>연 강수량</dt><dd>{show(a.precip, 0)} <small>mm</small></dd></div>
      <div><dt>연 일사량</dt><dd>{show(a.solar, 0)} <small>kWh/㎡</small></dd></div>
      <div><dt>연 일조시간</dt><dd>{show(a.sunshine, 0)} <small>시간</small></dd></div>
    </dl>
    <details className="detail">
      <summary>월별 평년값</summary>
      <div className="table-scroll"><table className="weather-table">
        <thead><tr><th>월</th><th>기온 ℃</th><th>최고/최저</th><th>강수 mm</th><th>일사 kWh/㎡</th><th>일조 h</th><th>습도 %</th><th>풍속 m/s</th></tr></thead>
        <tbody>{s.normals.map((m) => <tr key={m.month}>
          <td>{m.month}월</td><td>{show(m.temp)}</td><td>{show(m.temp_max)} / {show(m.temp_min)}</td><td>{show(m.precip, 0)}</td>
          <td>{show(m.solar, 0)}</td><td>{show(m.sunshine, 0)}</td><td>{show(m.humidity, 0)}</td><td>{show(m.wind)}</td>
        </tr>)}</tbody>
      </table></div>
    </details>
    {s.recent.length > 0 && <details className="detail">
      <summary>최근 12개월</summary>
      <div className="table-scroll"><table className="weather-table">
        <thead><tr><th>월</th><th>기온 ℃</th><th>강수 mm</th><th>일사 kWh/㎡</th><th>일조 h</th></tr></thead>
        <tbody>{s.recent.map((m) => <tr key={m.month}>
          <td>{m.month}</td><td>{show(m.temp)}</td><td>{show(m.precip, 0)}</td><td>{show(m.solar, 0)}</td><td>{show(m.sunshine, 0)}</td>
        </tr>)}</tbody>
      </table></div>
    </details>}
    {result.nearby.length > 0 && <p className="rank-note">다른 가까운 지점: {result.nearby.map((n) => `${n.name} ${num(n.distance_km, 1)} km`).join(" · ")}</p>}
    <ul className="point-weather-notes">{result.notes.map((note) => <li key={note}>{note}</li>)}</ul>
    <p className="rank-note">자료: {result.source} ({result.collected} 수집)</p>
  </section>;
}
