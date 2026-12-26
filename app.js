/* Motocoaster ride planner. Data: data/regions.json and data/<region>.json (built by engine/build_site.py). */
{
const $ = id => document.getElementById(id);
const el = {
  region: $('region'), from: $('from'), to: $('to'), swap: $('swap'), gpx: $('gpx'), copy: $('copy'),
  title: $('ride-title'), km: $('st-km'), h: $('st-h'), gravel: $('st-gravel'), ferry: $('st-ferry'), note: $('ride-note'),
  err: $('maperror'), days: $('days'), whole: $('whole'), own: $('own'), kicker: $('ride-kicker'),
};
const LABEL = {paved: 'paved', gravel: 'gravel allowed', land: 'no ferries', ferry: 'with ferries'};
const fmtKm = x => (x < 10 ? x.toFixed(1) : Math.round(x).toLocaleString('en')) + ' km';
const fmtH = h => { const m = Math.max(1, Math.round(h * 60)); return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, '0')}`; };
const escXml = s => String(s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&apos;'}[c]));

const state = {regions: [], region: null, data: null, surface: 'gravel', ferry: 'land', a: null, z: null};
const days = () => version().days || [];
const dayIndex = () => days().findIndex(d => d.a === state.a && d.z === state.z);
const cache = {};

// ------------------------------------------------------------ map
const map = L.map('map', {zoomControl: true, zoomSnap: 0.5, preferCanvas: false});
L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
  maxZoom: 18,
  attribution: '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
}).addTo(map);
map.setView([39.6, -8.3], 7);
const routeLayer = L.layerGroup().addTo(map);
const rideLayer = L.layerGroup().addTo(map);
const stopLayer = L.layerGroup().addTo(map);
const pinLayer = L.layerGroup().addTo(map);

const versionKey = () => `coastal_${state.surface}_${state.ferry}`;
function version() {
  const vs = state.data.versions;
  let v = vs[versionKey()];
  return v.same_as ? vs[v.same_as] : v;
}
const ll = c => [c[1], c[0]];

function drawRoute() {
  routeLayer.clearLayers();
  const v = version();
  const pts = v.coords.map(ll);
  routeLayer.addLayer(L.polyline(pts, {color: '#0f2f45', weight: 5, opacity: .55, interactive: false}));
  routeLayer.addLayer(L.polyline(pts, {color: '#ffcc00', weight: 3, opacity: 1, interactive: false}));
}

function drawStops() {
  stopLayer.clearLayers();
  const v = version();
  v.stops.forEach((s, k) => {
    const small = s.place === 'hamlet' || s.place === 'village';
    const icon = s.place === 'extreme'
      ? L.divIcon({className: '', html: '<div class="stop extreme"></div>', iconSize: [16, 16]})
      : L.divIcon({className: '', html: `<div class="stop${small ? ' small' : ''}"></div>`, iconSize: small ? [9, 9] : [12, 12]});
    const m = L.marker(ll(s.conn[0]), {icon, title: s.name, keyboard: false});
    m.bindTooltip(s.name, {direction: 'top', offset: [0, -6]});
    m.bindPopup(() => {
      const box = document.createElement('div');
      const b = document.createElement('b'); b.textContent = s.name; box.append(b);
      const t = document.createElement('span');
      t.textContent = s.note ? s.note : s.conn_m > 150 ? `${(s.conn_m / 1000).toFixed(1)} km by road from the coastal route` : 'On the coastal route';
      box.append(t);
      const bx = document.createElement('div'); bx.className = 'popbtns';
      for (const [label, which] of [['Start here', 'a'], ['End here', 'z']]) {
        const btn = document.createElement('button'); btn.type = 'button'; btn.textContent = label;
        btn.addEventListener('click', () => { state[which] = k; syncSelects(); plan(); map.closePopup(); });
        bx.append(btn);
      }
      box.append(bx);
      return box;
    });
    stopLayer.addLayer(m);
  });
}

// ------------------------------------------------------------ ride
function slice() {
  const v = version(), st = v.stops;
  const a = st[state.a], z = st[state.z];
  if (!a || !z || a === z) return null;
  const fwd = a.i <= z.i;
  const [i1, i2] = fwd ? [a.i, z.i] : [z.i, a.i];
  let route = v.coords.slice(i1, i2 + 1);
  if (!fwd) route = route.slice().reverse();
  const coords = [...a.conn, ...route, ...z.conn.slice().reverse()];
  const conn = (a.conn_m + z.conn_m) / 1000;
  return {
    a, z, coords, fwd,
    km: v.km[i2] - v.km[i1] + conn,
    h: v.h[i2] - v.h[i1] + conn / 30,
    gravel: v.unpaved ? v.unpaved[i2] - v.unpaved[i1] : null,
    ferries: Math.round((v.ferry[i2] - v.ferry[i1]) / 2),
  };
}

function plan() {
  rideLayer.clearLayers(); pinLayer.clearLayers();
  const r = slice();
  if (!r) {
    el.title.textContent = 'Pick two different towns'; el.kicker.textContent = ''; markDay();
    for (const k of ['km', 'h', 'gravel', 'ferry']) el[k].textContent = '–';
    el.note.textContent = ''; el.gpx.disabled = true;
    return;
  }
  const pts = r.coords.map(ll);
  rideLayer.addLayer(L.polyline(pts, {color: '#0f2f45', weight: 11, opacity: .9, interactive: false}));
  rideLayer.addLayer(L.polyline(pts, {color: '#ffcc00', weight: 6, opacity: 1, interactive: false}));
  for (const [s, cls, letter] of [[r.a, 'a', 'A'], [r.z, 'b', 'B']]) {
    const icon = L.divIcon({className: '', html: `<div class="endpin ${cls}">${letter}</div>`, iconSize: [30, 30], iconAnchor: [15, 15]});
    pinLayer.addLayer(L.marker(ll(s.conn[0]), {icon, title: s.name, keyboard: false, zIndexOffset: 1000}));
  }
  const k = dayIndex();
  el.kicker.textContent = k >= 0 ? `Day ${k + 1} of ${days().length}` : '';
  el.title.textContent = k >= 0 ? days()[k].title : `${r.a.name} to ${r.z.name}`;
  if (k >= 0) el.kicker.textContent += `: ${r.a.name} to ${r.z.name}`;
  markDay();
  el.km.textContent = fmtKm(r.km);
  el.h.textContent = fmtH(r.h);
  el.gravel.textContent = r.gravel == null ? 'n/a' : (r.gravel < 0.05 ? 'none' : fmtKm(r.gravel));
  el.ferry.textContent = r.ferries ? String(r.ferries) : 'none';
  el.note.textContent = `Riding time without stops${r.ferries ? ', including 30 minutes of waiting per ferry' : ''}.` +
    (r.fwd ? '' : ' This ride runs against the direction the route was computed in, so a few one-way streets may differ.');
  el.gpx.disabled = false;
  map.fitBounds(L.latLngBounds(pts).pad(0.12), {maxZoom: 13, animate: !matchMedia('(prefers-reduced-motion: reduce)').matches});
  writeHash();
}

function downloadGpx() {
  const r = slice(); if (!r) return;
  const k = dayIndex(), region = state.regions.find(x => x.id === state.region).name;
  const name = (k >= 0 ? `Motocoaster ${region} day ${k + 1} ${days()[k].title}, ${r.a.name} to ${r.z.name}` : `Motocoaster ${r.a.name} to ${r.z.name}`)
    + ` (${LABEL[state.surface]}, ${LABEL[state.ferry]})`;
  const pt = ([lon, lat]) => `lat="${lat.toFixed(5)}" lon="${lon.toFixed(5)}"`;
  const trk = r.coords.map(c => `      <trkpt ${pt(c)}/>`).join('\n');
  const gpx = `<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" creator="Motocoaster" xmlns="http://www.topografix.com/GPX/1/1">
  <metadata><name>${escXml(name)}</name><copyright author="OpenStreetMap contributors"><license>https://opendatacommons.org/licenses/odbl/</license></copyright></metadata>
  <wpt ${pt(r.coords[0])}><name>${escXml(r.a.name)}</name></wpt>
  <wpt ${pt(r.coords[r.coords.length - 1])}><name>${escXml(r.z.name)}</name></wpt>
  <trk><name>${escXml(name)}</name><trkseg>
${trk}
  </trkseg></trk>
</gpx>
`;
  const blob = new Blob([gpx], {type: 'application/gpx+xml'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = name.replace(/[^\p{L}\p{N} ._-]+/gu, '').replace(/\s+/g, ' ').trim() + '.gpx';
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  flash(el.gpx, 'Downloaded');
}

function flash(btn, text) {
  const old = btn.textContent; btn.textContent = text;
  setTimeout(() => { btn.textContent = old; }, 1600);
}

// ------------------------------------------------------------ day rides
function fillDays() {
  const v = version(), st = v.stops;
  el.days.replaceChildren();
  days().forEach((d, k) => {
    const a = st[d.a], z = st[d.z];
    const li = document.createElement('li');
    const b = document.createElement('button'); b.type = 'button'; b.className = 'daybtn';
    const num = document.createElement('span'); num.className = 'num'; num.textContent = k + 1;
    const t = document.createElement('span'); t.className = 't'; t.textContent = d.title;
    const r = document.createElement('span'); r.className = 'r'; r.textContent = `${a.name} to ${z.name}`;
    const m = document.createElement('span'); m.className = 'm';
    m.textContent = `${fmtKm(v.km[z.i] - v.km[a.i])}, ${fmtH(v.h[z.i] - v.h[a.i])}` + (d.via.length ? `, via ${d.via.join(' and ')}` : '');
    b.append(num, t, r, m);
    b.addEventListener('click', () => { state.a = d.a; state.z = d.z; syncSelects(); plan(); });
    li.append(b); el.days.append(li);
  });
  el.days.closest('.days').hidden = !days().length;
}
function markDay() {
  const k = dayIndex();
  [...el.days.querySelectorAll('.daybtn')].forEach((b, j) => b.setAttribute('aria-pressed', String(j === k)));
}

// ------------------------------------------------------------ controls and link
function syncSelects() {
  el.from.value = String(state.a); el.to.value = String(state.z);
}
function fillSelects(keepNames) {
  const st = version().stops;
  const opts = st.map((s, k) => `<option value="${k}"></option>`).join('');
  el.from.innerHTML = opts; el.to.innerHTML = opts;
  const label = s => s.note ? `${s.name} (${s.note.split(' point')[0].toLowerCase()} point)` : s.name;
  [...el.from.options].forEach((o, k) => { o.textContent = label(st[k]); });
  [...el.to.options].forEach((o, k) => { o.textContent = label(st[k]); });
  const find = n => st.findIndex(s => s.name === n);
  const ia = keepNames ? find(keepNames[0]) : -1, iz = keepNames ? find(keepNames[1]) : -1;
  const d0 = days()[0];
  state.a = ia >= 0 ? ia : d0 ? d0.a : 0;
  state.z = iz >= 0 ? iz : d0 ? d0.z : Math.min(st.length - 1, defaultEnd(st));
  syncSelects();
}
function defaultEnd(st) {  // a first ride of about 150 km
  const v = version(); const start = v.km[st[0].i];
  const k = st.findIndex(s => v.km[s.i] - start >= 150);
  return k > 0 ? k : st.length - 1;
}
function currentNames() {
  const st = version().stops;
  return [st[state.a]?.name, st[state.z]?.name];
}
function writeHash() {
  const [a, z] = currentNames();
  const h = [state.region, state.surface, state.ferry, a, z].map(encodeURIComponent).join('/');
  history.replaceState(null, '', '#' + h);
}
function readHash() {
  const p = location.hash.slice(1).split('/').map(decodeURIComponent);
  if (p.length < 5) return p[0] ? {region: p[0], surface: 'gravel', ferry: 'land', names: null} : null;
  return {region: p[0], surface: p[1] === 'paved' ? 'paved' : 'gravel', ferry: p[2] === 'ferry' ? 'ferry' : 'land', names: [p[3], p[4]]};
}

async function loadRegion(id, opts = {}) {
  state.region = id;
  const meta = state.regions.find(r => r.id === id);
  el.title.textContent = `Loading ${meta.name}…`;
  if (!cache[id]) {
    const res = await fetch('data/' + meta.file);
    if (!res.ok) throw new Error(`Could not load the route data for ${meta.name} (HTTP ${res.status}).`);
    cache[id] = await res.json();
  }
  state.data = cache[id];
  drawRoute(); drawStops(); fillDays();
  fillSelects(opts.names);
  if (opts.names && dayIndex() < 0) el.own.open = true;  // a shared link to a ride of one's own
  plan();
}

function onVersionChange(set) {
  const k = dayIndex(), names = currentNames();  // read before switching: a and z point into the old version's stops
  set();
  drawRoute(); drawStops(); fillDays(); fillSelects(names);
  const d = days()[Math.min(k, days().length - 1)];
  if (k >= 0 && d) { state.a = d.a; state.z = d.z; syncSelects(); }  // stay on the same day number
  plan();
}

el.region.addEventListener('change', () => loadRegion(el.region.value).catch(showError));
for (const r of document.querySelectorAll('input[name=surface]')) r.addEventListener('change', e => onVersionChange(() => { state.surface = e.target.value; }));
for (const r of document.querySelectorAll('input[name=ferry]')) r.addEventListener('change', e => onVersionChange(() => { state.ferry = e.target.value; }));
el.from.addEventListener('change', () => { state.a = +el.from.value; plan(); });
el.to.addEventListener('change', () => { state.z = +el.to.value; plan(); });
el.swap.addEventListener('click', () => { [state.a, state.z] = [state.z, state.a]; syncSelects(); plan(); });
el.gpx.addEventListener('click', downloadGpx);
el.whole.addEventListener('click', () => {
  const d = days(); if (!d.length) return;
  state.a = d[0].a; state.z = d[d.length - 1].z; syncSelects(); plan();
});
el.copy.addEventListener('click', async () => {
  try { await navigator.clipboard.writeText(location.href); flash(el.copy, 'Link copied'); }
  catch { flash(el.copy, 'Copy the address bar'); }
});

function showError(e) {
  el.err.hidden = false;
  el.err.textContent = e.message || String(e);
  el.title.textContent = 'Route data not available';
}

(async () => {
  try {
    const res = await fetch('data/regions.json');
    if (!res.ok) throw new Error(`Could not load the list of coasts (HTTP ${res.status}).`);
    state.regions = await res.json();
    // mainland coasts, then islands (round trips) in their own group
    el.region.replaceChildren();
    const groups = {false: null, true: null};
    for (const r of state.regions) {
      let parent = el.region;
      if (state.regions.some(x => x.island)) {
        const key = !!r.island;
        if (!groups[key]) { groups[key] = document.createElement('optgroup'); groups[key].label = key ? 'Islands (round trips)' : 'Coasts'; el.region.append(groups[key]); }
        parent = groups[key];
      }
      const o = document.createElement('option');
      o.value = r.id; o.textContent = `${r.name} (${r.km.toLocaleString('en')} km)`;
      parent.append(o);
    }
    const h = readHash();
    const start = h && state.regions.some(r => r.id === h.region) ? h : null;
    if (start) {
      state.surface = start.surface; state.ferry = start.ferry;
      $('s-' + start.surface).checked = true; $('f-' + start.ferry).checked = true;
    }
    const id = start ? start.region : state.regions[0].id;
    el.region.value = id;
    await loadRegion(id, {names: start ? start.names : null});
  } catch (e) { showError(e); }
})();
}
