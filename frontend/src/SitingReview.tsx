import { useEffect, useState } from "react";
import { api } from "./api";
import type { Polygon, SiteType } from "./types";

type Grade = "BLOCK" | "COND" | "CONSULT" | "CHECK" | "INFO" | "PASS" | "UNJUDGED";
type Basis = { law: string; article: string; url: string };
type Item = {
  id: number; name: string; result: Grade; label: string; reason: string; legal_basis: Basis[];
  conditions_to_pass: string[]; needs_manual_check: string[]; submit_to: string | null; data_sources: string[];
};
type Zone = { name: string; relation: string; grade: string; result: Grade; code: string | null; note: string | null; display_note?: string; pnus: string[] };
type LandUse = {
  status: "ok" | "error" | "unconfigured"; error?: string; zones: Zone[]; overall?: Grade; source?: string; rules?: string;
  parcels?: { pnu: string; jibun: string | null; category: string | null }[]; parcel_count?: number;
};
type Review = {
  overall: Grade; overall_label: string; items: Item[]; disclaimer: string; source: string; as_of: string;
  area_m2: number; place: { province: string | null; city: string | null; basis: string };
  land_use?: LandUse;
  connections: { gyeonggi_layers: string | null; vworld: string | boolean; law_api: boolean };
};
type Article = { url: string; text?: string; error?: string; pdf_url?: string };
export type SitingTarget = { name: string; latitude: number; longitude: number; geometry: Polygon | null; siteType?: SiteType | null; capacityKw?: number | null };

/** 법령 원문: 버튼을 누를 때만 서버(법령 API)에서 조문을 가져온다. */
function LawLink({ basis }: { basis: Basis }) {
  const [article, setArticle] = useState<Article | null>(null);
  const [busy, setBusy] = useState(false);
  return <li>
    <a href={basis.url} target="_blank" rel="noopener noreferrer">{basis.law} {basis.article}</a>
    {!article && <button className="link-button" disabled={busy} onClick={() => {
      setBusy(true);
      void api<Article>(`/law/article?${new URLSearchParams({ law: basis.law, article: basis.article })}`)
        .then(setArticle).catch((e) => setArticle({ url: basis.url, error: e.message })).finally(() => setBusy(false));
    }}>{busy ? "불러오는 중…" : "원문"}</button>}
    {article?.pdf_url && <> · <a href={article.pdf_url} target="_blank" rel="noopener noreferrer">별표 PDF</a></>}
    {article?.text && <pre className="law-text">{article.text}</pre>}
    {article?.error && <small> · {article.error}</small>}
  </li>;
}

/** VWorld 연속지적도 필지와 토지이용계획(용도지역·지구) 줄별 판정. */
function LandUsePanel({ land }: { land?: LandUse }) {
  if (!land || land.status === "unconfigured") return null;
  if (land.status === "error") return <p className="regulation-status unknown">토지이용계획(VWorld) 미확인 · {land.error}</p>;
  const parcels = land.parcels ?? [];
  return <details className="land-use" open={land.zones.some((z) => z.result === "BLOCK" || z.result === "COND")}>
    <summary>토지이용계획 (VWorld) · 필지 {land.parcel_count ?? parcels.length}개 · 지역·지구 {land.zones.length}개
      {land.overall && <span className={`grade-${land.overall}`}><span className="grade-chip">{land.overall}</span></span>}</summary>
    {parcels.length > 0 && <p className="rank-note">필지: {parcels.slice(0, 6).map((p) => p.jibun || p.pnu).join(", ")}
      {(land.parcel_count ?? 0) > parcels.length && ` 외 ${(land.parcel_count ?? 0) - parcels.length}필지(겹치는 면적이 큰 ${parcels.length}필지만 조회)`}</p>}
    {land.zones.length === 0 ? <p className="rank-note">표시된 지역·지구가 없습니다.</p> :
      <table className="land-use-table"><thead><tr><th>지역·지구</th><th>관계</th><th>판정</th><th>메모</th></tr></thead><tbody>
        {land.zones.map((z) => <tr key={z.name} className={`grade-${z.result}`}>
          <td>{z.name}</td><td>{z.relation}</td>
          <td><span className="grade-chip">{z.grade === "계산용" ? "계산용" : z.result}</span></td>
          <td>{z.code ? `${z.code} · ` : ""}{z.display_note ?? z.note}</td>
        </tr>)}
      </tbody></table>}
    <p className="rank-note">자료: {land.source} · 판정 기준: {land.rules}</p>
  </details>;
}

export default function SitingReview({ target }: { target: SitingTarget }) {
  const [review, setReview] = useState<Review | null>(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  // 9번(발전사업 허가권자)은 설비용량으로 정해진다. 설계안 용량을 기본으로 쓰고, 여기서 바꿔 볼 수 있다.
  const planned = target.capacityKw && target.capacityKw > 0 ? Math.round(target.capacityKw * 10) / 10 : null;
  const [capacityText, setCapacityText] = useState(planned != null ? String(planned) : "");
  const [capacityKw, setCapacityKw] = useState<number | null>(planned);
  useEffect(() => { setCapacityText(planned != null ? String(planned) : ""); setCapacityKw(planned); }, [planned]);
  const applyCapacity = () => {
    const value = Number(capacityText.replace(/,/g, ""));
    setCapacityKw(capacityText.trim() && Number.isFinite(value) && value > 0 ? value : null);
  };
  const signature = JSON.stringify({ ...target, capacityKw });
  useEffect(() => {
    const controller = new AbortController();
    setReview(null);
    setError("");
    void api<Review>("/siting/review", {
      method: "POST", signal: controller.signal,
      body: JSON.stringify({ name: target.name, latitude: target.latitude, longitude: target.longitude,
        geometry: target.geometry, site_type: target.siteType || "land", capacity_kw: capacityKw }),
    }).then((result) => {
      if (controller.signal.aborted) return;
      if (!result || !Array.isArray(result.items) || !result.place || !result.connections) throw new Error("판정 결과 형식이 올바르지 않습니다.");
      setReview(result);
    })
      .catch((e) => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [signature, retry]);

  return <div className="siting-review" aria-live="polite">
    <div className="rank-head"><h4>입지 1차 판정</h4><span>법령·조례 12개 항목</span></div>
    <form className="siting-capacity" onSubmit={(e) => { e.preventDefault(); applyCapacity(); }}>
      <label>설비용량 <input inputMode="decimal" value={capacityText} placeholder="예: 990" aria-label="설비용량(kW)"
        onChange={(e) => setCapacityText(e.target.value)} onBlur={applyCapacity} /> kW</label>
      <button type="submit" className="btn">반영</button>
      <small>{capacityKw ? (capacityKw > 3000 ? "3,000 kW 초과 → 장관(전기위원회) 허가" : "3,000 kW 이하 → 시·도지사 허가") : "입력하면 9번 허가권자를 안내합니다"}</small>
    </form>
    {error ? <p className="regulation-status unknown">판정 미확인 · {error} <button className="link-button" onClick={() => setRetry((n) => n + 1)}>다시 시도</button></p>
      : !review ? <p className="rank-note">주변 주택·경사도·조례 기준을 확인하는 중… (처음엔 20초 정도 걸릴 수 있어요)</p> : <>
        <div className={`siting-overall grade-${review.overall}`}>
          <span className="grade-chip">{review.overall}</span>
          <strong>{review.overall_label}</strong>
          <small>{review.place.province || "시·도 미확인"} {review.place.city || ""} · {review.place.basis} · 부지 {Math.round(review.area_m2).toLocaleString()} m²</small>
        </div>
        <p className="siting-disclaimer">{review.disclaimer}</p>
        <ol className="siting-items">
          {review.items.map((row) => <li key={row.id} className={`grade-${row.result}`}>
            <details open={row.result === "BLOCK" || row.result === "COND"}>
              <summary><span className="grade-chip">{row.result === "UNJUDGED" ? "미판정" : row.result}</span><b>{row.id}. {row.name}</b></summary>
              <p>{row.reason}</p>
              {row.conditions_to_pass.length > 0 && <><h5>가능해지는 조건</h5><ul>{row.conditions_to_pass.map((c) => <li key={c}>{c}</li>)}</ul></>}
              {row.needs_manual_check.length > 0 && <><h5>직접 확인할 것</h5><ul>{row.needs_manual_check.map((c) => <li key={c}>{c}</li>)}</ul></>}
              {row.submit_to && <p className="rank-note">제출·협의처: {row.submit_to}</p>}
              {row.legal_basis.length > 0 && <><h5>근거</h5><ul className="siting-basis">{row.legal_basis.map((b) => <LawLink key={b.law + b.article} basis={b} />)}</ul></>}
              {row.data_sources.length > 0 && <p className="rank-note">자료: {row.data_sources.join(" · ")}</p>}
            </details>
          </li>)}
        </ol>
        <LandUsePanel land={review.land_use} />
        <p className="rank-note">판정 기준: {review.source} (법령 {review.as_of} 기준)
          {review.land_use?.status !== "ok" && " · 지목·용도지역·보호구역은 VWorld 연결 후 자동 판정"}</p>
      </>}
  </div>;
}
