/* Motocoaster landing page: a rough map of the whole coastal road and the list of finished coasts.
   Data: data/europe.json (outline, engine/web/europe_base.mjs) and data/overview.json (engine/site_index.py). */
const SVGNS = 'http://www.w3.org/2000/svg';
const VEVEY = [6.843, 46.462];
const LON0 = 10;  // centre meridian of the sinusoidal projection
const rad = Math.PI / 180;
const proj = ([lon, lat]) => [(lon - LON0) * Math.cos(lat * rad), -lat];

function pathOf(lines, closed) {
  let d = '';
  for (const line of lines) {
    line.forEach((p, i) => { const [x, y] = proj(p); d += (i ? 'L' : 'M') + x.toFixed(3) + ' ' + y.toFixed(3); });
    if (closed) d += 'Z';
  }
  return d;
}
function node(name, attrs, parent) {
  const n = document.createElementNS(SVGNS, name);
  for (const k in attrs) n.setAttribute(k, attrs[k]);
  if (parent) parent.append(n);
  return n;
}
const fmt = n => n.toLocaleString('en');
const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;

async function getJSON(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`${url}: HTTP ${res.status}`);
  return res.json();
}

function drawMap(base, coasts) {
  const svg = document.getElementById('europe');
  // frame: the planned coast plus a little sea around it
  const [w, s, e, n] = base.frame;
  let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
  for (const line of base.coast.coordinates) for (const p of line) {
    const [x, y] = proj(p);
    x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y);
  }
  const pad = 2;
  x0 -= pad; x1 += pad; y0 -= pad; y1 += pad;
  // drawn in degrees, scaled up so strokes and labels work in pixel-like units
  const k = 20;
  svg.setAttribute('viewBox', `${x0 * k} ${y0 * k} ${(x1 - x0) * k} ${(y1 - y0) * k}`);
  const g = node('g', {transform: `scale(${k})`}, svg);
  node('path', {class: 'land', d: base.land.coordinates.map(poly => pathOf(poly, true)).join('')}, g);
  const next = node('path', {class: 'next', d: pathOf(base.coast.coordinates, false)}, svg);
  next.setAttribute('transform', `scale(${k})`);
  next.style.strokeWidth = (1.6 / k).toFixed(3);
  next.style.strokeDasharray = `${(1 / k).toFixed(3)} ${(4.5 / k).toFixed(3)}`;
  for (const c of coasts) {
    const a = node('a', {href: 'plan.html#' + encodeURIComponent(c.id), 'aria-label': `${c.title}, ${fmt(c.km)} km`}, svg);
    node('title', {}, a).textContent = `${c.name}: ${fmt(c.km)} km`;
    const d = pathOf([c.coords], false);
    for (const cls of ['hit', 'done']) {
      const p = node('path', {class: cls, d, transform: `scale(${k})`}, a);
      p.style.strokeWidth = ((cls === 'hit' ? 16 : 3.4) / k).toFixed(3);
    }
  }
  const [vx, vy] = proj(VEVEY);
  node('circle', {class: 'start', cx: vx * k, cy: vy * k, r: 6}, svg);
  const t = node('text', {class: 'startlabel', x: vx * k + 11, y: vy * k + 5}, svg);
  t.textContent = 'Vevey';
}

function listCoasts(coasts) {
  const ul = document.getElementById('coasts');
  for (const c of coasts) {
    const li = document.createElement('li');
    const a = document.createElement('a');
    a.href = 'plan.html#' + encodeURIComponent(c.id);
    const route = c.title.includes(': ') ? c.title.split(': ').slice(1).join(': ') : '';
    a.innerHTML = `<span class="name"></span><span class="num km"></span><span class="num days"></span>`;
    a.querySelector('.name').textContent = c.name;
    if (route) { const sm = document.createElement('small'); sm.textContent = route.charAt(0).toUpperCase() + route.slice(1); a.querySelector('.name').append(sm); }
    a.querySelector('.km').textContent = fmt(c.km) + ' km';
    a.querySelector('.days').textContent = plural(c.days, 'day ride');
    li.append(a); ul.append(li);
  }
  const km = coasts.reduce((t, c) => t + c.km, 0);
  const days = coasts.reduce((t, c) => t + c.days, 0);
  document.getElementById('progress').textContent = `${fmt(km)} km of coast ready so far, in ${days} day rides.`;
}

(async () => {
  try {
    const [base, coasts] = await Promise.all([getJSON('data/europe.json'), getJSON('data/overview.json')]);
    drawMap(base, coasts);
    listCoasts(coasts);
  } catch (e) {
    document.getElementById('progress').textContent = 'The map could not be loaded. You can still open the ride planner.';
    console.error(e);
  }
})();
