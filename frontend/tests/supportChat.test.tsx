import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import SupportChat from "../src/SupportChat";
import { api } from "../src/api";

vi.mock("../src/api", () => ({ api: vi.fn() }));
afterEach(() => { cleanup(); vi.mocked(api).mockReset(); });
const target = { projectId: "p", candidateId: "old-site", designId: "old-design",
  beforeApply: async () => {}, onApplied: vi.fn() };

it("previews a CSV, sends only its summary, and keeps it available for follow-up questions", async () => {
  const props = { open: true, screen: "validation" as const, title: "실적 CSV 대조", target, onClose: vi.fn() };
  const chat = render(<SupportChat {...props} />);
  vi.mocked(api).mockResolvedValueOnce({ kind: "measurement", headers: ["timestamp", "value", "plant_id"], row_count: 1 })
    .mockResolvedValue({ answer: "열을 선택하세요.", source: "gemini" });
  fireEvent.change(screen.getByLabelText("후보지·설계 또는 계량 파일"), { target: {
    files: [new File(["timestamp,value,plant_id\n2026-01-01,1,private-identifier"], "실적.csv")],
  } });
  await screen.findByRole("button", { name: "첨부 취소" });
  fireEvent.click(screen.getByRole("button", { name: "보내기" }));
  await screen.findByText("열을 선택하세요.");
  expect(vi.mocked(api).mock.calls[0][0]).toBe("/support/file-preview");
  expect(vi.mocked(api).mock.calls[1][1]?.body).not.toContain("private-identifier");
  chat.rerender(<SupportChat {...props} open={false} />);
  chat.rerender(<SupportChat {...props} />);
  fireEvent.change(screen.getByLabelText("챗봇 질문"), { target: { value: "단위는요?" } });
  fireEvent.click(screen.getByRole("button", { name: "보내기" }));
  const payload = JSON.parse(String(vi.mocked(api).mock.calls[2][1]?.body));
  expect(payload.history[0].csv).toEqual({ headers: ["timestamp", "value", "plant_id"], row_count: 1 });
});

it("preserves a failed question for retry", async () => {
  render(<SupportChat open screen="start" title="시작" target={target} onClose={vi.fn()} />);
  vi.mocked(api).mockRejectedValueOnce(new Error("Failed to fetch"))
    .mockResolvedValueOnce({ answer: "기본 안내입니다.", source: "guide" });
  fireEvent.click(screen.getByRole("button", { name: "처음 시작할 때 어떤 파일이 필요한가요?" }));
  await screen.findByRole("alert");
  expect((screen.getByLabelText("챗봇 질문") as HTMLTextAreaElement).value).toContain("어떤 파일");
  fireEvent.click(screen.getByRole("button", { name: "보내기" }));
  await screen.findByText("기본 안내입니다.");
});

it("applies a single-row file on attachment and selects the saved design", async () => {
  const candidate = { id: "new-site", name: "남부" };
  const design = { id: "new-design", name: "지붕형", equipment: { capacity_mode: "capacity", target_capacity_kw: 80, module_power_w: 550 } };
  const values = { name: "남부", target_capacity_kw: "80" };
  vi.mocked(api).mockResolvedValueOnce({ kind: "sites", rows: [{ location: "CSV · 2행", values }] })
    .mockResolvedValueOnce({ kind: "applied", candidate, design });
  render(<SupportChat open screen="step1" title="후보지" target={target} onClose={vi.fn()} />);
  fireEvent.change(screen.getByLabelText("후보지·설계 또는 계량 파일"), { target: { files: [new File(["..."], "조건.xlsx")] } });
  await waitFor(() => expect(target.onApplied).toHaveBeenCalledWith(candidate, design));
  expect(vi.mocked(api).mock.calls[1][0]).toBe("/projects/p/support/apply");
  expect(JSON.parse(String(vi.mocked(api).mock.calls[1][1]?.body))).toMatchObject({ values, candidate_id: "old-site" });
  expect(screen.getByText(/목표 용량 80 kW/)).toBeTruthy();
});
