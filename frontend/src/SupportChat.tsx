import { useEffect, useRef, useState } from "react";
import { MessageCircle, Paperclip, Send, X } from "lucide-react";
import { api } from "./api";
import type { GuideKey } from "./Guide";
import ChatAttachment from "./ChatAttachment";
import type { CsvSummary, ImportTarget } from "./ChatAttachment";

type Reply = { answer: string; source: "gemini" | "guide" };
type Question = { screen: GuideKey; question: string; csv?: CsvSummary };
type Exchange = Question & { answer: string; source: Reply["source"] | "action"; filename?: string };
const prompts = ["처음 시작할 때 어떤 파일이 필요한가요?", "설비정보 엑셀과 발전실적 ZIP은 어디에 넣나요?", "이 화면에서 무엇을 하면 되나요?"];

export default function SupportChat({ open, screen, title, target, onClose }: {
  open: boolean; screen: GuideKey; title: string; target: ImportTarget; onClose: () => void;
}) {
  const [exchanges, setExchanges] = useState<Exchange[]>([]);
  const [draft, setDraft] = useState("");
  const [file, setFile] = useState<{name: string; csv: CsvSummary} | null>(null);
  const [importing, setImporting] = useState(false);
  const [pending, setPending] = useState<{ question: string; filename?: string } | null>(null);
  const [error, setError] = useState("");
  const input = useRef<HTMLTextAreaElement>(null);
  const log = useRef<HTMLDivElement>(null);
  const active = useRef<AbortController | null>(null);

  useEffect(() => () => active.current?.abort(), []);
  useEffect(() => {
    if (!open) return;
    const opener = document.activeElement as HTMLElement | null;
    input.current?.focus({ preventScroll: true });
    return () => opener?.focus({ preventScroll: true });
  }, [open]);
  useEffect(() => {
    if (open && log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [open, exchanges, pending, error]);

  async function send(text: string) {
    const question = text.trim() || (file ? "첨부한 CSV의 열을 어떻게 매핑하나요?" : "");
    if (!question || active.current || importing) return;
    const controller = new AbortController();
    active.current = controller;
    const filename = file?.name;
    setError("");
    setPending({ question, filename });
    setDraft("");
    try {
      const turn: Question = { screen, question };
      if (file) turn.csv = file.csv;
      const history = exchanges.filter(turn => turn.source !== "action").slice(-4).map(({ question, answer, screen, csv }) => (
        { question, answer: answer.slice(0, 6000), screen, csv }
      ));
      const reply = await api<Reply>("/support/chat", {
        method: "POST", body: JSON.stringify({ ...turn, history }), signal: controller.signal,
      });
      setExchanges(previous => [...previous, { ...turn, filename, ...reply }]);
      setFile(null);
    } catch (reason) {
      if (!controller.signal.aborted) {
        setDraft(question);
        const detail = reason instanceof Error ? reason.message : "";
        setError(detail && !/^(Failed to fetch|Load failed|NetworkError)/i.test(detail)
          ? detail : "서버에 연결할 수 없습니다. 연결을 확인한 뒤 다시 보내세요.");
      }
    } finally {
      active.current = null;
      if (!controller.signal.aborted) setPending(null);
    }
  }

  return (
    <aside hidden={!open} id="support-chat" className="guide-panel support-chat" aria-label="서비스 챗봇"
      onKeyDown={e => { if (e.key === "Escape") onClose(); }}>
      <header className="guide-head">
        <div><span className="guide-where">{title}</span><h2>서비스 챗봇</h2></div>
        <button className="close" aria-label="챗봇 닫기" onClick={onClose}><X size={18} /></button>
      </header>
      <div className="support-log" ref={log} role="log" aria-label="대화 내용" aria-live="polite">
        {!exchanges.length && !pending && <div className="support-start">
          <span className="support-icon"><MessageCircle size={23} aria-hidden="true" /></span>
          <h3>무엇을 도와드릴까요?</h3>
          <p>후보지·설계 CSV나 엑셀을 첨부하면 파일의 조건을 현재 프로젝트에 바로 적용합니다.</p>
          <div className="support-prompts">{prompts.map(prompt =>
            <button type="button" key={prompt} onClick={() => void send(prompt)}>{prompt}</button>
          )}</div>
        </div>}
        {exchanges.map((turn, i) => <div className="support-turn" key={i}>
          <p className="support-question">{turn.question}{turn.filename && <small>{turn.filename}</small>}</p>
          <p className="support-answer"><small>{turn.source === "guide" ? "기본 사용 안내" : turn.source === "action" ? "파일 적용 결과" : "서비스 챗봇"}</small>{turn.answer}</p>
          {turn.source === "action" && i === exchanges.length - 1 && screen === "step2" &&
            <button className="btn outline" onClick={onClose}>설계 화면 보기</button>}
        </div>)}
        {pending && <div className="support-turn">
          <p className="support-question">{pending.question}{pending.filename && <small>{pending.filename}</small>}</p>
          <p className="muted">답변을 준비하고 있습니다…</p>
        </div>}
      </div>
      <ChatAttachment key={target.projectId} target={target} disabled={!!pending}
        onBusy={busy => { setImporting(busy); if (busy) { setFile(null); setError(""); } }}
        onMeter={(name, csv) => { setFile({ name, csv }); input.current?.focus(); }}
        onResult={(filename, answer) => setExchanges(items => [...items, { filename, question: "파일 조건 적용", answer, screen, source: "action" }])} />
      <form className="support-form" onSubmit={e => { e.preventDefault(); void send(draft); }}>
        {error && <p className="support-error" role="alert">{error}</p>}
        {file && <div className="support-file"><Paperclip size={14} /><span>{file.name}</span>
          {!pending && <button type="button" aria-label="첨부 취소" onClick={() => setFile(null)}><X size={14} /></button>}
        </div>}
        <textarea ref={input} aria-label="챗봇 질문" rows={2} maxLength={2000} readOnly={!!pending}
          placeholder="서비스에 대해 질문하세요" value={draft} onChange={e => setDraft(e.target.value)}
          onKeyDown={e => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.nativeEvent.keyCode !== 229) {
              e.preventDefault();
              void send(draft);
            }
          }} />
        <div className="support-actions">
          <button className="btn primary" disabled={!!pending || importing || (!draft.trim() && !file)}>
            <Send size={15} aria-hidden="true" /> 보내기
          </button>
        </div>
        <small>설계 파일은 서비스 서버에서 처리합니다. 질문·최근 대화와 계량 CSV의 열 이름·행 수만 Gemini에 전달합니다.</small>
      </form>
    </aside>
  );
}
