/** 그린 경계(경도·위도 꼭짓점 목록, 처음 점을 끝에 반복하지 않음)가 꼬였는지 확인한다.
 * 서버(shapely is_valid)와 같은 기준으로, 이웃하지 않은 두 변이 만나거나 넓이가 거의 0이면 쓸 수 없다. */
export type Ring = number[][];

function cross(o: number[], a: number[], b: number[]) {
  return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
}

function onSegment(p: number[], q: number[], r: number[]) {
  return Math.min(p[0], r[0]) <= q[0] && q[0] <= Math.max(p[0], r[0]) && Math.min(p[1], r[1]) <= q[1] && q[1] <= Math.max(p[1], r[1]);
}

function segmentsMeet(a: number[], b: number[], c: number[], d: number[]) {
  const d1 = cross(c, d, a), d2 = cross(c, d, b), d3 = cross(a, b, c), d4 = cross(a, b, d);
  if (((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0)) && ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0))) return true;
  return (d1 === 0 && onSegment(c, a, d)) || (d2 === 0 && onSegment(c, b, d))
    || (d3 === 0 && onSegment(a, c, b)) || (d4 === 0 && onSegment(a, d, b));
}

export function ringProblem(points: Ring): string | null {
  const ring = points.length > 1 && points[0][0] === points[points.length - 1][0] && points[0][1] === points[points.length - 1][1]
    ? points.slice(0, -1) : points;
  const n = ring.length;
  if (n < 3) return "꼭짓점을 3개 이상 찍어 주세요.";
  for (let i = 0; i < n; i++) {
    for (let j = i + 1; j < n; j++) {
      if (j === i + 1 || (i === 0 && j === n - 1)) continue; // 꼭짓점을 공유하는 이웃 변
      if (segmentsMeet(ring[i], ring[(i + 1) % n], ring[j], ring[(j + 1) % n]))
        return `경계선이 서로 엇갈립니다(${i + 1}번째 변과 ${j + 1}번째 변). 꼭짓점을 둘레를 따라 한 방향으로 차례로 찍어 다시 그려 주세요. ‘한 점 취소’로 엇갈린 점부터 고칠 수 있어요.`;
    }
  }
  let area = 0;
  for (let i = 0; i < n; i++) area += ring[i][0] * ring[(i + 1) % n][1] - ring[(i + 1) % n][0] * ring[i][1];
  if (Math.abs(area) < 1e-14) return "경계의 넓이가 0입니다. 꼭짓점을 한 줄로 찍지 말고 둘레를 따라 찍어 주세요.";
  return null;
}
