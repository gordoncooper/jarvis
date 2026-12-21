// world/atlas.js: the one world, at three altitudes.
//
//   Hardware  the boxes on the shelf, cabled as they are, with LEDs, loads and status frames (the lab console)
//   Floor     the same boxes laid out in a row; the pods each node runs stand on it; its load glows underneath
//   Network   the pods rise to their namespaces; Services, routes, policies; the paths in and out, by lens
//
// Nothing is swapped between altitudes: the same machines lie down and stand up, the same pods fly from
// their node to their namespace and back. So whatever is selected stays selected and in view, and where
// a thing runs and what it talks to are never two separate pictures.
//
//   const W = createAtlas({ stage, store, labelsEl, blockers, prefs })   prefs: { get(k), set(k, v) } or null
//   await W.build()          from the store's snapshot (again on every 'data')
//   W.setAlt(0|1|2), W.setLens(id), W.setMode('cpu'|'temp'|'net'|'power')
//   W.pick(e) → id, W.tip(id), W.flyTo(id), W.reset(), W.tick() on telemetry, W.update(dt, T) every frame
// Emits store 'world' events: { what: 'alt' | 'lens' | 'built' }.
import * as THREE from 'three';
import { layout as lay, NZ, S as SCALE, NODE_TOP } from './layout.js';
import { createNet, LENS, EK, MAKER, BAD, START_LAYERS } from './net.js';
import { createThings } from '../gfx/things.js';
import { createArcs } from '../gfx/arcs.js';
import { DEFAULT_NODE_MODEL, isNodeModel } from '../data/lab.js';
import { createHardware } from '../gfx/hardware.js';
import { createScenery, createBeacon } from '../gfx/scenery.js';
import { createLabels } from '../gfx/labels.js';
import { esc } from '../core/util.js';

const V = (x = 0, y = 0, z = 0) => new THREE.Vector3(x, y, z);
const RM = matchMedia('(prefers-reduced-motion: reduce)').matches;
const COL = { teal: 0x4fd8ff, mint: 0x3fe0b0, yel: 0xffc233, org: 0xff8a1f, red: 0xff4d5e, blue: 0x8f9bff, deep: 0x5c8dff, light: 0xdde5f0, mute: 0x7d8aa0, plumb: 0xaeb8c7, rose: 0xff6fb5, salmon: 0xff8a5c, ok: 0x3ddc84, violet: 0xc98bff };
const SC = { ok: COL.ok, warn: COL.yel, bad: COL.red };
export const ALTS = [
  { id: 'hardware', t: 'Hardware', d: 'The boxes on the shelf, cabled as they are, with their lights and loads.' },
  { id: 'floor', t: 'Floor', d: 'The machines in a row, each with the pods it runs standing on it and its load glowing underneath.' },
  { id: 'network', t: 'Network', d: 'The pods rise to their namespaces: Services, routes, policies, and the paths in and out.' },
];
export const METRICS = [
  { id: 'cpu', t: 'CPU', axis: ['0%', '100%'] },
  { id: 'temp', t: 'Temperature', b: 'Temp', axis: ['30 °C', '90 °C'] },
  { id: 'net', t: 'Network', b: 'Net', axis: ['0', '5 Gb/s'] },
  { id: 'power', t: 'Power', axis: ['0', '60 W'] },
];
/** Placement is what the Floor shows, so it is not a Network lens here. */
export const NET_LENSES = LENS;
const WIDTH = { in: 0.075, lb: 0.06, back: 0.035, mesh: 0.03, dnsq: 0.035, pull: 0.035, phys: 0.06 };
const svcColor = (s) => (s.type === 'LoadBalancer' ? COL.yel : s.type === 'NodePort' ? COL.org : s.headless ? COL.mute : COL.deep);
const TOP = { pod: 0.35, svch: 0.1, gw: 0.62, rt: 0.12, svclb: 0.1, app: 0.45, cert: 0.32, flux: 0.3, pin: 0.28, token: 0.06 };

/** A layout for a cluster that has none: every node a generic machine, nothing cabled. */
const synthLab = (A) => ({ schema: 'jarvis.lab/1', name: 'cluster', synthetic: true, links: [],
  devices: A.nodes.map((n) => ({ key: n.name, model: DEFAULT_NODE_MODEL, name: n.name, node: { name: n.name, ip: n.ip } })) });

export function createAtlas({ stage, store, labelsEl, blockers = () => [], prefs = null }) {
  const { scene, camera, orbit } = stage;
  const root = new THREE.Group(); scene.add(root);
  const things = createThings(root), arcs = createArcs(root), scenery = createScenery(root), beacon = createBeacon(root);
  const labels = createLabels(labelsEl, camera, stage.canvas);
  const st = { alt: 0, want: 0, lens: 'combined', mode: 'cpu', colorBy: 'kind', layers: { ...START_LAYERS }, dnsEdges: false, xray: XRAY0(), flows: true, labels: true };
  let A = null, L = null, lab = null, hw = null, net = null, hasLab = false, built = false, buildN = 0;
  let FL = [], HI = new Set(), arcsAt = 0, endsUntil = 0, sel = null, hov = null, selLabel = null;
  const arcFade = { k: 1, out: false, alt: 1 };   // paths leaving an altitude fade out before they are cleared
  /* X-ray: while something is selected, everything it does not touch turns see-through, so the selection and
     its cables stand out and stay visible behind the rest. On by default; X turns it off and on, remembered in
     this browser. */
  function XRAY0() { return prefs?.get('xray') !== '0'; }
  const HOME = new Map(), FLOOR = new Map(), pinMap = new Map(), padX = {}, fade = { ground: 0, floor: 0, net: 0, gy: 0, shown: [-1, -1, -1, 0] };
  let pending = [], keyToId = {}, nodeOrder = {};
  const emit = (what) => store.emit('world', { what });

  /* ---------------- building ---------------- */
  async function build({ preserve = false } = {}) {
    const my = ++buildN;
    const prevCam = preserve && built ? { p: orbit.pos.clone(), t: orbit.tgt.clone() } : null;
    const prevSel = preserve && built ? sel : null;
    built = false;
    A = store.cluster; hasLab = !!store.lab; lab = store.lab || synthLab(A);
    st.physCount = hasLab ? lab.links.filter((l) => l.b).length : 0;
    L = lay(A, { hardware: hasLab });
    const nextHw = await createHardware(root, store, { layout: lab, scale: SCALE, at: V(0, 0, NZ) });
    if (my !== buildN) { root.remove(nextHw.group); return; }      // a newer snapshot arrived while loading
    if (hw) root.remove(hw.group);
    hw = nextHw; hw.setRow(L.nodes, L.switchZ);
    keyToId = Object.fromEntries(hw.devices.map((d) => [d.key, d.id]));
    nodeOrder = Object.fromEntries(A.nodes.map((n, i) => [n.id, i]));
    things.set(makeItems());
    scenery.build(L, A, { hardware: hasLab });
    scenery.shelf(hasLab ? hw.devices.reduce((b, dv) => b.union(hw.worldBox(dv)), new THREE.Box3()) : null);
    fade.shown = [-1, -1, -1, 0];
    net = createNet(A, { state: st, has, edges: () => FL, pinInfo: (id) => pinMap.get(id) ?? null });
    if (!NET_LENSES.some((l) => l.id === st.lens) || !net.lensesNow().some((l) => l.id === st.lens)) st.lens = 'combined';
    makeLabels();
    st.alt = hasLab ? st.want : Math.max(1, st.want);
    sel = (prevSel && (A.R[prevSel] || hw.byId(prevSel))) ? prevSel : null;
    arcs.set([]);
    built = true;
    pose(st.alt, st.alt, true);
    hw.setAlt(st.alt === 0 ? 0 : 1, { instant: true });
    if (prevCam) orbit.set(prevCam.p, prevCam.t);
    else camTo(st.alt, true);
    applyLens();
    if (sel) { selLabelFor(sel); isolate(); }
    tick();
    store.emit('world', { what: 'built', preserve });
  }

  function makeItems() {
    const out = [];
    HOME.clear(); FLOOR.clear(); pinMap.clear();
    for (const d of L.decks) { HOME.set(d.id, { x: d.x, y: d.y, z: d.z }); out.push({ id: d.id, t: 'deck', x: d.x, y: d.y - 3, z: d.z, w: d.w, d: d.d }); }
    for (const it of L.items) {
      let t = it.t;
      if (t === 'svc') { const s = A.R[it.id]; t = s.headless ? 'svch' : s.type === 'LoadBalancer' ? 'lbsvc' : 'svc'; }
      HOME.set(it.id, { x: it.x, y: it.y, z: it.z });
      out.push({ id: it.id, t, x: it.x, y: it.y - 3, z: it.z, h: it.h });
    }
    /* where pods stand on the Floor: on their node, or, if no node took them, in a queue left of the row */
    const xs = A.nodes.map((n) => L.nodes[n.id].x), left = (xs.length ? Math.min(...xs) : 0) - 7;
    pending = A.pods.filter((p) => !p.svclb && !p.node);
    pending.forEach((p, k) => FLOOR.set(p.id, { x: left - (k % 3) * 0.7, y: 0.36 + Math.floor(k / 9) * 0.62, z: NZ - 0.7 + (Math.floor(k / 3) % 3) * 0.7 }));
    for (const [id, p] of Object.entries(L.podFloor)) FLOOR.set(id, p);
    FLOOR.pendingAt = V(left - 0.7, 0, NZ + 1.8);
    /* ports published on each node (pins), every kind; the lens decides which stand up */
    for (const n of A.nodes) {
      const p0 = L.nodes[n.id];
      [...n.pins, ...(n.sys || []).map((s) => ({ node: n, port: s.port, proto: s.proto, what: s.what, sys: 1 }))].forEach((p) => {
        const id = 'pin:' + n.name + '/' + p.port + '/' + p.proto;
        if (pinMap.has(id)) return;
        pinMap.set(id, p); out.push({ id, t: 'pin', x: p0.x, y: NODE_TOP - 0.3, z: p0.z });
      });
    }
    /* NetworkPolicies as tokens along each namespace's front edge (shown when coloring by policy) */
    for (const n of A.nsList) {
      if (!HOME.has(n.id)) continue;
      n.pols.forEach((p, k) => {
        const h = { x: n.x - n.w / 2 + 0.45 + (k % 13) * 0.62, y: n.y + 0.19, z: n.z + n.d / 2 - 0.45 + Math.floor(k / 13) * 0.5 };
        HOME.set(p.id, h); out.push({ id: p.id, t: 'token', ...h, y: h.y - 3 });
      });
    }
    return out;
  }

  /** Is the object part of the world (whether or not it shows at this altitude)? */
  function has(id) {
    if (!id) return false;
    if (id.startsWith('out:')) return !!A.R[id.slice(4)];
    if (/^(ext|addr|lab):/.test(id)) return !!scenery.reg(id);
    if (id.startsWith('node:')) return !!A.R[id];
    if (id.startsWith('dev:')) return !!hw?.byId(id);
    return things.has(id);
  }

  /* ---------------- where things are ---------------- */
  function posOf(id, out = V()) {
    if (id.startsWith('node:') || id.startsWith('dev:')) {
      const dv = hw.byId(id);
      if (dv) { hw.top(dv, out); out.y += 0.04; return out; }
      const p = L.nodes[id]; return p ? out.set(p.x, NODE_TOP, p.z) : out.set(0, 0, 0);
    }
    if (id.startsWith('out:')) { const p = L.nodes[id.slice(4)]; return out.set(p?.x ?? 0, 2.5, L.ext.curtZ); }
    if (/^(ext|addr|lab):/.test(id)) { const g = scenery.reg(id); return g ? out.copy(g.position) : out.set(0, 5, L.ext.curtZ); }
    const r = things.item(id);
    if (!r) return out.set(0, 0, 0);
    out.copy(r.p);
    if (r.t === 'deck') out.y += 0.3; else out.y += (r.t === 'svc' || r.t === 'lbsvc' ? r.h / 2 + 0.06 : TOP[r.t] ?? 0.3) * Math.max(r.s, 0.3);
    return out;
  }
  /** Which altitude shows an object: 0 any, 1 Floor or Network, 2 Network only. */
  function needs(id) {
    if (!id) return 0;
    if (/^(node|dev):/.test(id) || !placed(id)) return 0;
    if (id.startsWith('phys|')) return 1;
    if (id.startsWith('seg:')) return 2;
    const r = A?.R[id];
    if (r?.kind === 'Pod') return 1;
    return 2;
  }

  /* ---------------- altitude ---------------- */
  function pose(a, from, instant) {
    const go = (id, to, o) => things.go(id, to, instant ? { dur: 0 } : o);
    const up = a === 2, rising = from < a;
    const decks = L.decks.slice().sort((p, q) => q.z - p.z);
    decks.forEach((d, i) => go(d.id, up ? { y: d.y, s: 1 } : { y: d.y - 3, s: 0 },
      up ? { delay: (from === 0 ? 1.3 : 0) + i * 0.035, dur: 0.85, bounce: true } : { delay: 0.45 + i * 0.015, dur: 0.55 }));
    let k = 0;
    for (const it of L.items) {
      if (it.t === 'pod') continue;
      const h = HOME.get(it.id);
      go(it.id, up ? { y: h.y, s: 1 } : { y: h.y - 3, s: 0 }, up ? { delay: (from === 0 ? 1.6 : 0.3) + (k++) * 0.004, dur: 0.55 } : { delay: k++ * 0.002, dur: 0.35 });
    }
    // pods: on their node (Floor), on their namespace (Network), or tucked into the machine (Hardware)
    const perNode = {};
    for (const it of L.items) {
      if (it.t !== 'pod') continue;
      const id = it.id, h = HOME.get(id), f = FLOOR.get(id), p = A.R[id], ni = nodeOrder[p.node?.id] ?? 0, j = (perNode[ni] = (perNode[ni] ?? -1) + 1);
      if (a === 2) {
        if (from === 1 && f && !instant) go(id, { ...h, s: 1 }, { delay: 0.2 + ni * 0.07 + j * 0.012, dur: 1.15, arc: 2.2 + Math.random() * 1.6, bounce: true });
        else { go(id, { ...h, y: h.y - 0.4, s: 0 }, { dur: 0 }); go(id, { ...h, s: 1 }, { delay: (from === 0 ? 1.7 : 0.3) + j * 0.01, dur: 0.5 }); }
      } else if (a === 1) {
        if (!f) go(id, { s: 0 }, { dur: 0.4 });
        else if (from === 2 && !instant) go(id, { ...f, s: 0.95 }, { delay: 0.05 + ni * 0.05 + j * 0.01, dur: 1.05, arc: 2 + Math.random() * 1.2, bounce: true });
        else { go(id, { ...f, y: f.y - 0.5, s: 0 }, { dur: 0 }); go(id, { ...f, s: 0.95 }, { delay: (rising ? 1.15 : 0) + ni * 0.07 + j * 0.008, dur: 0.45 }); }
      } else go(id, { s: 0 }, { delay: j * 0.004, dur: 0.35 });
    }
  }

  /** Box corners for the camera to fit. */
  const corners = (x0, x1, y0, y1, z0, z1) => [V(x0, y0, z0), V(x1, y0, z0), V(x0, y1, z0), V(x1, y1, z0), V(x0, y0, z1), V(x1, y0, z1), V(x0, y1, z1), V(x1, y1, z1)];
  function camFor(a) {
    if (a === 0) {
      const b = hw.shelfBox.clone().applyMatrix4(hw.group.matrixWorld), c = b.getCenter(V());
      return { t: c.clone().add(V(0, 0.6, 0)), dir: V(0.2, 0.26, 1).normalize(), pts: corners(b.min.x - 0.6, b.max.x + 1.6, b.min.y - 0.3, b.max.y + 3.2, b.min.z, b.max.z + 1), min: 2.5, max: 60, polar: Math.PI };
    }
    // Floor and Network fit the things themselves (not their bounding box), so a 3/4 view stays tight
    const pts = [], rect = (x, z, hx, hz, y0, y1) => { for (const y of [y0, y1]) for (const [dx, dz] of [[-hx, -hz], [hx, -hz], [-hx, hz], [hx, hz]]) pts.push(V(x + dx, y, z + dz)); };
    for (const n of A.nodes) { const p = L.nodes[n.id]; rect(p.x, p.z + 0.4, 2.8, 3.2, 0, a === 1 ? 2.1 : 1.2); }
    if (hasLab) for (const dv of hw.devices) if (dv.kind !== 'node') { const q = V().copy(dv.row.p).add(dv.c0).multiplyScalar(SCALE).add(hw.group.position); rect(q.x, L.switchZ + 0.5, 2, 2.2, 0, 0.8); }
    if (a === 1) {
      if (pending.length) rect(FLOOR.pendingAt.x - 0.7, NZ, 1.6, 2.2, 0, 1.4);
      if (A.nodes.length < 3) rect(0, NZ, 10, 3, 0, 1);
      const c = pts.reduce((s, p) => s.add(p), V()).multiplyScalar(1 / pts.length); c.y = 0.4;
      return { t: c, dir: V(0.34, 0.56, 0.76).normalize(), pts, min: 4, max: 220, polar: 1.48 };
    }
    for (const d of L.decks) rect(d.x, d.z, d.w / 2, d.d / 2, d.y, d.y + 1.4);
    if (scenery.reg('lab:router')) pts.push(scenery.reg('lab:router').position.clone());
    const c = pts.reduce((s, p) => s.add(p), V()).multiplyScalar(1 / pts.length);
    // the outside destinations and their labels must fit too (they do not move the pivot): the planet, the ranges, DNS
    for (const id of ['ext:public', 'ext:resolver', ...L.ext.cidrs.map((x) => x.id)]) {
      const g = scenery.reg(id); if (!g) continue;
      const p = g.position, r = id === 'ext:public' ? 5.8 : id === 'ext:resolver' ? 1.2 : 1.8, up = id === 'ext:public' ? 8 : 3.4;
      pts.push(V(p.x - r, p.y - r, p.z - r), V(p.x + r, p.y + up, p.z + r));
    }
    return { t: c, dir: V(0.1, 0.56, 0.82).normalize(), pts, min: 4, max: 320, polar: 1.5 };
  }
  function camTo(a, instant, from = a, to = null) {
    const c = camFor(a), d = stage.fit(c.pts, c.t, c.dir), p = c.t.clone().addScaledVector(c.dir, d);
    orbit.limits({ min: c.min, max: Math.max(c.max, d * 1.6), polar: c.polar });     // take hold when the flight lands
    // Down to the shelf, land as the boxes finish standing up, not before: they would swing in at close range.
    // pan along the ground where there is one; keep the pivot inside what this altitude shows
    orbit.groundPan = a !== 0;
    const bb = new THREE.Box3().setFromPoints(c.pts);
    if (a === 2) for (const id of ['ext:public', 'ext:resolver', 'lab:router', ...L.ext.cidrs.map((x) => x.id)]) { const g = scenery.reg(id); if (g) bb.expandByPoint(g.position); }
    bb.expandByVector(a === 0 ? V(5, 3, 5) : V(10, 4, 10)); bb.min.y = Math.max(bb.min.y, a === 0 ? -2 : 0);
    orbit.bounds = bb;
    const P = to ? to.p : p, Tg = to ? to.t : c.t;      // a remembered camera (going back), or this altitude's view
    if (instant) orbit.set(P, Tg);
    else if (a === 0 && from !== 0) orbit.flyTo(P, Tg, from === 2 ? 1900 : 1700, from === 2 ? 420 : 220);
    else orbit.flyTo(P, Tg, a === from ? 1000 : 1500);
    if (a === 0) stage.shadowAround(c.t, 8);
    else { const b = L.bounds; stage.shadowAround(V(b.cx, 0, (b.minZ + b.zmax) / 2), b.span * 0.62); }
  }

  function setAlt(a, { keepCam = false, cam = null } = {}) {
    a = Math.max(hasLab ? 0 : 1, Math.min(2, a));
    if (!built || a === st.alt) return;
    st.want = a;
    const from = st.alt; st.alt = a;
    stage.hold(2800);
    if (arcs.list.length) arcFade.out = true; FL = a === 2 ? FL : [];
    hw.setAlt(a === 0 ? 0 : 1, { delay: a === 0 ? (from === 2 ? 0.55 : 0.3) : 0 });
    pose(a, from, false);
    applyLens({ arcsDelay: a === 2 ? (from === 0 ? 2.4 : 1.25) : a === 1 ? (from === 0 ? 1.6 : 1.0) : 0 });
    if (!keepCam) camTo(a, false, from, cam);
    labels.resetSizes(); selLabelFor(sel); isolate();
    endsUntil = performance.now() + 4200;
    emit('alt');
  }

  /* ---------------- lenses: what the Network altitude lights ---------------- */
  function pinsFor(n) {
    const Lz = st.lens, y = st.layers, pid = (p) => 'pin:' + n.name + '/' + p.port + '/' + p.proto;
    const sysP = (f) => (n.sys || []).filter(f).map((s) => ({ id: pid(s), c: COL.plumb }));
    const pubP = (f) => n.pins.filter(f).map((p) => ({ id: pid(p), c: p.via === 'lb' ? COL.yel : p.via === 'np' ? COL.org : COL.rose }));
    if (Lz === 'control') return sysP(() => true);
    if (Lz === 'dns') return pubP((p) => p.port === 53 || /dns/i.test(p.what)).map((p) => ({ ...p, c: COL.light }));
    if (Lz === 'reach' || Lz === 'egress') return [];
    let ps = pubP((p) => Lz !== 'combined' || y.np || p.via !== 'np');
    if (Lz === 'combined' && (y.ctl || y.mesh)) ps = ps.concat(sysP((s) => y.ctl || /flannel/.test(s.what)));
    return ps;
  }
  function applyLens({ arcsDelay = 0 } = {}) {
    if (!built) return;
    const on = st.alt === 2;
    FL = on ? net.lensEdges(st.lens).map((f) => Object.assign(f, { key: f.k + '|' + f.ids.join('>') })) : [];
    // pins stand up on the nodes the lens is about
    const shown = new Set();
    for (const n of A.nodes) {
      const p0 = L.nodes[n.id];
      (on ? pinsFor(n) : []).forEach((p, k) => {
        shown.add(p.id); things.color(p.id, p.c);
        things.go(p.id, { x: p0.x - 1.85 + (k % 7) * 0.6, y: NODE_TOP + 0.3, z: p0.z - 1.6 + Math.floor(k / 7) * 0.6, s: 1 }, { delay: arcsDelay * 0.8 + k * 0.03, dur: 0.45 });
      });
    }
    for (const id of pinMap.keys()) if (!shown.has(id)) things.go(id, { y: NODE_TOP - 0.3, s: 0 }, { dur: 0.3 });
    const pol = on && net.colorMode() === 'policy';
    for (const n of A.nsList) for (const p of n.pols) { const h = HOME.get(p.id); if (h) things.go(p.id, pol ? { y: h.y, s: 1 } : { y: h.y - 3, s: 0 }, { delay: pol ? arcsDelay : 0, dur: 0.4 }); }
    paint();
    hiFor(sel);
    if (on || st.alt === 1) {
      if (arcsDelay > 0 && !RM) arcsAt = performance.now() + arcsDelay * 1000; else setArcs();
    }
    emit('lens');
  }
  function setLens(id) {
    if (!net.lensesNow().some((l) => l.id === id)) id = 'combined';
    st.lens = id;
    if (st.alt !== 2) setAlt(2); else applyLens();
  }

  /** The device chain from a node up to the router, by the lab's links: ['lab:router', switch…, node]. */
  function wanPath(nodeId) {
    const dv = hw.byId(nodeId), wan = lab.links.find((l) => l.kind === 'wan');
    if (!dv || !wan) return null;
    const adj = {};
    lab.links.forEach((l) => { if (l.b) { (adj[l.a[0]] ??= []).push(l.b[0]); (adj[l.b[0]] ??= []).push(l.a[0]); } });
    const prev = { [dv.key]: null }, q = [dv.key];
    while (q.length) { const k = q.shift(); if (k === wan.a[0]) break; for (const n of adj[k] || []) if (!(n in prev)) { prev[n] = k; q.push(n); } }
    if (!(wan.a[0] in prev)) return null;
    const path = [];
    for (let k = wan.a[0]; k != null; k = prev[k]) path.push(keyToId[k]);
    return ['lab:router', ...path];
  }
  function buildArcs() {
    const M = new Map();
    const add = (k, a, b, o = {}) => {
      const key = k + '|' + a + '>' + b;
      let x = M.get(key);
      if (!x) M.set(key, (x = { key, k, ids: [a, b], edges: [], a: posOf(a), b: posOf(b), color: EK[k].c, width: WIDTH[k] ?? 0.05, lift: o.lift ?? 0, speed: o.speed ?? 1, gain: o.gain ?? 1.6, lit: 1, bad: 0 }));
      if (o.edge) x.edges.push(o.edge);
      if (o.bad && !x.bad) { x.bad = 1; x.color = BAD; }
      return x;
    };
    if (hasLab && (st.alt === 1 || (st.alt === 2 && st.lens === 'combined' && st.layers.phys))) {
      // the real cables, low over the floor, pulsing with each link's traffic
      for (const l of lab.links) if (l.b) add('phys', keyToId[l.a[0]], keyToId[l.b[0]], { lift: 0.9, speed: physSpeed(l), gain: 1.3 }).link = l;
    }
    if (st.alt === 2) for (const f of FL) {
      let ids = f.ids;
      if (f.k === 'in' && hasLab) ids = wanPath(ids[1]) || ids;      // in through the router and the switches
      for (let i = 0; i < ids.length - 1; i++) add(f.k, ids[i], ids[i + 1], { edge: f.key, bad: f.meta?.bad, lift: f.k === 'in' && ids.length > 2 ? 1.2 : 0 });
    }
    return [...M.values()];
  }
  function setArcs() {
    arcs.set(buildArcs()); relit(); endsUntil = performance.now() + 1500;
    Object.assign(arcFade, { k: 1, out: false, alt: st.alt });
  }
  function physSpeed(l) {
    const node = lab.devices.find((d) => d.key === l.a[0] && isNodeModel(d.model)), x = node && store.at(node.key);
    if (x) return 0.25 + Math.min(1, (x.rx + x.tx) / 5) * 2.2;
    return 0.25 + (store.metrics?.uplink.util ?? 0.1) * 2;
  }
  const arcId = (a) => (a.edges.length > 1 ? 'seg:' + a.key : a.edges[0] ? 'edge:' + a.edges[0] : a.key);
  const arcOf = (id) => arcs.list.find((x) => x.key === id || 'seg:' + x.key === id || (id?.startsWith('edge:') && x.edges.includes(id.slice(5)))) ?? null;
  function hiFor(id) {
    HI = new Set(id && net ? net.edgesFor(id).map((f) => f.key) : []);
    if (id?.startsWith('edge:')) HI.add(id.slice(5));
    if (id?.startsWith('seg:')) arcOf(id)?.edges.forEach((k) => HI.add(k));
  }
  function relit() {
    arcs.lit((a) => {
      if (!sel) return a.bad ? 1.25 : 1;
      const on = a.edges.some((k) => HI.has(k)) || a.ids.includes(sel) || a.key === sel || 'seg:' + a.key === sel;
      return on ? 2 : st.xray ? 0.1 : 0.3;
    });
  }

  /* ---------------- color ---------------- */
  function colorOf(r, mode) {
    const id = r.id, R = A.R[id], s = A.st[id];
    if (r.t === 'deck') {
      const n = R; let c = /^kube-|^default$/.test(n.name) ? 0x7d8aa0 : 0x3b6fd4;
      if (mode === 'policy') { const iso = n.ingPols.length && n.egPols.length, part = n.ingPols.length || n.egPols.length; c = !n.pods.some((p) => !p.hostNet) ? 0x4b576b : iso && n.ingCov === 1 && n.egCov === 1 ? COL.ok : part ? COL.yel : COL.red; }
      if (mode === 'health') c = SC[s] || 0x4b576b;
      if (mode === 'maker') c = MAKER[n.maker?.who] || 0x4b576b;
      return c;
    }
    if (r.t === 'token') { const p = R; return p?.types?.includes('Egress') && !p.types.includes('Ingress') ? COL.org : COL.blue; }
    let c = r.t === 'pod' ? (R.hostNet ? COL.rose : COL.light) : r.t === 'svc' || r.t === 'lbsvc' || r.t === 'svch' ? svcColor(R) : r.t === 'gw' || r.t === 'rt' ? COL.mint
      : r.t === 'app' ? COL.violet : r.t === 'flux' ? COL.blue : COL.plumb;
    if (r.t === 'pod' && st.alt === 1) return s && s !== 'ok' ? SC[s] : c;       // the Floor shows trouble on pods first
    if (mode === 'health' && s && /^(pod|svc|rt|ir|gw|cert|flux):/.test(id)) c = SC[s];
    if (mode === 'maker' && R?.maker && /^(pod|svc|rt|ir|gw|cert|app|ing):/.test(id)) c = MAKER[R.maker.who] || MAKER.Other;
    return c;
  }
  function paint() {
    const mode = net.colorMode();
    for (const r of things.items()) if (r.t !== 'pin') things.color(r.id, colorOf(r, mode));
  }

  /* ---------------- labels ---------------- */
  const short = (dv) => (dv.nodeRec ? dv.nodeRec.short || dv.name : dv.layout.name || dv.key);
  function makeLabels() {
    labels.clear(); selLabel = null;
    for (const dv of hw.devices) {
      const node = dv.kind === 'node';
      const gpuTag = dv.nodeRec?.gpus?.length ? `<span class="gpu-tag" title="${esc(dv.nodeRec.gpus.map((g) => g.product).join(', '))}">GPU</span>` : '';
      const l = labels.add(dv.id, `<b>${esc(short(dv))}</b>${gpuTag}<span class="v"></span>`, { cls: 'machine ' + dv.kind, prio: 1, ay: '-50%',
        at: () => {
          if (hw.busy) return null;
          if (hw.alt === 0) { const b = hw.worldBox(dv); return V((b.min.x + b.max.x) / 2, b.max.y + 0.55, (b.min.z + b.max.z) / 2); }
          const p = hw.top(dv); return p.set(p.x, 0.05, p.z + (node ? 3.05 : 1.6));
        },
        show: () => st.labels && (st.alt < 2 || node) });
      dv.label = l;
    }
    for (const d of L.decks) labels.add(d.id, esc(A.R[d.id].name), { cls: 'ns', prio: 2, ax: '0%', ay: '-100%',
      at: () => (things.scale(d.id) > 0.6 ? things.pos(d.id).add(V(-d.w / 2 + 0.2, 0.15, -d.d / 2 + 0.15)) : null), show: () => st.alt === 2 && st.labels });
    const ext = [['ext:outside', 'Outside the cluster'], ['ext:public', 'Public addresses'], ['ext:resolver', 'Upstream DNS'], ['lab:router', 'Router · LAN'],
      ...L.ext.cidrs.map((c) => [c.id, c.cidr]), ...L.ext.addrs.map((a) => [a.id, a.id.slice(5)])];
    for (const [id, t] of ext) {
      const g = scenery.reg(id); if (!g) continue;
      labels.add(id, esc(t), { cls: 'ext', prio: 3, ay: id === 'ext:outside' ? '0%' : '-100%',
        at: () => (id === 'ext:outside' ? V(L.ext.xmin + 2, 12.4, L.ext.curtZ) : g.position.clone().add(V(0, id === 'ext:public' ? 6 : 1.9, 0))), show: () => st.alt === 2 && fade.net > 0.5 });
    }
    for (const b of L.bands) if (b.first) labels.add('band:' + b.t, `${esc(b.t)} <small>${b.count}</small>`, { cls: 'band', prio: 4, ax: '0%', ay: '-50%',
      at: () => V(b.xl + 0.2, b.y + 0.05, b.z + b.d / 2 + 0.25), show: () => st.alt === 2 && fade.net > 0.6 && st.labels });
    if (pending.length) labels.add('pending', `Not scheduled <small>${pending.length}</small>`, { cls: 'band warn', prio: 1, ay: '0%', at: () => FLOOR.pendingAt.clone(), show: () => st.alt === 1 });
  }
  /** Things with no standing label get one while selected. */
  function selLabelFor(id) {
    if (selLabel) { labels.clear((l) => l === selLabel); selLabel = null; }
    if (!id || !net || labels.list.some((l) => l.id === id)) return;
    if (/^(phys\||seg:|lab:)/.test(id) || !placed(id)) return;
    const d = net.describe0(id);
    selLabel = labels.add(id, esc(d.t || id), { cls: 'sel1', prio: 0,
      at: () => { const a = id.startsWith('edge:') ? arcs.list.find((x) => x.edges.includes(id.slice(5))) : null; return a ? arcs.point(a, 0.5) : needs(id) > st.alt ? null : posOf(id).add(V(0, 0.5, 0)); } });
  }

  /* ---------------- telemetry ---------------- */
  function tick() {
    if (!built) return;
    hw.leds();
    for (const dv of hw.devices) {
      const m = hw.metric(dv, st.mode);
      if (dv.kind === 'node' && dv.nodeRec) padX[dv.nodeRec.id] = store.metrics ? m.x : null;
      const v = dv.label?.el.querySelector('.v');
      if (v) v.textContent = store.metrics && st.alt < 2 ? m.txt : '';
    }
    if (st.alt >= 1) arcs.speed((a) => (a.link ? physSpeed(a.link) : a.speed ?? 1));
    // the floor's racers run with each node's network traffic
    scenery.activity(A.nodes.map((n) => { const dv = hw.byId(n.id), x = dv && store.at(dv.key); return x ? Math.min(1, (x.rx + x.tx) / 2.5) : 0.3; }));
  }

  /* ---------------- selection, hover, picking ---------------- */
  const ray = new THREE.Raycaster();
  function pick(e) {
    if (!built) return null;
    stage.ray(e, ray);
    let best = null;
    const take = (h) => { if (h && h.id && (!best || h.d < best.d)) best = h; };
    const hh = hw.pick(ray); if (hh) take({ id: hh.dv.id, d: hh.d });
    take(things.pick(ray));
    take(scenery.pick(ray));
    const c = arcs.list.length ? arcs.pick(e, camera, stage.canvas.getBoundingClientRect()) : null;
    // A solid thing under the pointer wins. A cable wins over open space, a deck's floor or the outside wall,
    // where it is drawn in front; it can always be picked anywhere else along its length.
    const open = !best || /^(ns:|ext:outside)/.test(best.id);
    if (c && open && (!best || c.d < best.d + 0.5)) return arcId(c.arc);
    return best?.id ?? null;
  }
  function tip(id) {
    if (!id || !net) return '';
    if (id.startsWith('phys|')) { const a = arcs.list.find((x) => x.key === id); return a ? 'Ethernet · ' + linkName(a) : ''; }
    if (id.startsWith('seg:')) { const a = arcOf(id); return a ? 'Cable · ' + EK[a.k].t + ' · ' + a.edges.length + ' paths' : ''; }
    if (id === 'lab:router') return 'Router · LAN, from the lab layout';
    const dv = hw.byId(id);
    if (dv) { const m = hw.metric(dv, st.mode); return (dv.kind === 'node' ? 'Node' : 'Switch') + ' · ' + dv.name + (store.metrics ? ' · ' + m.txt : ''); }
    const d = net.describe0(id);
    return (d.k ? d.k.replace(/ ·.*/, '') + ' · ' : '') + (d.t || id);
  }
  const linkName = (a) => a.ids.map((i) => hw.byId(i)?.name ?? i).join(' to ');
  function select(id) {
    sel = id || null; hiFor(sel); relit(); isolate(); selLabelFor(sel);
    if (sel && needs(sel) > st.alt) setAlt(needs(sel));
  }
  /** What stays solid in X-ray: ids (things, labels) and hardware devices, or null when X-ray is not acting. */
  let XR = null;
  function isolate() {
    XR = null;
    if (!st.xray || !sel || !built) { things.dim(null); return; }
    const ids = new Set([sel]), devs = new Set();
    const dvOf = (id) => (id ? hw.byId(id) : null);
    const arc = /^(phys\||seg:|edge:)/.test(sel) ? arcOf(sel) : null;
    if (arc) arc.ids.forEach((i) => ids.add(i));
    else if (sel === 'lab:router') hw.wanDevices().forEach((dv) => ids.add(dv.id));
    else if (dvOf(sel)) { const n = A.R[sel]; if (st.alt === 1 && n?.kind === 'Node') n.pods.forEach((p) => ids.add(p.id)); }
    else if (st.alt === 1) { const n = A.R[sel]; if (n?.kind === 'Pod' && n.node) ids.add(n.node.id); }
    else net.neighbors(sel).forEach((i) => ids.add(i));
    // the machines under whatever stays: a pod's node, a namespace's nodes
    for (const i of [...ids]) { const r = A.R[i]; if (r?.kind === 'Pod' && r.node) ids.add(r.node.id); if (r?.kind === 'Namespace') r.pods?.forEach((p) => p.node && ids.add(p.node.id)); }
    for (const i of ids) { const dv = dvOf(i); if (dv) devs.add(dv); }
    XR = { ids, devs };
    things.dim(ids);
  }
  function beaconAt() {
    if (!sel || st.alt === 0 || /^(edge:|seg:|phys\|)/.test(sel)) return null;
    const dv = hw.byId(sel);
    if (dv) { if (hw.busy) return null; const p = hw.top(dv); return { p: V(p.x, 0.06, p.z), r: dv.kind === 'node' ? 3.4 : 2.3, beam: false }; }
    if (/^(ext|addr|lab):/.test(sel)) { const g = scenery.reg(sel); return g && fade.net > 0.5 ? { p: g.position.clone(), r: 1.6, beam: false } : null; }
    const r = things.item(sel);
    if (!r || r.s < 0.3) return null;
    if (r.t === 'deck') return { p: r.p.clone().add(V(0, 0.14, 0)), r: Math.max(r.w, r.d) * 0.58, beam: false };
    const base = r.t === 'pod' ? r.p.y - 0.36 * r.s : r.t === 'svc' || r.t === 'lbsvc' ? r.p.y - r.h / 2 : r.p.y - 0.1;
    return { p: V(r.p.x, base, r.p.z), r: 0.72 };
  }
  /** Does it have a place in the world? (A detection, say, is only a card.) */
  const placed = (id) => !!id && (has(id) || /^(edge:|seg:|phys\|)/.test(id));
  function flyTo(id) {
    if (!built || !placed(id)) return;
    if (needs(id) > st.alt) setAlt(needs(id), { keepCam: true });
    const dv = hw.byId(id);
    let t, d;
    if (dv && st.alt === 0) { const b = hw.worldBox(dv); t = b.getCenter(V()); d = 6; }
    else if (/^(edge:|seg:|phys\|)/.test(id)) {
      const a = arcOf(id);
      if (!a) return; t = arcs.point(a, 0.5); d = Math.max(12, a.a.distanceTo(a.b) * 0.9);
    } else if (dv) { t = posOf(id); t.y = 0.5; d = dv.kind === 'node' ? 30 : 20; }
    else if (id.startsWith('ns:')) { const r = things.item(id); t = HOME.get(id) ? V(HOME.get(id).x, HOME.get(id).y, HOME.get(id).z) : posOf(id); d = Math.max(r.w, r.d) * 1.7; }
    else if (/^(ext|addr|lab):/.test(id)) { t = posOf(id); d = id === 'ext:outside' ? 40 : 18; }
    else {
      const h = (st.alt === 1 ? FLOOR.get(id) : null) || HOME.get(id);
      t = h ? V(h.x, h.y, h.z) : posOf(id); d = st.alt === 2 ? 28 : 22;
    }
    orbit.flyToPoint(t, d, 1100);
  }
  const reset = () => camTo(st.alt);

  /** For the wheel: the point on whatever object is under the cursor. */
  orbit.pickPoint = (r) => {
    if (!built) return null;
    let d = null;
    const h = hw.pick(r); if (h) d = h.d;
    const t = things.pick(r); if (t && (d == null || t.d < d)) d = t.d;
    return d == null ? null : r.ray.at(d, V());
  };

  /* ---------------- every frame ---------------- */
  let last = { s: null, h: null }, lastNow = performance.now();
  function update(dt, T) {
    if (!built) return;
    const now = performance.now(), rdt = Math.min(0.5, (now - lastNow) / 1000); lastNow = now;   // the real clock: fades finish on time even when frames are slow
    // the floor leaves fast on the way down (the camera drops close to it), arrives gently on the way up
    fade.floor += ((st.alt >= 1 ? 1 : 0) - fade.floor) * Math.min(1, rdt * (st.alt >= 1 ? 2.2 : 5));
    fade.net += ((st.alt === 2 ? 1 : 0) - fade.net) * Math.min(1, rdt * (st.alt === 2 ? 1.5 : 3.2));
    for (const k of ['floor', 'net']) if (Math.abs(fade[k] - (k === 'floor' ? +(st.alt >= 1) : +(st.alt === 2))) < 0.004) fade[k] = k === 'floor' ? +(st.alt >= 1) : +(st.alt === 2);
    if (RM) { fade.floor = st.alt >= 1 ? 1 : 0; fade.net = st.alt === 2 ? 1 : 0; }
    // the landscape: there at every altitude, its ground lowered under the shelf's hanging cables at Hardware
    fade.ground = Math.min(1, fade.ground + rdt / 0.8);
    const gy = st.alt === 0 && hasLab ? Math.min(-0.5, hw.hangY - 0.7) : 0;
    fade.gy += (gy - fade.gy) * Math.min(1, rdt * (st.alt === 0 ? 4 : 2.2)); if (Math.abs(gy - fade.gy) < 0.005 || RM) fade.gy = gy;
    const sh = fade.shown;
    if (Math.abs(sh[0] - fade.floor) > 0.002 || Math.abs(sh[1] - fade.net) > 0.002 || Math.abs(sh[2] - fade.ground) > 0.002 || Math.abs(sh[3] - fade.gy) > 0.001) { scenery.fade(fade); fade.shown = [fade.floor, fade.net, fade.ground, fade.gy]; }
    // the lab console's tight bloom on the shelf, the network's softer one above it
    const k = fade.floor;
    stage.post.setBloom({ strength: 1 - 0.32 * k, radius: 0.15 * k, falloff: [1, 0.45 + 0.1 * k, 0.12 + 0.16 * k, 0.1 * k, 0.03 * k] });
    for (const [id, x] of Object.entries(padX)) scenery.pad(id, x, fade.floor * (st.alt === 2 ? 0.3 : 1));

    things.update();
    const sdv = sel ? hw.byId(sel) : null, hdv = hov ? hw.byId(hov) : null;
    hw.update(dt, { mode: st.mode, sel: sdv, hover: hdv, flows: st.flows, heat: st.alt === 1, keep: XR?.devs ?? null });
    if (arcFade.out) { arcFade.k -= rdt / 0.35; if (arcFade.k <= 0 || RM) { arcs.set([]); Object.assign(arcFade, { k: 1, out: false }); } }
    if (arcsAt && now >= arcsAt) { arcsAt = 0; setArcs(); }
    if (arcs.list.length && (things.busy || hw.busy || now < endsUntil)) arcs.ends((a) => [posOf(a.ids[0]), posOf(a.ids[1])]);
    arcs.update(T, dt);
    const fa = arcFade.alt === 2 ? fade.net : arcFade.alt === 1 ? fade.floor : 0;
    arcs.material.uniforms.uFade.value = fa * Math.max(0, arcFade.k) * (arcFade.out ? Math.max(0, arcFade.k) : 1);
    arcs.material.uniforms.uSway.value = arcFade.alt === 2 ? 1 : 0.25;
    scenery.update(dt, T);
    const b = beaconAt(); b ? beacon.show(b.p, b.r, b.beam !== false) : beacon.show(null);
    beacon.update(dt, T);
    if (last.s !== sel || last.h !== hov) { last = { s: sel, h: hov }; }
    labels.place({ sel, hover: hov, dim: XR ? XR.ids : null, blockers: blockers() });
  }

  return {
    st, build, has, placed, setAlt, setLens, applyLens, pick, tip, select, flyTo, reset, tick, update, isolate, relit, paint, posOf, needs,
    get A() { return A; }, get L() { return L; }, get net() { return net; }, get hw() { return hw; }, get lab() { return lab; },
    get hasLab() { return hasLab; }, arcOf,
    /** Anything still moving between places (an altitude change, paths about to appear)? */
    get busy() { return things.busy || hw?.busy || !!arcsAt || arcFade.out; },
    camState: () => ({ p: camera.position.clone(), t: orbit.controls.target.clone() }), get built() { return built; }, get pending() { return pending; }, get FL() { return FL; },
    arcs, things, labels, scenery,
    setHover(id) { hov = id; },
    setMode(m) { st.mode = m; tick(); },
    setXray(v) { st.xray = !!v; prefs?.set('xray', v ? '1' : '0'); isolate(); relit(); },
    /** The physical link an Ethernet arc stands for. */
    physOf: (id) => arcs.list.find((a) => a.key === id) ?? null,
    linkName,
  };
}
