import { describe, expect, it } from "vitest";
import { ringProblem } from "../src/ringCheck";

describe("ringProblem", () => {
  it("accepts a simple square in either order", () => {
    expect(ringProblem([[0, 0], [1, 0], [1, 1], [0, 1]])).toBeNull();
    expect(ringProblem([[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]])).toBeNull();
  });
  it("rejects a bow-tie drawn by clicking corners out of order", () => {
    expect(ringProblem([[0, 0], [1, 1], [1, 0], [0, 1]])).toMatch(/엇갈립니다/);
  });
  it("rejects zero-area and too-short rings", () => {
    expect(ringProblem([[0, 0], [1, 1], [2, 2]])).toMatch(/넓이가 0/);
    expect(ringProblem([[0, 0], [1, 1]])).toMatch(/3개 이상/);
  });
});
