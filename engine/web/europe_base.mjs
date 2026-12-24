// Builds site/data/europe.json: a rough outline of Europe for the landing page map.
//   land:  all land in the map frame (background)
//   coast: the mainland and island coasts of the countries the tour is planned to ride (indicative)
// Data: Natural Earth via the world-atlas package (public domain). Run once:
//   cd engine/web && npm install world-atlas@2 topojson-client && node europe_base.mjs
import fs from 'fs';
import {feature, mesh} from 'topojson-client';
const topo = JSON.parse(fs.readFileSync(new URL('./node_modules/world-atlas/countries-50m.json', import.meta.url)));
// ISO 3166 numeric codes of the coasts on the planned tour (Atlantic, Channel, North Sea, Baltic, Mediterranean, Black Sea)
const TOUR = new Set(['620', '724', '250', '380', '705', '191', '070', '499', '008', '300', '056', '528', '276', '208',
  '616', '440', '428', '233', '246', '752', '578', '826', '372', '470', '492', '642', '100']);
const FRAME = [-11, 34.5, 31.5, 71.5];  // west, south, east, north: the coast drawn as "planned"
const BG = [-25, 28, 45, 73];       // background land
const CLIP = [-60, 22, 70, 78];     // land is cut to this box, well outside the drawn frame
const r = v => Math.round(v * 50) / 50;  // 0.02 degrees is plenty for a page-wide map
const inside = ([x, y], b) => x >= b[0] && x <= b[2] && y >= b[1] && y <= b[3];
function clean(lines, b, minPts) {
  const out = [];
  for (const line of lines) {
    let cur = [];
    for (const p of line) {
      const q = [r(p[0]), r(p[1])];
      if (!inside(q, b)) { if (cur.length >= minPts) out.push(cur); cur = []; continue; }
      const last = cur[cur.length - 1];
      if (!last || last[0] !== q[0] || last[1] !== q[1]) cur.push(q);
    }
    if (cur.length >= minPts) out.push(cur);
  }
  return out;
}
const coast = mesh(topo, topo.objects.countries, (a, b) => a === b && TOUR.has(a.id));
const coastLines = clean(coast.coordinates, FRAME, 6);
// keep each ring's longitudes continuous (Russia runs across the date line), then cut it to the box
function unwrap(ring) {
  let off = 0;
  const out = [ring[0]];
  for (let i = 1; i < ring.length; i++) {
    const d = ring[i][0] + off - out[i - 1][0];
    if (d > 180) off -= 360; else if (d < -180) off += 360;
    out.push([ring[i][0] + off, ring[i][1]]);
  }
  return out;
}
function clipRing(ring, [w, s, e, n]) {
  const edges = [[p => p[0] >= w, (a, b) => cut(a, b, 0, w)], [p => p[0] <= e, (a, b) => cut(a, b, 0, e)],
                 [p => p[1] >= s, (a, b) => cut(a, b, 1, s)], [p => p[1] <= n, (a, b) => cut(a, b, 1, n)]];
  function cut(a, b, k, v) { const t = (v - a[k]) / (b[k] - a[k]); return [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])]; }
  let out = ring;
  for (const [ins, hit] of edges) {
    const src = out; out = [];
    for (let i = 0; i < src.length; i++) {
      const a = src[i], b = src[(i + 1) % src.length];
      if (ins(a)) { out.push(a); if (!ins(b)) out.push(hit(a, b)); }
      else if (ins(b)) out.push(hit(a, b));
    }
    if (!out.length) break;
  }
  return out;
}
const land = feature(topo, topo.objects.countries);
const polys = [];
for (const f of land.features) {
  const g = f.geometry; if (!g) continue;
  const ps = g.type === 'Polygon' ? [g.coordinates] : g.coordinates;
  for (const p of ps) {
    const ring = clipRing(unwrap(p[0]), CLIP).map(c => [Math.round(c[0] * 20) / 20, Math.round(c[1] * 20) / 20]).filter((c, i, a) => !i || c[0] !== a[i - 1][0] || c[1] !== a[i - 1][1]);
    if (ring.length >= 4 && ring.some(c => inside(c, BG))) polys.push([ring]);
  }
}
const out = {frame: FRAME, land: {type: 'MultiPolygon', coordinates: polys}, coast: {type: 'MultiLineString', coordinates: coastLines}};
fs.writeFileSync(new URL('../../site/data/europe.json', import.meta.url), JSON.stringify(out));
console.log('europe.json:', polys.length, 'land polygons,', coastLines.length, 'coast lines');
