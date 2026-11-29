import { useEffect, useState } from "react";
import { api } from "./api";
import type { Polygon, SiteType } from "./types";

type Grade = "BLOCK" | "COND" | "CONSULT" | "CHECK" | "INFO" | "PASS";
type Basis = { law: string; article: string; url: string };
type Item = {
  id: number; name: string; result: Grade; label: string; reason: string; legal_basis: Basis[];
  conditions_to_pass: string[]; needs_manual_check: string[]; submit_to: string | null; data_sources: string[];
};
type Review = {
  overall: Grade; overall_label: string; items: Item[]; disclaimer: string; source: string; as_of: string;
  area_m2: number; place: { province: string | null; city: string | null; basis: string };
  connections: { gyeonggi_layers: string | null; vworld: boolean; law_api: boolean };
};
type Article = { url: string; text?: string; error?: string };
export type SitingTarget = { name: string; latitude: number; longitude: number; geometry: Polygon | null; siteType?: SiteType | null };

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
    {article?.text && <pre className="law-text">{article.text}</pre>}
    {article?.error && <small> · {article.error}</small>}
  </li>;
}

export default function SitingReview({ target }: { target: SitingTarget }) {
  const [review, setReview] = useState<Review | null>(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const signature = JSON.stringify(target);
  useEffect(() => {
    const controller = new AbortController();
    setReview(null);
    setError("");
    void api<Review>("/siting/review", {
      method: "POST", signal: controller.signal,
      body: JSON.stringify({ name: target.name, latitude: target.latitude, longitude: target.longitude,
        geometry: target.geometry, site_type: target.siteType || "land" }),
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
              <summary><span className="grade-chip">{row.result}</span><b>{row.id}. {row.name}</b></summary>
              <p>{row.reason}</p>
              {row.conditions_to_pass.length > 0 && <><h5>가능해지는 조건</h5><ul>{row.conditions_to_pass.map((c) => <li key={c}>{c}</li>)}</ul></>}
              {row.needs_manual_check.length > 0 && <><h5>직접 확인할 것</h5><ul>{row.needs_manual_check.map((c) => <li key={c}>{c}</li>)}</ul></>}
              {row.submit_to && <p className="rank-note">제출·협의처: {row.submit_to}</p>}
              {row.legal_basis.length > 0 && <><h5>근거</h5><ul className="siting-basis">{row.legal_basis.map((b) => <LawLink key={b.law + b.article} basis={b} />)}</ul></>}
              {row.data_sources.length > 0 && <p className="rank-note">자료: {row.data_sources.join(" · ")}</p>}
            </details>
          </li>)}
        </ol>
        <p className="rank-note">판정 기준: {review.source} (법령 {review.as_of} 기준)
          {!review.connections.vworld && " · 지목·군사·개발행위허가 제한은 VWorld 연결 후 자동 판정"}</p>
      </>}
  </div>;
}
