import { afterEach, describe, expect, it, vi } from "vitest";
// @ts-expect-error plain JS Vercel function
import { GET } from "../api/vworld-relay.js";

afterEach(() => { vi.unstubAllGlobals(); vi.unstubAllEnvs(); });

describe("VWorld relay (Vercel icn1)", () => {
  it("forwards only allowed VWorld paths with the shared secret", async () => {
    vi.stubEnv("VWORLD_RELAY_SECRET", "s3cret");
    const upstream = vi.fn(async (_url: URL, _init?: RequestInit) => new Response('{"landUses":{"field":[]}}', { status: 200, headers: { "content-type": "application/json" } }));
    vi.stubGlobal("fetch", upstream);
    const ok = await GET(new Request("https://x/api/vworld-relay?path=/ned/data/getLandUseAttr&pnu=1&key=k&domain=https://solartech-gold.vercel.app",
      { headers: { "x-relay-secret": "s3cret" } }));
    expect(ok.status).toBe(200);
    const [url, init] = upstream.mock.calls[0];
    expect(String(url)).toBe("https://api.vworld.kr/ned/data/getLandUseAttr?pnu=1&key=k&domain=https%3A%2F%2Fsolartech-gold.vercel.app");
    expect((init!.headers as Record<string, string>).Referer).toBe("https://solartech-gold.vercel.app");
    expect((await GET(new Request("https://x/api/vworld-relay?path=/ned/data/getLandUseAttr"))).status).toBe(403);
    expect((await GET(new Request("https://x/api/vworld-relay?path=/req/search", { headers: { "x-relay-secret": "s3cret" } }))).status).toBe(400);
    expect(upstream).toHaveBeenCalledTimes(1);
  });
});
