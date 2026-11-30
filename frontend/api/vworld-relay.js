// VWorld 중계 (Vercel 서울 리전 icn1에서 실행).
// VWorld는 해외 서버 접속을 막아 싱가포르의 Render 서버에서 부르면 실패한다. Render는 이 함수를 거쳐 부른다.
// - 공유 비밀값(VWORLD_RELAY_SECRET, Vercel과 Render에 같은 값)이 맞아야 하고
// - 우리가 쓰는 VWorld 경로 세 개만 넘긴다(공개 중계가 되지 않게).
const BASE = "https://api.vworld.kr";
export const ALLOWED = new Set(["/ned/wfs/getCtnlgsSpceWFS", "/ned/data/getLandUseAttr", "/req/data"]);

export async function GET(request) {
  const secret = process.env.VWORLD_RELAY_SECRET;
  if (!secret || request.headers.get("x-relay-secret") !== secret) {
    return Response.json({ error: "relay: forbidden" }, { status: 403 });
  }
  const incoming = new URL(request.url);
  const path = incoming.searchParams.get("path") || "";
  if (!ALLOWED.has(path)) return Response.json({ error: `relay: path not allowed (${path})` }, { status: 400 });
  const target = new URL(BASE + path);
  for (const [name, value] of incoming.searchParams) if (name !== "path") target.searchParams.append(name, value);
  const domain = target.searchParams.get("domain") || "";
  try {
    const upstream = await fetch(target, { headers: domain ? { Referer: domain } : {}, signal: AbortSignal.timeout(9000) });
    const body = await upstream.text();
    return new Response(body, { status: upstream.status, headers: {
      "content-type": upstream.headers.get("content-type") || "application/json; charset=utf-8", "cache-control": "no-store" } });
  } catch (error) {
    return Response.json({ error: `relay: VWorld unreachable (${error && error.name})` }, { status: 502 });
  }
}
