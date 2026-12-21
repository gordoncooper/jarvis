// shell/shell.js: the interface around the world: the altimeter, the floating panels and inspector, the
// timeline, the top bar, search and commands, keys, back and forward, help and the data dialog.
//
// createShell(root, options) builds all of it inside one root element, starts the data source, and returns
// the pieces the public API (src/index.js) is made of. Nothing here touches the page outside the root except
// what the options allow: keys on window ('global' or 'focus'), the URL hash (hash: true) and window.__atlas
// (debug: true). destroy() removes every listener, timer, the renderer and the markup.
import { createStore } from '../core/store.js';
import { esc, rampCSS, rampGradient, clamp, STATUS_TEXT } from '../core/util.js';
import { row as rowHTML, cardHTML, tilesHTML, drawSparks, copyText } from './widgets.js';
import { sampleSource, itemsOf, DUMP_COMMAND } from '../data/source.js';
import { LAB_MODELS, modelSpec } from '../data/lab.js';
import { createStage } from '../gfx/stage.js';
import { createAtlas, ALTS, METRICS, NET_LENSES } from '../world/atlas.js';
import { EK } from '../world/net.js';
import { KEY_HTML } from '../world/key.js';
import { createTimeline } from './timeline.js';
import { MARKUP } from './markup.js';

/** A source that loads nothing: the host feeds data through the API. */
export const NO_SOURCE = { kind: 'none', async start() {}, stop() {} };

/**
 * opts (resolved by src/index.js): source, keys ('global' | 'focus' | 'none'), hash, view ({ altitude, lens,
 * mode }), prefs ({ get, set }), pixelRatio, dataDialog, chrome ('full' | 'bare'), debug, onError.
 */
export function createShell(root, opts) {
let dead = false;
const ac = new AbortController();
const on = (target, type, fn, o = {}) => target.addEventListener(type, fn, { ...o, signal: ac.signal });
// timers die with the shell
const timers = new Set();
const setTimeout = (fn, ms) => { const id = window.setTimeout(() => { timers.delete(id); if (!dead) fn(); }, ms); timers.add(id); return id; };
const clearTimeout = (id) => { window.clearTimeout(id); timers.delete(id); };
root.classList.add('atlas');
if (opts.chrome === 'bare') root.classList.add('bare');
root.innerHTML = MARKUP;
const $ = (sel) => root.querySelector(sel);
// keys act when allowed: everywhere ('global'), or while the pointer is over Atlas or focus is inside it ('focus')
let pointerIn = false;
on(root, 'pointerenter', () => (pointerIn = true)); on(root, 'pointerleave', () => (pointerIn = false));
const keysOn = () => opts.keys === 'global' || (opts.keys === 'focus' && (pointerIn || root.contains(document.activeElement)));

const store = createStore();
const stageEl = $('#stage'), labelsEl = $('#labels'), tip = $('#tip'), leftBody = $('#leftBody'), rightBody = $('#rightBody');
const ALT_IDS = ALTS.map((a) => a.id);

/* ---------------- the stage and the world ---------------- */
let stage, W;
try {
  stage = createStage(stageEl, { onFrame: (dt, T) => W?.update(dt, T), onPick, onHover, onDouble, pixelRatio: opts.pixelRatio });
} catch (e) {   // no WebGL (disabled, blocked, or a remote desktop without a GPU): say so instead of a blank page
  stageEl.dataset.loading = 'loading'; stageEl.classList.add('nogl');
  $('#load span').textContent = 'Atlas draws its world with WebGL, which this browser has turned off or cannot start. Turn on hardware acceleration, or open this on another device.';
  throw e;
}
stageEl.dataset.loading = 'loading';
// the panels floating over the world, in canvas pixels: labels keep off them
const panelRects = () => { const c = stage.canvas.getBoundingClientRect(); return ['#top', '#left', '#right', '#tl', '#alti', '#nav', '#camtools', '#fndPill'].map((s) => $(s)).filter((el) => el && el.getClientRects().length).map((el) => { const r = el.getBoundingClientRect(); return { x: r.left - c.left, y: r.top - c.top, w: r.width, h: r.height }; }); };
W = createAtlas({ stage, store, labelsEl, blockers: panelRects, prefs: opts.prefs });
if (opts.debug) window.__atlas = { store, stage, W };      // for tests and the console
requestAnimationFrame(() => !dead && layoutInsets());

function onPick(e) { store.select(W.pick(e), { from: 'scene' }); }
/** Double-click: fly to what is under the cursor, or zoom in on that spot. */
function onDouble(e) {
  const id = W.pick(e);
  if (id) { store.select(id, { from: 'scene' }); W.flyTo(id); commit(true); }
  else { stage.orbit.zoomAt(e, stage.canvas.getBoundingClientRect()); camTouch(); }
}
function onHover(e) {
  if (!e) { store.setHover(null); W.setHover(null); tip.hidden = true; return; }
  const id = W.pick(e);
  store.setHover(id); W.setHover(id);
  stage.canvas.style.cursor = id ? 'pointer' : 'grab';
  const t = id ? W.tip(id) : '';
  tip.hidden = !t;
  if (t) { const rr = root.getBoundingClientRect(); tip.textContent = t; tip.style.left = Math.min(e.clientX - rr.left + 14, rr.width - tip.offsetWidth - 8) + 'px'; tip.style.top = e.clientY - rr.top + 16 + 'px'; }
}
labelsEl.addEventListener('click', (e) => { const b = e.target.closest('.lb[data-id]'); if (b && !/^(band:|pending)/.test(b.dataset.id)) store.select(b.dataset.id, { from: 'label' }); });

/* ---------------- panels and the camera's free space ---------------- */
function layoutInsets() {
  const rr = root.getBoundingClientRect(), w = rr.width, h = rr.height;
  // the interface's breakpoints follow the root's own width, not the window's
  root.classList.toggle('w-lg', w <= 1380); root.classList.toggle('w-md', w <= 1100); root.classList.toggle('w-sm', w <= 760);
  const small = w <= 760, rect = (sel) => { const r = $(sel).getBoundingClientRect(); return { left: r.left - rr.left, right: r.right - rr.left, top: r.top - rr.top, bottom: r.bottom - rr.top }; };
  const shown = (sel) => $(sel).getClientRects().length > 0;
  const L = root.classList.contains('noleft') || !shown('#left') ? null : rect('#left'), R = root.classList.contains('noright') || !shown('#right') ? null : rect('#right');
  const al = shown('#alti') ? rect('#alti') : { right: 0, top: h }, top = shown('#top') ? rect('#top').bottom : 0, tl = shown('#tl') ? rect('#tl').top : h;
  // the back/forward pill floats in the world: it does not push the middle down
  stage.insets({ l: small ? 0 : Math.max(L ? L.right : 0, al.right), r: R && !small ? w - R.left : 0, t: top, b: h - (small ? Math.min(tl, al.top) : tl) });
  W.labels.resetSizes();
}
const ro = new ResizeObserver(() => !dead && layoutInsets());
ro.observe(root);
function fold(which, on) { root.classList.toggle('no' + which, on); root.querySelector('.unfold.left').hidden = !root.classList.contains('noleft'); layoutInsets(); }
on(root, 'click', (e) => { const f = e.target.closest('[data-fold]'); if (f) fold(f.dataset.fold, !root.classList.contains('no' + f.dataset.fold)); });
let pinned = false;
/** The inspector shows while something is selected, and the findings when asked for (W, or the pill). */
function syncRight() {
  const hide = focusMode || (!store.sel && !pinned);
  if (root.classList.contains('noright') !== hide) { root.classList.toggle('noright', hide); layoutInsets(); }
}
$('#fndPill').addEventListener('click', () => { pinned = true; renderRight(); syncRight(); commit(); });
root.classList.add('noright');
if (root.getBoundingClientRect().width <= 760) { root.classList.add('noleft'); root.querySelector('.unfold.left').hidden = false; }

/* ---------------- back and forward: every step remembers what the world showed ----------------
   A step is the altitude, lens, layers and colors, the machines' metric, the selection, whether the findings
   were open, and the camera (X-ray is a setting, not a step). Navigating (changing altitude or lens, selecting, flying) makes a
   new step once things settle; turning or zooming the camera by hand updates the current step's camera, so going
   back and then forward returns to exactly where you were looking. */
const H = { list: [], i: -1, t: 0, restoring: false };
const snap = () => ({ alt: W.st.alt, lens: W.st.lens, mode: W.st.mode, colorBy: W.st.colorBy, layers: { ...W.st.layers }, dnsEdges: W.st.dnsEdges,
  sel: store.sel, pinned, cam: W.camState() });
const stepKey = (s) => JSON.stringify([s.alt, s.alt === 2 ? s.lens : '', s.alt === 2 ? '' : s.mode, s.colorBy, s.layers, s.dnsEdges, s.sel, s.pinned]);
const camMoved = (a, b) => a.t.distanceTo(b.t) + Math.abs(a.p.distanceTo(a.t) - b.p.distanceTo(b.t)) > 0.04 * a.p.distanceTo(a.t);
/** Something navigated: record a step once the world has settled. force: a camera jump counts as a step. */
function commit(force = false) {
  clearTimeout(H.t);
  H.t = setTimeout(function run() {
    if (!W.built || H.restoring) return;
    if (W.busy || stage.orbit.busy) { H.t = setTimeout(run, 250); return; }
    const s = snap(), cur = H.list[H.i];
    if (cur && stepKey(cur) === stepKey(s) && !(force && camMoved(cur.cam, s.cam))) { cur.cam = s.cam; return; }
    H.list = H.list.slice(0, H.i + 1); H.list.push(s);
    if (H.list.length > 80) H.list.shift();
    H.i = H.list.length - 1; navUI();
  }, 600);
}
/** The camera was moved by hand: the current step remembers it. */
let camT = 0;
function camTouch() { clearTimeout(camT); camT = setTimeout(() => { if (!H.restoring && H.list[H.i] && !stage.orbit.busy) H.list[H.i].cam = W.camState(); }, 350); }
function go2(step) {
  const j = H.i + step;
  if (j < 0 || j >= H.list.length || !W.built) return;
  if (!H.restoring && H.list[H.i]) H.list[H.i].cam = W.camState();
  H.i = j; restore(H.list[j]);
}
const back = () => go2(-1), forward = () => go2(1);
function restore(e) {
  H.restoring = true; clearTimeout(H.t);
  const st = W.st;
  st.mode = e.mode; st.colorBy = e.colorBy; Object.assign(st.layers, e.layers); st.dnsEdges = e.dnsEdges; st.lens = e.lens;
  pinned = e.pinned;
  if (e.alt !== st.alt) W.setAlt(e.alt, { cam: e.cam });
  else { W.applyLens(); stage.orbit.flyTo(e.cam.p, e.cam.t, 1000); }
  store.select(e.sel, { from: 'history' });
  W.setMode(e.mode);
  renderLeft(); renderRight(); syncRight(); tl.draw(); setHash(); navUI();
  const t0 = performance.now();
  (function idle() { if (performance.now() - t0 < 900 || W.busy || stage.orbit.busy) setTimeout(idle, 200); else H.restoring = false; })();
}
function resetHistory() { H.list = []; H.i = -1; navUI(); commit(); }
$('#navBack').addEventListener('click', back);
$('#navFwd').addEventListener('click', forward);
// the mouse's own back and forward buttons
on(window, 'mouseup', (e) => { if ((e.button === 3 || e.button === 4) && keysOn()) { e.preventDefault(); e.button === 3 ? back() : forward(); } });

/** The breadcrumb: the altitude (and lens), what the selection sits in, the selection. */
function crumbs() {
  if (!W.built) return [];
  const a = W.st.alt, A = W.A, lens = W.net.lensesNow().find((l) => l.id === W.st.lens);
  const out = [{ t: ALTS[a].t + (a === 2 && lens ? ' · ' + lens.t : ''), top: 1 }];
  const id = store.sel; if (!id) return out;
  const r = A.R[id], dv = W.hw.byId(id);
  let parent = null;
  if (r?.kind === 'Pod') parent = a === 2 ? 'ns:' + r.ns : r.node?.id ?? null;
  else if (r?.ns && r.kind !== 'Namespace' && a === 2) parent = 'ns:' + r.ns;
  if (parent && A.R[parent]) out.push({ t: A.R[parent].short || A.R[parent].name, id: parent });
  const d = dv && !dv.nodeRec ? { t: dv.name, k: 'Switch' } : id === 'lab:router' ? { t: 'Router · LAN', k: 'Lab' } : W.net.describe0(id);
  out.push({ t: (d.t || id).replace(/^[^/]+\//, r?.kind === 'Pod' || r?.ns ? '' : '$&'), k: (d.k || '').replace(/ ·.*/, ''), cur: 1 });
  return out;
}
function navUI() {
  $('#navBack').disabled = H.i <= 0; $('#navFwd').disabled = H.i >= H.list.length - 1;
  const cs = crumbs();
  $('#crumbs').innerHTML = cs.map((c, i) => `<li>${c.cur ? `<span class="cur" title="${esc(c.t)}">${esc(c.t)}${c.k ? `<small>${esc(c.k)}</small>` : ''}</span>`
    : `<button type="button" data-crumb="${i}" title="${c.top ? 'Clear the selection and reset the view' : 'Select ' + esc(c.t)}">${esc(c.t)}</button>`}</li>`).join('');
  $('#crumbs').dataset.ids = JSON.stringify(cs.map((c) => c.id ?? null));
  const f = $('#camtools [data-cam=focus]'); f.disabled = !store.sel || !W.placed?.(store.sel);
  $('#camtools [data-cam=labels]').setAttribute('aria-pressed', String(W.st.labels));
  $('#camtools [data-cam=xray]').setAttribute('aria-pressed', String(W.st.xray));
  $('#camtools [data-cam=fx]').setAttribute('aria-pressed', String(stage.Q.fx));
}
$('#crumbs').addEventListener('click', (e) => {
  const b = e.target.closest('[data-crumb]'); if (!b) return;
  const id = JSON.parse($('#crumbs').dataset.ids)[+b.dataset.crumb];
  if (id) go(id);
  else { store.select(null, { from: 'crumb' }); W.reset(); commit(true); }
});
function toggleXray() { W.setXray(!W.st.xray); renderRight(); navUI(); }
$('#camtools').addEventListener('click', (e) => {
  const b = e.target.closest('[data-cam]'); if (!b || b.disabled) return;
  const k = b.dataset.cam;
  if (k === 'in' || k === 'out') { stage.orbit.zoomBy(k === 'in' ? 0.7 : 1 / 0.7); camTouch(); }
  else if (k === 'home') { W.reset(); commit(true); }
  else if (k === 'focus') { W.flyTo(store.sel); commit(true); }
  else if (k === 'labels') { W.st.labels = !W.st.labels; renderLeft(); navUI(); }
  else if (k === 'xray') toggleXray();
  else if (k === 'fx') { stage.setFx(!stage.Q.fx); navUI(); }
});
stage.canvas.addEventListener('pointerup', camTouch);
stageEl.addEventListener('wheel', camTouch, { passive: true });

/* ---------------- the altimeter ---------------- */
function renderAlti() {
  const a = W.st.alt;
  $('#alti').innerHTML = [2, 1, 0].map((i, k) => `${k ? '<span class="rail" aria-hidden="true"></span>' : ''}<button type="button" data-alt="${i}" aria-current="${a === i}" ${i === 0 && !W.hasLab ? 'disabled title="No lab layout for this cluster"' : `title="${esc(ALTS[i].t)} (${i === 2 ? '↑' : i === 0 ? '↓' : '↑↓'})"`}><i></i><span>${esc(ALTS[i].t)}</span></button>`).join('') + '<kbd>↑↓</kbd>';
}
$('#alti').addEventListener('click', (e) => { const b = e.target.closest('[data-alt]'); if (b && !b.disabled) W.setAlt(+b.dataset.alt); });

/* ---------------- left panel: what this altitude is about, and its controls ---------------- */
const modelLabel = (dv) => modelSpec(dv.model)?.label || dv.d?.manifest?.name || dv.model;
const STX = { ok: 'OK', warn: 'WARN', bad: 'CRITICAL', down: 'DOWN', locate: 'LOCATING' };
function devRows(list) {
  return `<div class="devlist">${list.map((dv) => `<button type="button" class="dev" data-go="${esc(dv.id)}" aria-current="${store.sel === dv.id}"><span class="dot"></span><b>${esc(dv.nodeRec?.short || dv.name)}<small>${esc(dv.kind === 'node' ? dv.ip : modelLabel(dv))}</small></b><em class="num"></em><span class="mb"><i></i></span></button>`).join('')}</div>`;
}
function metricSeg() {
  const m = METRICS.find((x) => x.id === W.st.mode);
  return `<h3>Color by</h3><div class="seg" role="group" aria-label="Metric">${METRICS.map((x, i) => `<button type="button" data-mode="${x.id}" aria-pressed="${W.st.mode === x.id}" title="${esc(x.t)} (${i + 1})">${esc(x.b || x.t)}</button>`).join('')}</div>
  <div class="ramp"><div class="g" style="background:${rampGradient()}"></div><div class="ax"><span>${esc(m.axis[0])}</span><span>${esc(m.axis[1])}</span></div></div>`;
}
const sw = (id, t, sub, on) => `<label class="sw"><input type="checkbox" id="${id}"${on ? ' checked' : ''}><span class="knob"></span><span>${esc(t)}<small>${esc(sub)}</small></span></label>`;
function renderLeft() {
  if (!W.built) return;
  const a = W.st.alt, A = W.A, hw = W.hw;
  let h = `<h1 class="ph">${esc(ALTS[a].t)}</h1><p class="pd">${esc(ALTS[a].d)}</p>`;
  if (a === 0) {
    h += metricSeg() + `<h3>On the shelf</h3>` + devRows(hw.devices) +
      `<div class="toggles">${sw('tFlows', 'Flows', 'Traffic on the Ethernet, power on the cords', W.st.flows)}${sw('tLabels', 'Labels', 'Names and readings over each box', W.st.labels)}</div>
      <p class="note">Cabling and which box is which come from the env's lab layout file: they cannot be read from Kubernetes.</p>`;
  } else if (a === 1) {
    const nodes = hw.devices.filter((d) => d.kind === 'node'), sws = hw.devices.filter((d) => d.kind !== 'node');
    h += metricSeg() + `<h3>Nodes</h3>` + devRows(nodes) + (sws.length ? `<h3>Switches</h3>` + devRows(sws) : '') +
      (W.pending.length ? `<h3>Not scheduled</h3>${W.pending.map((p) => rowHTML(p.id, p.name, p.ns + (p.phase ? ' · ' + p.phase : ''), '', 'warn')).join('')}` : '') +
      `<div class="toggles">${sw('tLabels', 'Labels', 'Node names and readings', W.st.labels)}</div>
      <p class="note">Each pod stands on the node that runs it: white, pink on the host network, amber or red when it is unhealthy. The glow under a node is its ${esc(METRICS.find((x) => x.id === W.st.mode).t.toLowerCase())}. ${W.hasLab ? 'The lines are the real cables, pulsing with each link\'s traffic.' : 'This cluster has no lab layout, so its nodes are drawn as generic machines.'}</p>`;
  } else {
    const ls = W.net.lensesNow();
    const badge = (l) => {
      if (l.id === 'health') { const n = A.issues.length; return `<span class="badge${!n ? ' ok' : A.issues.some((i) => i.sev === 'bad') ? '' : ' warn'}">${n}</span>`; }
      if (l.id === 'jarvis') { const n = A.japps.reduce((t, x) => t + x.find.filter((f) => f.sev !== 'info').length, 0); return `<span class="badge${!n ? ' ok' : A.japps.some((x) => x.sev === 'bad') ? '' : ' warn'}">${n}</span>`; }
      return '';
    };
    let prev = null;
    h += '<h3>Lenses</h3><nav class="lenses" aria-label="Lenses">' + ls.map((l, i) => {
      const g = l.id === 'combined' ? 'c' : l.report ? 'r' : 'v', sep = prev && g !== prev ? '<span class="sep" aria-hidden="true"></span>' : ''; prev = g;
      return `${sep}<button type="button" class="lens" data-lens="${l.id}" aria-current="${W.st.lens === l.id}" title="${esc(l.d)}"><span>${esc(l.t)}</span>${badge(l)}<kbd class="kbd">${i + 1}</kbd></button>`;
    }).join('') + '</nav>';
    const P = W.net.lensPanel(W.st.lens);
    h += `<div class="lensp">${P.ctl.replace(/<h3>Pods<\/h3><div class="seg"[^]*?<\/div>/, '')}</div>`;
  }
  const f = document.activeElement, key = leftBody.contains(f) ? (f.id ? '#' + f.id : ['lens', 'mode', 'preset', 'group', 'color', 'go'].map((k) => f.dataset[k] != null && `[data-${k}="${CSS.escape(f.dataset[k])}"]`).find(Boolean)) : null;
  leftBody.innerHTML = h;
  if (key) leftBody.querySelector(key)?.focus();
  refreshLeft();
}
/** Live numbers in the left panel's device rows, without rebuilding it. */
function refreshLeft() {
  leftBody.querySelectorAll('.dev[data-go]').forEach((b) => {
    const dv = W.hw.byId(b.dataset.go); if (!dv) return;
    const m = W.hw.metric(dv, W.st.mode), s = store.status(dv.id).s;
    b.querySelector('.dot').className = 'dot ' + s;
    b.querySelector('em').textContent = store.metrics ? m.txt : '–';
    const i = b.querySelector('.mb i'); i.style.width = (clamp(m.x, 0, 1) * 100).toFixed(1) + '%'; i.style.background = rampCSS(m.x);
  });
}
leftBody.addEventListener('click', (e) => {
  const t = e.target.closest('[data-mode],[data-lens],[data-preset],[data-group],[data-color],[data-go]'); if (!t) return;
  if (t.dataset.mode) { W.setMode(t.dataset.mode); renderLeft(); tl.draw(); setHash(); commit(); }
  else if (t.dataset.lens) { W.setLens(t.dataset.lens); }
  else if (t.dataset.group) { const ks = t.dataset.group.split(','), on = !ks.every((k) => W.st.layers[k]); ks.forEach((k) => (W.st.layers[k] = on ? 1 : 0)); W.applyLens(); }
  else if (t.dataset.preset) { const P = W.net.PRESET[t.dataset.preset]; Object.keys(W.st.layers).forEach((k) => (W.st.layers[k] = P.ks.includes(k) ? 1 : 0)); W.applyLens(); }
  else if (t.dataset.color) { W.st.colorBy = t.dataset.color; W.applyLens(); }
  else if (t.dataset.go) go(t.dataset.go);
});
leftBody.addEventListener('change', (e) => {
  const id = e.target.id;
  if (id.startsWith('ly-')) { W.st.layers[id.slice(3)] = e.target.checked ? 1 : 0; W.applyLens(); }
  else if (id === 'dnsE') { W.st.dnsEdges = e.target.checked; W.applyLens(); }
  else if (id === 'tFlows') W.st.flows = e.target.checked;
  else if (id === 'tLabels') W.st.labels = e.target.checked;
});
/** A row or chip was clicked: a lens, a detection, or something to select and fly to. */
function go(id) {
  if (id.startsWith('lens:')) { W.setLens(id.slice(5)); return; }
  store.select(id, { from: 'list' });
  if (W.placed(id)) { W.flyTo(id); commit(true); }            // a detection is a card, not a place: the camera stays
}

/* ---------------- right panel: the selection, or what is worth a look ---------------- */
function card(id) {
  const A = W.A, hw = W.hw, dv = hw.byId(id), r = A.R[id];
  if (id.startsWith('phys|')) {
    const a = W.physOf(id), l = a?.link, x = l && store.at(l.a[0]);
    return { kind: 'Cable · Ethernet', title: a ? W.linkName(a) : id, made: 'From the lab layout: which port is cabled to which. Kubernetes cannot see cables.',
      rows: l ? [['From', `${l.a[0]} ${l.a[1]}`], ['To', `${l.b[0]} ${l.b[1]}`], ['Link', l.speed], ...(x?.kind === 'node' ? [['Traffic', `${(x.rx + x.tx).toFixed(2)} Gb/s of 2.5`]] : store.metrics ? [['Uplink', `${Math.round(store.metrics.uplink.util * 100)}% of 1 Gb/s`]] : [])] : [],
      actions: [{ act: 'fly', t: 'Fly to it' }] };
  }
  if (id === 'lab:router') {
    const l = W.lab.links.find((x) => x.kind === 'wan');
    return { kind: 'From the lab layout', title: 'Router · LAN', made: 'Where the lab meets the rest of the network. Traffic from outside comes in here and down the switches to the node that publishes the port. Kubernetes cannot see it; the layout names it.',
      rows: l ? [['Cabled to', `${W.hw.devices.find((d) => d.key === l.a[0])?.name || l.a[0]} ${l.a[1]}`], ['Link', l.speed], ['Peer', l.peer || 'not named']] : [], actions: [{ act: 'fly', t: 'Fly to it' }] };
  }
  if (id.startsWith('seg:')) {
    const a = W.arcOf(id), fs = a ? a.edges.map((k) => W.FL.find((f) => f.key === k)).filter(Boolean) : [];
    const nm = (x) => W.hw.byId(x)?.name ?? (x === 'lab:router' ? 'Router · LAN' : W.net.describe0(x).t);
    return { kind: 'Cable · ' + (a ? EK[a.k].t : ''), title: a ? nm(a.ids[0]) + ' to ' + nm(a.ids[1]) : id,
      made: 'One stretch of cable that several paths share. Selecting it lights every path that runs through it.',
      rows: [['Carries', fs.map((f) => f.meta.t).join('\n')], ['Read from', 'The lab layout for the cabling; ' + (fs[0] ? W.net.RF[fs[0].k] : '')]], actions: [{ act: 'fly', t: 'Fly to it' }] };
  }
  const d = dv && !dv.nodeRec ? { k: 'Switch', t: dv.name, made: 'A physical device from the lab layout. It is not part of Kubernetes, so only the layout and its own telemetry describe it.', rows: [] } : W.net.describe(id);
  const c = { kind: d.k, title: d.t, made: d.made, rows: (d.rows || []).slice(), cmd: d.cmd, actions: [], sections: [] };
  if (dv || r?.kind === 'Node') {
    const s = store.status(id); c.status = { s: s.s, t: r?.kind === 'Node' && s.s === 'ok' ? 'READY' : STX[s.s] };
    const why = s.why.filter((w) => !/Ready|NetworkUnavailable/.test(w.t));
    if (why.length) c.sections.push({ h: 'Alerts', html: why.map((w) => `<div class="li ${w.sev}">${esc(w.t)}</div>`).join('') });
  } else if (A.st[id]) c.status = { s: A.st[id], t: STATUS_TEXT[A.st[id]] };
  const a = W.st.alt;
  if (dv) {
    c.rows.unshift(['Hardware', modelLabel(dv) + ' · ' + dv.key + (dv.layout.extras ? ', ' + dv.layout.extras.map((e) => e.name).join(', ') : '') + (W.lab.synthetic ? ' (generic: no lab layout)' : '')]);
    c.tiles = tiles(dv);
    if (dv.kind === 'node' && r) {
      const pods = r.pods.filter((p) => !p.svclb), lb = r.pods.length - pods.length;
      if (pods.length) c.sections.push({ h: `Pods (${pods.length}${lb ? ` and ${lb} svclb` : ''})`, html: `<div class="pods">${pods.map((p) => `<button type="button" class="pod" data-go="${esc(p.id)}" title="${esc(p.ns + '/' + p.name)}"><i style="background:${A.st[p.id] === 'bad' ? '#ff4d5e' : A.st[p.id] === 'warn' ? '#ffc233' : p.hostNet ? '#ff6fb5' : '#dde5f0'}"></i>${esc(p.name.replace(/-[a-z0-9]{8,10}-[a-z0-9]{5}$/, ''))}</button>`).join('')}</div>` });
    }
    const x = store.at(dv.key);
    if (x?.ports) c.sections.push({ h: 'Ports', html: `<table class="pt"><thead><tr><th>Port</th><th>To</th><th>Link</th><th class="r">Load</th></tr></thead><tbody>${Object.entries(x.ports).map(([p, v]) => `<tr><td>${p}</td><td>${esc(hw.devices.find((q) => q.key === v.peer)?.name || v.peer || '')}</td><td>${esc(v.link)}</td><td class="r"><span class="ub"><i style="width:${(clamp(v.util, 0, 1) * 100).toFixed(0)}%;background:${rampCSS(v.util)}"></i></span>${Math.round(v.util * 100)}%</td></tr>`).join('')}</tbody></table>` });
    c.actions.push({ act: 'locate', t: store.located.has(id) ? 'Stop locating' : 'Locate', pressed: store.located.has(id) });
    if (a !== 0 && W.hasLab) c.actions.push({ act: 'alt0', t: 'See the box' });
    if (a !== 1) c.actions.push({ act: 'alt1', t: 'On the Floor' });
    if (a !== 2 && dv.kind === 'node') c.actions.push({ act: 'alt2', t: 'Up to Network' });
  }
  if (r?.kind === 'Node' && r.gpus?.length) {
    c.sections.push({
      h: `GPUs (${r.gpus.length})`,
      html: r.gpus.map((g) => {
        const sub = [g.memory, g.driver ? `driver ${g.driver}` : ''].filter(Boolean).join(' · ');
        return g.claimedBy
          ? rowHTML(g.claimedBy.id, g.product, sub + ` · claimed by ${g.claimedBy.ns}/${g.claimedBy.name}`, 'IN USE', 'ok')
          : `<div class="li">${esc(g.product)}${sub ? ` <small>${esc(sub)}</small>` : ''} · <em>Free</em></div>`;
      }).join(''),
    });
  }
  if (r?.kind === 'Pod') {
    const pm = store.metrics?.pods?.[`${r.ns}/${r.name}`];
    if (pm) {
      const kbps = (pm.rx_kbps || 0) + (pm.tx_kbps || 0);
      c.tiles = [
        { k: 'CPU', v: pm.cpu_m >= 1000 ? (pm.cpu_m / 1000).toFixed(2) : Math.round(pm.cpu_m), u: pm.cpu_m >= 1000 ? 'cores' : 'm' },
        { k: 'Memory', v: pm.mem_mi >= 1024 ? (pm.mem_mi / 1024).toFixed(2) : Math.round(pm.mem_mi), u: pm.mem_mi >= 1024 ? 'GiB' : 'MiB' },
        { k: 'Net RX', v: pm.rx_kbps >= 1000 ? (pm.rx_kbps / 1000).toFixed(2) : Math.round(pm.rx_kbps), u: pm.rx_kbps >= 1000 ? 'Mb/s' : 'kb/s' },
        { k: 'Net TX', v: pm.tx_kbps >= 1000 ? (pm.tx_kbps / 1000).toFixed(2) : Math.round(pm.tx_kbps), u: pm.tx_kbps >= 1000 ? 'Mb/s' : 'kb/s' },
      ];
      if (kbps < 0) c.tiles = null;
    }
    if (r.gpuClaim) c.rows.unshift(['GPU', `${r.gpuClaim.product}${r.gpuClaim.memory ? ' (' + r.gpuClaim.memory + ')' : ''}`]);
    if (r.node) c.rows.unshift(['Runs on', r.node.name + ' · ' + r.node.ip]);
    if (r.node) c.actions.push({ act: 'node', t: 'Its node' });
    c.actions.push(a === 2 ? { act: 'alt1', t: 'Down to its node' } : { act: 'alt2', t: 'Up to its namespace' });
  }
  if ((!dv || a !== 0) && W.placed(id)) c.actions.unshift({ act: 'fly', t: 'Fly to it' });
  c.actions.push({ act: 'xray', t: 'X-ray', pressed: W.st.xray });
  if (store.playT != null && dv) c.sections.unshift({ h: 'Replay', html: `<p class="replay-note">Readings from ${fmtAgo(store.metrics.t - store.playT)} ago. Live returns to now.</p>` });
  return c;
}
const fmtAgo = (s) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
function tiles(dv) {
  const m = store.metrics?.dev[dv.key], x = store.at(dv.key); if (!m || !x) return null;
  if (dv.kind === 'node') {
    const t2 = x.temp != null
      ? { k: 'Temp', v: x.temp.toFixed(0), u: '°C', spark: m.h.temp, max: 100, color: '#ff8a1f' }
      : { k: 'Memory', v: x.mem != null ? Math.round(x.mem) : '–', u: x.mem != null ? '%' : '', spark: m.h.mem, max: 100, color: '#7a8bff' };
    const t4 = x.w != null
      ? { k: 'Power', v: x.w.toFixed(1), u: 'W', spark: m.h.w, color: '#ff9f43' }
      : { k: 'Disk', v: x.disk != null ? Math.round(x.disk) : '–', u: x.disk != null ? '%' : '', color: '#ff9f43' };
    return [
      { k: 'CPU', v: Math.round(x.cpu || 0), u: '%', spark: m.h.cpu, max: 100, color: '#3ddc84' },
      t2,
      { k: 'Network', v: ((x.rx || 0) + (x.tx || 0)).toFixed(2), u: 'Gb/s', spark: m.h.net, max: 5, color: '#4fd8ff' },
      t4,
    ];
  }
  return [
    { k: 'Throughput', v: Math.round(x.tput || 0), u: '%', spark: m.h.tput, max: 100, color: '#4fd8ff' },
    ...(x.w != null ? [{ k: 'Power', v: x.w.toFixed(1), u: 'W', spark: m.h.w, color: '#ff9f43' }] : []),
  ];
}
let shown = undefined, shownSig = '';
function renderRight(soft) {
  if (!W.built) return;
  const id = store.sel;
  if (id) {
    const c = card(id), sig = JSON.stringify([id, W.st.alt, W.st.xray, c.status, c.actions, (c.sections || []).map((s) => s.html), c.rows]), t = rightBody.querySelector('.tiles');
    if (soft && shown === id && sig === shownSig && t && c.tiles) t.innerHTML = tilesHTML(c.tiles);
    else if (!soft || shown !== id || sig !== shownSig) rightBody.innerHTML = cardHTML(c).replace('<div class="card-k"><span>', `<div class="card-k"><span>${H.i > 0 ? '<button type="button" class="cb" data-act="back" title="Back (Alt+←)">‹ Back</button>' : ''}`);
    lastRight = '';
    drawSparks(rightBody, c); shown = id; shownSig = sig;
    return;
  }
  shown = null;
  const A = W.A, a = W.st.alt;
  let h = '';
  if (store.playT != null) h += `<p class="replay-note">Replaying ${fmtAgo(store.metrics.t - store.playT)} ago. The machines, their lights and readings show that moment; the cluster objects are as last read.</p>`;
  if (a === 2) h += W.net.lensPanel(W.st.lens).fnd || '';
  else {
    const al = Object.entries(store.metrics?.alerts || {}).flatMap(([k, v]) => v.map((x) => ({ k, ...x })));
    h += `<h3>Now</h3>` + (al.length ? al.map((x) => { const dv = W.hw.devices.find((d) => d.key === x.k); return rowHTML(dv?.id || x.k, x.t, dv?.name || x.k, '', x.sev); }).join('') : `<p class="note">${store.metrics ? 'No alerts from the machines.' : 'No telemetry for this cluster.'}</p>`);
    h += W.net.worth();
  }
  if (A.det.length) h += `<h3>Found on this cluster</h3><div class="det">${A.det.map((d) => `<button type="button" data-go="det:${esc(d.id)}"${d.id === 'jarvis' ? ' class="j"' : ''}><i></i>${esc(d.t)}</button>`).join('')}</div>`;
  h += '<p class="note">Click anything in the world, cables and labels included, or a row here, to see what it is and where it was read from.</p>';
  h = `<div class="card-k"><span>Findings</span><button class="x" type="button" data-act="unpin" aria-label="Hide" title="Hide (W)">×</button></div>` + h;
  const nf = A.issues.length + Object.values(store.metrics?.alerts || {}).flat().length;
  $('#fndN').textContent = nf; $('#fndN').className = 'badge' + (!nf ? ' ok' : A.issues.some((i) => i.sev === 'bad') ? '' : ' warn');
  if (h !== lastRight) { rightBody.innerHTML = h; lastRight = h; }
}
let lastRight = '';
rightBody.addEventListener('click', (e) => {
  const b = e.target.closest('[data-act],[data-go]'); if (!b) return;
  const id = store.sel;
  if (b.dataset.go) return go(b.dataset.go);
  const act = b.dataset.act;
  if (act === 'close') store.select(null);
  else if (act === 'unpin') { pinned = false; syncRight(); commit(); }
  else if (act === 'fly') { W.flyTo(id); commit(true); }
  else if (act === 'back') back();
  else if (act === 'xray') toggleXray();
  else if (act === 'locate') store.toggleLocate(id);
  else if (act === 'copy') copyText(b, rightBody.querySelector('.cmd code').textContent);
  else if (act === 'node') go(W.A.R[id].node.id);
  else if (act.startsWith('alt')) { W.setAlt(+act.slice(3)); setTimeout(() => W.flyTo(id), 50); }
});

/* ---------------- timeline ---------------- */
function tlValue(d, i, md, text) {
  const H = d.h, f = (v, s, k) => (text ? s : v / k);
  if (d.kind === 'node') {
    if (md === 'temp') { const v = H.temp?.[i]; return v == null ? null : text ? Math.round(v) + ' °C' : (v - 30) / 60; }
    if (md === 'net') { const v = H.net?.[i]; return v == null ? null : f(v, v.toFixed(2) + ' Gb/s', 5); }
    if (md === 'power') { const v = H.w?.[i]; return v == null ? null : f(v, v.toFixed(1) + ' W', 60); }
    const v = H.cpu?.[i]; return v == null ? null : f(v, Math.round(v) + '%', 100);
  }
  if (md === 'power') { const v = H.w?.[i]; return v == null ? null : f(v, v.toFixed(1) + ' W', 60); }
  const v = H.tput?.[i]; return v == null ? null : f(v, Math.round(v) + '% throughput', 100);
}
const tl = createTimeline($('#tl'), store, {
  rows: () => (W.built ? W.hw.devices.filter((d) => store.metrics?.dev[d.key]).map((d) => ({ id: d.id, key: d.key, name: d.nodeRec?.short || d.name })) : []),
  value: tlValue, mode: () => W.st.mode, describe: (m) => METRICS.find((x) => x.id === m).t + (m === 'cpu' || m === 'temp' ? '' : ' (switches: throughput)'),
  onSelect: (id) => go(id),
});

/* ---------------- top bar ---------------- */
function updateTop() {
  const A = store.cluster, m = store.metrics, own = store.source.kind !== 'sample';
  $('#srcName').textContent = own ? store.source.name.toUpperCase() : 'SAMPLE DATA';
  $('#srcBtn').classList.toggle('own', own);
  $('#ctxName').textContent = 'k3s · ' + (store.lab?.name || (own ? 'your cluster' : 'cluster'));
  const rBtn = $('#refreshBtn');
  if (rBtn) {
    const liveSrc = store.source.kind === 'live' && typeof source.refresh === 'function';
    rBtn.hidden = !liveSrc;
    if (liveSrc) {
      const s = store.source.fetchedAt ? Math.max(0, Math.round((Date.now() - Date.parse(store.source.fetchedAt)) / 1000)) : 0;
      $('#refreshAge').textContent = s < 45 ? 'just now' : `${Math.floor(s / 60)}m ago`;
    }
  }
  const live = $('#live'); live.hidden = !m;
  live.classList.toggle('replay', store.playT != null);
  live.querySelector('span').textContent = store.playT != null ? 'REPLAY −' + fmtAgo(m.t - store.playT) : store.paused ? 'PAUSED' : 'LIVE';
  if (!A) return;
  const ready = A.nodes.filter((n) => n.ready).length, pods = A.pods.filter((p) => !p.svclb), pr = pods.filter((p) => p.ready || p.phase === 'Succeeded').length;
  const bad = A.issues.filter((i) => i.sev === 'bad').length, alerts = Object.values(m?.alerts || {}).flat();
  let score = 100 - bad * 8 - (A.issues.length - bad) * 3 - (A.nodes.length - ready) * 15;
  for (const a of alerts) score -= a.sev === 'bad' ? 12 : 5;
  score = Math.max(0, Math.min(100, Math.round(score)));
  $('#hScore').textContent = score; ring(score);
  const k = [
    ['Nodes', `${ready}<em>/${A.nodes.length} ready</em>`, ready < A.nodes.length ? 'bad' : '', 'floor', 'The machines on the Floor'],
    ['Pods', `${pr}<em>/${pods.length} ready</em>`, pr < pods.length ? 'warn' : '', 'floor', 'Where the pods run, on the Floor'],
    ['Findings', `${A.issues.length}<em>${bad ? ' · ' + bad + ' broken' : ''}</em>`, bad ? 'bad' : A.issues.length ? 'warn' : '', 'health', 'The Health lens'],
    ...(m ? [
      ['CPU', `${Math.round(m.totals.cpu || 0)}<em>%</em>`, '', 'cpu', 'Color the machines by CPU'],
      m.totals.watts != null
        ? ['Power', `${m.totals.watts.toFixed(0)}<em>W</em>`, '', 'power', 'Color the machines by power']
        : (() => {
            const gpus = A.nodes.flatMap((n) => n.gpus || []);
            if (gpus.length) {
              const used = gpus.filter((g) => g.claimedBy).length;
              return ['GPUs', `${used}<em>/${gpus.length} used</em>`, '', 'floor', 'GPU nodes on the Floor'];
            }
            const ew = m.totals.ew || 0;
            return ['E-W', ew >= 1 ? `${ew.toFixed(2)}<em>Gb/s</em>` : `${Math.round(ew * 1000)}<em>Mb/s</em>`, '', 'net', 'East-west cluster traffic'];
          })(),
      ['Alerts', `${alerts.length}`, alerts.some((a) => a.sev === 'bad') ? 'bad' : alerts.length ? 'warn' : '', 'alerts', 'What is worth a look'],
    ] : []),
  ];
  // built once, then updated in place, so a click is never lost to a rebuild under the pointer
  const box = $('#kpis'), sig = k.map((x) => x[0]).join();
  if (box.dataset.sig !== sig) { box.dataset.sig = sig; box.innerHTML = k.map(([t, , , go, tt]) => `<button type="button" class="kpi" data-kpi="${go}" title="${tt}"><small>${t}</small><b class="num"></b></button>`).join(''); }
  [...box.children].forEach((b, i) => { b.className = 'kpi ' + k[i][2]; const v = b.querySelector('b'); if (v.innerHTML !== k[i][1]) v.innerHTML = k[i][1]; });
}
function ring(score) {
  const g = $('#hRing').getContext('2d'), x = 1 - score / 100;
  g.clearRect(0, 0, 60, 60); g.lineWidth = 6; g.lineCap = 'round';
  g.strokeStyle = '#192231'; g.beginPath(); g.arc(30, 30, 24, 0, Math.PI * 2); g.stroke();
  g.strokeStyle = rampCSS(x); g.beginPath(); g.arc(30, 30, 24, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * score / 100); g.stroke();
}
$('#live').addEventListener('click', () => (store.playT != null ? store.setPlay(null) : togglePause()));
$('#kpis').addEventListener('click', (e) => {
  const b = e.target.closest('[data-kpi]'); if (!b || !W.built) return;
  const g = b.dataset.kpi;
  if (g === 'floor') W.setAlt(1);
  else if (g === 'health') { W.setLens('health'); pinned = true; renderRight(); syncRight(); commit(); }
  else if (g === 'alerts') { pinned = true; renderRight(); syncRight(); commit(); }
  else { W.setMode(g); if (W.st.alt === 2) W.setAlt(1); renderLeft(); tl.draw(); setHash(); commit(); }
});
$('.health').addEventListener('click', () => { if (W.built) { W.setLens('health'); pinned = true; renderRight(); syncRight(); commit(); } });
function togglePause() { store.paused = !store.paused; $('#live').setAttribute('aria-pressed', String(!store.paused)); updateTop(); }

/* ---------------- store and world events ---------------- */
$('#refreshBtn')?.addEventListener('click', async () => {
  const b = $('#refreshBtn');
  if (!b || b.disabled || typeof source.refresh !== 'function') return;
  b.disabled = true; b.classList.add('busy');
  try { await source.refresh(store); updateTop(); } catch (e) { opts.onError?.(e); }
  finally { b.disabled = false; b.classList.remove('busy'); }
});
const ageTimer = window.setInterval(() => { if (!dead && store.source.kind === 'live') updateTop(); }, 15000);
timers.add(ageTimer);
store.on('data', async (d = {}) => {
  if (!store.cluster) return;
  if (!d.preserve) stageEl.dataset.loading = 'loading';
  try { await W.build({ preserve: !!d.preserve }); } finally { stageEl.dataset.loading = ''; }
});
store.on('world', ({ what, preserve }) => {
  if (what === 'built') { renderAlti(); renderLeft(); renderRight(); tl.draw(); updateTop(); layoutInsets(); setHash(); if (!preserve) resetHistory(); }
  if (what === 'alt') { renderAlti(); renderLeft(); renderRight(); setHash(); navUI(); commit(); }
  if (what === 'lens') { if (W.st.alt === 2) renderLeft(); renderRight(); setHash(); navUI(); commit(); }
});
store.on('select', ({ id, from }) => {
  W.select(id);
  navUI(); commit();
  renderRight();
  leftBody.querySelectorAll('[data-go]').forEach((b) => b.hasAttribute('aria-current') && b.setAttribute('aria-current', String(b.dataset.go === id)));
  syncRight();
});
store.on('metrics', () => { W.tick(); refreshLeft(); renderRight(true); updateTop(); });
store.on('playhead', () => { W.tick(); refreshLeft(); renderRight(true); updateTop(); });
store.on('locate', () => { W.tick(); refreshLeft(); renderRight(); });

/* ---------------- the URL hash: #hardware-temp, #floor-cpu, #network-exposure ---------------- */
function setHash() {
  if (!opts.hash || !W.built) return;
  const a = ALT_IDS[W.st.alt], h = '#' + a + '-' + (W.st.alt === 2 ? W.st.lens : W.st.mode);
  if (location.hash !== h) try { history.replaceState(null, '', h); } catch { /* sandboxed */ }
}
function readHash() {
  if (!opts.hash) return null;
  const [a, r] = location.hash.slice(1).split('-'), i = ALT_IDS.indexOf(a);
  if (i < 0) return null;
  return { alt: i, lens: i === 2 && r ? r : null, mode: i < 2 && METRICS.some((m) => m.id === r) ? r : null };
}
function applyHash(h, initial) {
  if (!h) return;
  if (h.mode) W.st.mode = h.mode;
  if (h.lens && NET_LENSES.some((l) => l.id === h.lens)) W.st.lens = h.lens;
  if (initial) { W.st.want = W.st.alt = h.alt; return; }
  if (h.alt === 2 && h.lens) W.setLens(h.lens); else W.setAlt(h.alt);
  renderLeft();
}
if (opts.hash) on(window, 'hashchange', () => applyHash(readHash()));

/* ---------------- search and commands ---------------- */
const palM = $('#palM'), palIn = $('#palIn'), palList = $('#palList');
let palItems = [], palIdx = 0, index = null;
store.on('data', () => (index = null));
function buildIndex() {
  const A = W.A, out = [];
  A.nodes.forEach((n) => out.push({ id: n.id, t: n.name, k: 'node', al: [n.ip, n.short] }));
  W.hw.devices.filter((d) => !d.nodeRec).forEach((d) => out.push({ id: d.id, t: d.name, k: 'switch', al: [d.key] }));
  A.nsList.filter((n) => !n.empty).forEach((n) => out.push({ id: n.id, t: n.name, k: 'namespace', al: [] }));
  A.pods.filter((p) => !p.svclb).forEach((p) => out.push({ id: p.id, t: p.name, k: 'pod · ' + p.ns, al: [p.ip] }));
  A.svcs.forEach((s) => out.push({ id: s.id, t: s.name, k: 'Service · ' + s.ns, al: [s.cip, ...(s.lb || [])] }));
  A.gws.forEach((g) => out.push({ id: g.id, t: g.name, k: 'Gateway · ' + g.ns, al: g.listeners.map((l) => l.host).filter(Boolean) }));
  [...A.routes, ...A.ings].forEach((r) => out.push({ id: r.id, t: r.name, k: (r.kind || 'Ingress') + ' · ' + r.ns, al: r.hosts || [] }));
  A.japps.forEach((x) => out.push({ id: x.id, t: x.name, k: 'Jarvis app', al: [] }));
  A.certs.forEach((c) => out.push({ id: c.id, t: c.name, k: 'Certificate · ' + c.ns, al: c.dns || [] }));
  return out.filter((x) => W.has(x.id) || /^(node|dev|ns):/.test(x.id));
}
function entityHits(q) {
  index ??= buildIndex();
  const hs = [];
  for (const x of index) {
    const nl = x.t.toLowerCase();
    if (nl.includes(q)) hs.push({ ...x, sc: nl === q ? 0 : nl.startsWith(q) ? 1 : 2 });
    else { const a = x.al.find((v) => v && String(v).toLowerCase().includes(q)); if (a) hs.push({ ...x, k: x.k + ' · ' + a, sc: 3 }); }
  }
  return hs.sort((a, b) => a.sc - b.sc).slice(0, 12);
}
function commands() {
  const a = W.st.alt, out = [];
  ALTS.forEach((x, i) => { if (i !== a && (i || W.hasLab)) out.push({ t: `Go to ${x.t}`, k: i > a ? '↑' : '↓', run: () => W.setAlt(i) }); });
  W.net?.lensesNow().forEach((l, i) => out.push({ t: `Lens: ${l.t}`, k: a === 2 ? String(i + 1) : 'Network', run: () => W.setLens(l.id) }));
  METRICS.forEach((m, i) => out.push({ t: `Color machines by ${m.t.toLowerCase()}`, k: a < 2 ? String(i + 1) : 'Floor', run: () => { W.setMode(m.id); if (a === 2) W.setAlt(1); renderLeft(); tl.draw(); setHash(); } }));
  if (store.sel) out.push({ t: 'Fly to the selection', k: 'F', run: () => W.flyTo(store.sel) }, { t: W.st.xray ? 'Turn X-ray off' : 'Turn X-ray on', k: 'X', run: toggleXray });
  if (store.sel && W.hw.byId(selNode())) out.push({ t: store.located.has(selNode()) ? 'Stop locating' : 'Locate the selection', k: 'I', run: () => store.toggleLocate(selNode()) });
  if (store.metrics) out.push({ t: store.paused ? 'Resume live data' : 'Pause live data', k: 'Space', run: togglePause });
  if (store.playT != null) out.push({ t: 'Back to live', k: 'End', run: () => store.setPlay(null) });
  if (H.i > 0) out.unshift({ t: 'Back', k: 'Alt+←', run: back });
  if (H.i < H.list.length - 1) out.unshift({ t: 'Forward', k: 'Alt+→', run: forward });
  out.push({ t: 'Reset the camera', k: 'R', run: () => { W.reset(); commit(true); } },
    { t: stage.Q.fx ? 'Effects off (glow, shadows)' : 'Effects on', k: 'E', run: () => stage.setFx(!stage.Q.fx) },
    { t: 'Hide or show the panels', k: '\\', run: togglePanels },
    { t: 'Load a cluster dump…', k: 'data', run: openSrc });
  if (store.source.kind !== 'sample') out.push({ t: 'Back to the sample', k: 'data', run: backToSample });
  out.push({ t: 'How Atlas works, and shortcuts', k: '?', run: openHelp });
  return out;
}
function filterPal() {
  const q = palIn.value.toLowerCase().trim(), words = q.split(/\s+/).filter(Boolean);
  const ents = q && W.built ? entityHits(q) : [];
  const cmds = commands().filter((c) => words.every((w) => (c.t + ' ' + c.k).toLowerCase().includes(w))).slice(0, q ? 8 : 16);
  palItems = [...ents.map((e) => ({ t: e.t, k: e.k, run: () => go(e.id), ent: 1 })), ...cmds];
  palIdx = Math.min(palIdx, Math.max(0, palItems.length - 1));
  palList.innerHTML = palItems.map((c, i) => `<li role="option" data-i="${i}" aria-selected="${i === palIdx}">${c.ent ? `<b class="g">${esc(c.t)}</b>` : esc(c.t)}<span>${esc(c.k)}</span></li>`).join('') || '<li>No matches</li>';
  palList.querySelector('[aria-selected=true]')?.scrollIntoView({ block: 'nearest' });
}
function openPal() { palM.hidden = false; palIn.value = ''; palIdx = 0; filterPal(); palIn.focus(); }
function closePal() { palM.hidden = true; }
palIn.addEventListener('input', () => { palIdx = 0; filterPal(); });
palIn.addEventListener('keydown', (e) => {
  if (e.key === 'ArrowDown') { palIdx = Math.min(palIdx + 1, palItems.length - 1); filterPal(); e.preventDefault(); }
  if (e.key === 'ArrowUp') { palIdx = Math.max(palIdx - 1, 0); filterPal(); e.preventDefault(); }
  if (e.key === 'Enter' && palItems[palIdx]) { const c = palItems[palIdx]; closePal(); c.run(); }
  if (e.key === 'Escape') closePal();
});
palList.addEventListener('click', (e) => { const li = e.target.closest('[data-i]'); if (li) { const c = palItems[+li.dataset.i]; closePal(); c.run(); } });
palM.addEventListener('click', (e) => { if (e.target === palM) closePal(); });
$('#cmdOpen').addEventListener('click', openPal);
const selNode = () => { const id = store.sel, r = W.A?.R[id]; return r?.kind === 'Pod' && r.node ? r.node.id : id; };
let focusMode = false;
/** Hide every panel but the timeline, for a clear view of the world. */
function togglePanels() { focusMode = !focusMode; fold('left', focusMode); syncRight(); }

/* ---------------- help and data ---------------- */
root.querySelectorAll('dialog').forEach((d) => d.addEventListener('click', (e) => {
  if (e.target === d || e.target.closest('[data-close]')) d.close();
  const c = e.target.closest('[data-copy]'); if (c) copyText(c, $('#' + c.dataset.copy).textContent);
  const g = e.target.closest('[data-go]'); if (g) { d.close(); go(g.dataset.go); }
}));
function openHelp() {
  const ls = W.net ? W.net.lensesNow() : NET_LENSES;
  $('#helpBody').innerHTML = `<p class="made">One world, three altitudes. Nothing is swapped when you move between them: the same machines lie down and stand up, the same pods fly from their node to their namespace and back, and whatever you selected stays selected.</p>
  <div class="alts3">${[0, 1, 2].map((i) => `<div><b>${esc(ALTS[i].t)}</b><p>${esc(ALTS[i].d)}</p></div>`).join('')}</div>
  <h3>Keys</h3><dl class="keys">
    <dt>Mouse</dt><dd>drag to turn · right or middle drag (or Shift + drag) to pan · wheel to zoom toward the pointer · double-click to fly to something</dd>
    <dt><span class="kbd">Alt</span> <span class="kbd">←</span> <span class="kbd">→</span></dt><dd>back and forward through what you looked at: altitude, lens, selection and camera (Backspace and the mouse's back button go back too)</dd>
    <dt><span class="kbd">↑</span> <span class="kbd">↓</span></dt><dd>rise or descend an altitude (PageUp, PageDown too)</dd>
    <dt><span class="kbd">1</span>–<span class="kbd">9</span></dt><dd>Network: lenses · Hardware and Floor: CPU, temperature, network, power</dd>
    <dt><span class="kbd">⌘K</span> <span class="kbd">/</span></dt><dd>search everything and run commands</dd>
    <dt><span class="kbd">F</span></dt><dd>fly to the selection</dd>
    <dt><span class="kbd">X</span></dt><dd>X-ray on or off: while something is selected, what it does not touch turns see-through</dd>
    <dt><span class="kbd">I</span></dt><dd>locate: blink the selected machine blue, at every altitude</dd>
    <dt><span class="kbd">J</span> <span class="kbd">K</span></dt><dd>next or previous machine</dd>
    <dt><span class="kbd">,</span> <span class="kbd">.</span> <span class="kbd">End</span></dt><dd>replay: step back or forward 5 seconds, back to live</dd>
    <dt><span class="kbd">R</span></dt><dd>reset the camera</dd>
    <dt><span class="kbd">Esc</span></dt><dd>clear the selection, close dialogs</dd>
    <dt><span class="kbd">Space</span></dt><dd>pause or resume live data</dd>
    <dt><span class="kbd">L</span> <span class="kbd">E</span> <span class="kbd">\\</span></dt><dd>labels, effects (glow and shadows), hide the panels</dd>
  </dl>
  <h3>Network lenses</h3><dl class="keys">${ls.map((l, i) => `<dt><span class="kbd">${i + 1}</span></dt><dd><b style="color:var(--text)">${esc(l.t)}</b>: ${esc(l.d)}</dd>`).join('')}</dl>
  <h3>Paths</h3><div class="legend">${Object.entries(EK).map(([, v]) => `<span><i style="background:${v.c}"></i>${esc(v.t)}</span>`).join('')}</div>
  <h3>What the shapes mean</h3><div class="key">${KEY_HTML}</div>`;
  $('#helpDlg').showModal();
}
$('#helpOpen').addEventListener('click', openHelp);
function openSrc() {
  const A = store.cluster, own = store.source.kind !== 'sample';
  $('#srcSub').textContent = own ? `Showing ${store.source.name}. Nothing here left this tab.` : 'Showing the sample: a seven-node home lab running Jarvis, read the way discovery would read it. Telemetry is simulated.';
  $('#srcDet').innerHTML = A?.det.map((d) => `<button type="button" data-go="det:${esc(d.id)}"${d.id === 'jarvis' ? ' class="j"' : ''}><i></i>${esc(d.t)}</button>`).join('') || '';
  $('#dumpCmd').textContent = DUMP_COMMAND; $('#loadMsg').textContent = '';
  $('#srcDlg').showModal();
}
if (opts.dataDialog !== false) $('#srcBtn').addEventListener('click', openSrc);
else { $('#srcBtn').removeAttribute('aria-haspopup'); $('#srcBtn').disabled = true; }
let source = opts.source || NO_SOURCE;
async function loadOwn(items, name) {
  try {
    source.stop(); source = { kind: 'own', start: async () => {}, stop() {} };
    store.setMetrics(null); store.setPlay(null);
    store.lab = null;
    store.setCluster(items, { kind: 'own', name });
    $('#loadMsg').textContent = `Read ${items.length} objects from ${name}.`;
    setTimeout(() => $('#srcDlg').close(), 700);
  } catch (e) { $('#loadMsg').textContent = "Couldn't read that: " + e.message; }
}
async function backToSample() {
  source.stop(); source = sampleSource();
  store.lab = null;
  await source.start(store);
  $('#loadMsg').textContent = 'Back on the sample.';
}
async function readFiles(list) { let items = []; const names = []; for (const f of list) { items = items.concat(itemsOf(await f.text())); names.push(f.name); } return { items, name: names.join(', ') }; }
$('#files').addEventListener('change', async (e) => { try { const r = await readFiles(e.target.files); loadOwn(r.items, r.name); } catch (x) { $('#loadMsg').textContent = "Couldn't read that: " + x.message; } });
const drop = $('#drop');
['dragover', 'dragenter'].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add('on'); }));
['dragleave', 'drop'].forEach((t) => drop.addEventListener(t, () => drop.classList.remove('on')));
drop.addEventListener('drop', async (e) => { e.preventDefault(); try { const r = await readFiles(e.dataTransfer.files); loadOwn(r.items, r.name); } catch (x) { $('#loadMsg').textContent = "Couldn't read that: " + x.message; } });
$('#loadBtn').addEventListener('click', () => { try { loadOwn(itemsOf($('#paste').value), 'pasted JSON'); } catch (x) { $('#loadMsg').textContent = "Couldn't read that: " + x.message; } });
$('#backBtn').addEventListener('click', backToSample);

/* ---------------- keys ---------------- */
on(window, 'keydown', (e) => {
  if (!keysOn()) return;
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); palM.hidden ? openPal() : closePal(); return; }
  if (!palM.hidden || root.querySelector('dialog[open]') || e.target.closest('input,textarea,select')) return;
  if (e.altKey && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) { e.preventDefault(); e.key === 'ArrowLeft' ? back() : forward(); return; }
  if (e.metaKey || e.ctrlKey || e.altKey || !W.built) return;
  const k = e.key;
  if (k === 'Backspace') { e.preventDefault(); back(); return; }
  if (k === 'ArrowUp' || k === 'PageUp') { e.preventDefault(); W.setAlt(W.st.alt + 1); }
  else if (k === 'ArrowDown' || k === 'PageDown') { e.preventDefault(); W.setAlt(W.st.alt - 1); }
  else if (/^[1-9]$/.test(k)) {
    const i = +k - 1;
    if (W.st.alt === 2) { const l = W.net.lensesNow()[i]; if (l) W.setLens(l.id); }
    else if (METRICS[i]) { W.setMode(METRICS[i].id); renderLeft(); tl.draw(); setHash(); commit(); }
  }
  else if (k === '/') { e.preventDefault(); openPal(); }
  else if (k === '?') openHelp();
  else if (k === 'Escape') { if (!store.sel && pinned) { pinned = false; syncRight(); } store.select(null); }
  else if (k === ' ' && store.metrics) { e.preventDefault(); togglePause(); }
  else if (k === 'f') { W.flyTo(store.sel); commit(true); }
  else if (k === 'r') { W.reset(); commit(true); }
  else if (k === 'x') toggleXray();
  else if (k === 'i' && store.sel) store.toggleLocate(selNode());
  else if (k === 'e') { stage.setFx(!stage.Q.fx); navUI(); }
  else if (k === 'l') { W.st.labels = !W.st.labels; renderLeft(); navUI(); }
  else if (k === '\\') togglePanels();
  else if (k === 'w') { pinned = !pinned; renderRight(); syncRight(); commit(); }
  else if (k === ',') tl.step(-5);
  else if (k === '.') tl.step(5);
  else if (k === 'End') store.setPlay(null);
  else if (k === 'j' || k === 'k') {
    const ds = W.hw.devices.filter((d) => W.st.alt < 2 || d.kind === 'node'), i = ds.findIndex((d) => d.id === store.sel);
    const n = ds[(i + (k === 'j' ? 1 : -1) + ds.length) % ds.length] ?? ds[0];
    if (n) { store.select(n.id, { from: 'key' }); W.flyTo(n.id); }
  }
});

/* ---------------- boot, and the pieces the API is made of ---------------- */
// Start fetching and decoding the models now, in parallel with the data.
import('../core/assets.js').then((a) => a.loadCatalog().finally(() => Object.keys(LAB_MODELS).forEach((m) => a.dropIn(m).catch(() => {}))));
if (opts.hash && readHash()) applyHash(readHash(), true);
else if (opts.view) applyHash(viewOf(opts.view), true);
/** { altitude: 'hardware'|'floor'|'network'|0|1|2, lens, mode } → the hash's shape. */
function viewOf(v) {
  const i = typeof v.altitude === 'number' ? v.altitude : ALT_IDS.indexOf(v.altitude ?? '');
  return i < 0 && !v.lens && !v.mode ? null : { alt: i < 0 ? (v.lens ? 2 : W.st.alt) : i, lens: v.lens ?? null, mode: METRICS.some((m) => m.id === v.mode) ? v.mode : null };
}
const built = new Promise((res) => store.on('world', ({ what }) => what === 'built' && res()));
const started = (async () => {
  try { await source.start(store); }
  catch (e) {
    stageEl.dataset.loading = 'loading';
    $('#load span').textContent = "Couldn't start: " + e.message;
    opts.onError?.(e);
    throw e;
  }
})();

/** What the API can do: the same steps the interface takes, so panels, history and hash stay in step. */
const actions = {
  setAltitude(a) { W.setAlt(typeof a === 'number' ? a : ALT_IDS.indexOf(a)); },
  setLens(id) { W.setLens(id); },
  setMode(m) { if (!METRICS.some((x) => x.id === m)) return; W.setMode(m); renderLeft(); tl.draw(); setHash(); commit(); },
  setLayers(layers) { for (const [k, v] of Object.entries(layers)) if (k in W.st.layers) W.st.layers[k] = v ? 1 : 0; W.applyLens(); },
  setPreset(name) { const P = W.net?.PRESET[name]; if (!P) return; Object.keys(W.st.layers).forEach((k) => (W.st.layers[k] = P.ks.includes(k) ? 1 : 0)); W.applyLens(); },
  setColorBy(c) { W.st.colorBy = c; W.applyLens(); },
  setXray(v) { if (W.st.xray !== !!v) toggleXray(); },
  setLabels(v) { W.st.labels = !!v; renderLeft(); navUI(); },
  setEffects(v) { stage.setFx(!!v); navUI(); },
  select(id, { fly = false } = {}) { store.select(id ?? null, { from: 'api' }); if (fly && id) { W.flyTo(id); commit(true); } },
  flyTo(id) { W.flyTo(id); commit(true); },
  reset() { W.reset(); commit(true); },
  locate(id) { store.toggleLocate(id); },
  setPaused(p) { if (store.paused !== !!p) togglePause(); },
  setPanels(show) { if (focusMode === !!show) togglePanels(); },
  back, forward, openSearch: openPal, openHelp, openData: openSrc, layout: layoutInsets,
  /** Swap the data source: the old one stops, the new one starts. */
  async setSource(s) { source.stop(); source = s || NO_SOURCE; store.lab = null; await source.start(store); },
};

function destroy() {
  if (dead) return;
  dead = true;
  ac.abort(); ro.disconnect();
  timers.forEach((id) => { window.clearTimeout(id); window.clearInterval(id); }); timers.clear();
  try { source.stop(); } catch { /* already stopped */ }
  stage.dispose();
  if (opts.debug && window.__atlas?.store === store) delete window.__atlas;
  root.innerHTML = '';
  root.classList.remove('atlas', 'bare', 'noleft', 'noright', 'w-lg', 'w-md', 'w-sm');
}

return { store, stage, world: W, built, started, actions, destroy };
}
