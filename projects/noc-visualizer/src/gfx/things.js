// gfx/things.js: every cluster object on the Floor and Network altitudes, GPU-instanced.
//
// One InstancedMesh per shape (pods, Service columns, gateways, routes, decks, …), so a cluster of
// thousands of objects is still a few dozen draw calls. Each object can carry glowing parts (a pod's
// ring, a Service's cap) in their own instanced pools on the bloom layer. Objects move between places
// with eased, staggered flights; nothing costs CPU while they rest.
//
//   const T = createThings(parent);
//   T.set(items)                     items: [{ id, t, color, h, w, d }] (t: pod, svc, lbsvc, svch, gw, rt, svclb, app, cert, flux, deck, pin, token)
//   T.go(id, { x, y, z, s, w, d }, { delay, dur, arc })     where it should be, and how to get there
//   T.color(id, hex), T.dim(setOrNull), T.pos(id), T.pick(raycaster), T.update(dt)
import * as THREE from 'three';
import { RoundedBoxGeometry } from 'three/addons/geometries/RoundedBoxGeometry.js';
import { GLOW_LAYER } from '../core/glow.js';

const RM = matchMedia('(prefers-reduced-motion: reduce)').matches;
function capsuleGeo(r, len) {
  const p = [];
  for (let i = 0; i <= 6; i++) { const a = -Math.PI / 2 + i / 6 * Math.PI / 2; p.push(new THREE.Vector2(Math.max(1e-3, r * Math.cos(a)), -len / 2 + r + r * Math.sin(a))); }
  for (let i = 0; i <= 6; i++) { const a = i / 6 * Math.PI / 2; p.push(new THREE.Vector2(Math.max(1e-3, r * Math.cos(a)), len / 2 - r + r * Math.sin(a))); }
  return new THREE.LatheGeometry(p, 18);
}
function shieldGeo() {
  const s = new THREE.Shape(); s.moveTo(-0.3, 0.34); s.lineTo(0.3, 0.34); s.lineTo(0.3, 0.04); s.quadraticCurveTo(0.28, -0.26, 0, -0.4); s.quadraticCurveTo(-0.28, -0.26, -0.3, 0.04); s.lineTo(-0.3, 0.34);
  const g = new THREE.ExtrudeGeometry(s, { depth: 0.09, bevelEnabled: true, bevelThickness: 0.03, bevelSize: 0.03, bevelSegments: 2 }); g.center(); return g;
}
function chevronGeo() {
  const s = new THREE.Shape(); s.moveTo(-0.42, -0.22); s.lineTo(0, 0.14); s.lineTo(0.42, -0.22); s.lineTo(0.42, 0.04); s.lineTo(0, 0.4); s.lineTo(-0.42, 0.04); s.lineTo(-0.42, -0.22);
  const g = new THREE.ExtrudeGeometry(s, { depth: 0.08, bevelEnabled: true, bevelThickness: 0.02, bevelSize: 0.02, bevelSegments: 1 }); g.center(); g.rotateX(-Math.PI / 2); return g;
}
const rotX = (g) => { g.rotateX(Math.PI / 2); return g; };

/* solids glow a little in their own color: emissive is multiplied by the instance color */
function solid(e = 0.22, o = {}) {
  const m = new THREE.MeshStandardMaterial({ color: 0xffffff, emissive: new THREE.Color(e, e, e), roughness: 0.42, metalness: 0.3, envMapIntensity: 0.45, ...o });
  m.onBeforeCompile = (sh) => { sh.fragmentShader = sh.fragmentShader.replace('vec3 totalEmissiveRadiance = emissive;', 'vec3 totalEmissiveRadiance = emissive * vColor;'); };
  m.customProgramCacheKey = () => 'tinted-emissive';
  return m;
}
const glowMat = (k = 1.6, o = 1, extra = {}) => new THREE.MeshBasicMaterial({ color: new THREE.Color(k, k, k), transparent: true, opacity: o, blending: THREE.AdditiveBlending, depthWrite: false, ...extra });

/* parts per kind: [pool name, local offset y (×h for 'top'), scale fn] */
const SHAPES = () => ({
  pod: { geo: capsuleGeo(0.29, 0.66), mat: solid(0.08, { metalness: 0.15, roughness: 0.5, envMapIntensity: 0.2 }) },
  podRing: { geo: rotX(new THREE.TorusGeometry(0.305, 0.028, 6, 32)), mat: glowMat(1.4, 0.75), glow: 1 },
  hex: { geo: new THREE.CylinderGeometry(0.44, 0.47, 1, 6), mat: solid(0.3) },
  hexCap: { geo: new THREE.CylinderGeometry(0.34, 0.34, 0.05, 6), mat: glowMat(1.6, 0.75), glow: 1 },
  halo: { geo: rotX(new THREE.TorusGeometry(0.62, 0.03, 6, 44)), mat: glowMat(1.6, 0.7), glow: 1 },
  ring: { geo: rotX(new THREE.TorusGeometry(0.36, 0.08, 10, 28)), mat: solid(0.5) },
  arch: { geo: new THREE.TorusGeometry(0.62, 0.12, 14, 40, Math.PI), mat: solid(0.55) },
  archGlow: { geo: new THREE.CircleGeometry(0.5, 32, 0, Math.PI), mat: glowMat(1.5, 0.28, { side: THREE.DoubleSide }), glow: 1 },
  chev: { geo: chevronGeo(), mat: solid(0.5) },
  tray: { geo: new THREE.CylinderGeometry(0.5, 0.52, 0.12, 32), mat: solid(0.12) },
  trayRim: { geo: rotX(new THREE.TorusGeometry(0.5, 0.022, 6, 48)), mat: glowMat(1.3, 0.6), glow: 1 },
  crystal: { geo: new THREE.OctahedronGeometry(0.42), mat: solid(0.55) },
  crystalWire: { geo: new THREE.OctahedronGeometry(0.64), mat: new THREE.MeshBasicMaterial({ color: 0xffffff, wireframe: true, transparent: true, opacity: 0.45, blending: THREE.AdditiveBlending, depthWrite: false }), glow: 1 },
  shield: { geo: shieldGeo(), mat: solid(0.45) },
  cube: { geo: new RoundedBoxGeometry(0.7, 0.45, 0.7, 2, 0.08), mat: solid(0.45) },
  orbit: { geo: new THREE.TorusGeometry(0.56, 0.025, 6, 48).rotateX(1.15), mat: glowMat(1.6, 0.9), glow: 1 },
  pin: { geo: new THREE.CylinderGeometry(0.14, 0.14, 0.55, 12), mat: solid(0.5) },
  token: { geo: new THREE.CylinderGeometry(0.26, 0.26, 0.12, 6), mat: solid(0.5) },
  deck: { geo: new RoundedBoxGeometry(1, 1, 1, 2, 0.04), mat: new THREE.MeshStandardMaterial({ color: 0xffffff, roughness: 0.45, metalness: 0.3, envMapIntensity: 0.12, emissive: 0x060b14 }) },
  deckEdge: { geo: new THREE.BoxGeometry(1, 1, 1), mat: glowMat(1.15, 0.85), glow: 1 },
});
/* what each kind is made of: [pool, (item) → local transform] */
const M4 = () => new THREE.Matrix4();
const KINDS = {
  pod: [['pod', () => M4()], ['podRing', () => M4()]],
  svc: [['hex', (it) => M4().makeScale(1, it.h, 1)], ['hexCap', (it) => M4().makeTranslation(0, it.h / 2 + 0.03, 0)]],
  lbsvc: [['hex', (it) => M4().makeScale(1, it.h, 1)], ['hexCap', (it) => M4().makeTranslation(0, it.h / 2 + 0.03, 0)], ['halo', (it) => M4().makeTranslation(0, it.h / 2 + 0.38, 0)]],
  svch: [['ring', () => M4()]],
  gw: [['arch', () => M4()], ['archGlow', () => M4()]],
  rt: [['chev', () => M4()]],
  svclb: [['tray', () => M4()], ['trayRim', () => M4().makeTranslation(0, 0.05, 0)]],
  app: [['crystal', () => M4()], ['crystalWire', () => M4()]],
  cert: [['shield', () => M4()]],
  flux: [['cube', () => M4()], ['orbit', () => M4()]],
  pin: [['pin', () => M4()]],
  token: [['token', () => M4()]],
  deck: [['deck', (it) => M4().makeScale(it.w, 0.24, it.d), 0.16],
    ['deckEdge', (it) => M4().makeTranslation(0, 0.125, it.d / 2 - 0.03).multiply(M4().makeScale(it.w - 0.1, 0.035, 0.035))],
    ['deckEdge', (it) => M4().makeTranslation(0, 0.125, -it.d / 2 + 0.03).multiply(M4().makeScale(it.w - 0.1, 0.035, 0.035))],
    ['deckEdge', (it) => M4().makeTranslation(it.w / 2 - 0.03, 0.125, 0).multiply(M4().makeScale(0.035, 0.035, it.d - 0.1))],
    ['deckEdge', (it) => M4().makeTranslation(-it.w / 2 + 0.03, 0.125, 0).multiply(M4().makeScale(0.035, 0.035, it.d - 0.1))]],
};
const ease = (k) => (k < 0.5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2);
const settle = (k) => { const c1 = 1.25, c3 = c1 + 1; return 1 + c3 * Math.pow(k - 1, 3) + c1 * Math.pow(k - 1, 2); };   // ease-out with a small overshoot

export function createThings(parent) {
  const shapes = SHAPES(), root = new THREE.Group(); parent.add(root);
  let pools = {}, items = [], byId = new Map(), moving = new Set(), dimSet = null;
  const tmp = new THREE.Matrix4(), col = new THREE.Color();

  function set(list) {
    for (const p of Object.values(pools)) { root.remove(p.mesh); p.mesh.dispose(); }
    pools = {}; items = []; byId = new Map(); moving.clear();
    const need = {};
    for (const it of list) for (const [pn] of KINDS[it.t]) need[pn] = (need[pn] || 0) + 1;
    for (const [pn, n] of Object.entries(need)) {
      const sh = shapes[pn], mesh = new THREE.InstancedMesh(sh.geo, sh.mat, n);
      mesh.instanceColor = new THREE.InstancedBufferAttribute(new Float32Array(n * 3), 3);
      mesh.frustumCulled = false; mesh.castShadow = !sh.glow && pn !== 'deck'; mesh.receiveShadow = false;
      if (sh.glow) { mesh.layers.enable(GLOW_LAYER); mesh.renderOrder = 5; }
      mesh.userData.pool = pn; mesh.userData.ids = [];
      root.add(mesh); pools[pn] = { mesh, n: 0 };
    }
    for (const it of list) {
      const rec = { ...it, parts: [], p: new THREE.Vector3(it.x ?? 0, it.y ?? 0, it.z ?? 0), s: 0, a: null, c: new THREE.Color(it.color ?? 0xffffff), w: it.w ?? 1, d: it.d ?? 1, h: it.h ?? 1 };
      for (const [pn, local, f] of KINDS[it.t]) { const P = pools[pn], i = P.n++; P.mesh.userData.ids[i] = it.id; rec.parts.push({ P, i, local: local(rec), f: f ?? 1 }); }
      items.push(rec); byId.set(it.id, rec);
      write(rec); paint(rec);
    }
    for (const P of Object.values(pools)) { P.mesh.instanceMatrix.needsUpdate = true; P.mesh.instanceColor.needsUpdate = true; }
  }
  const mT = new THREE.Matrix4(), mS = new THREE.Matrix4();
  function write(r) {
    const s = Math.max(r.s, 1e-4);
    mT.makeTranslation(r.p.x, r.p.y, r.p.z); mS.makeScale(s, s, s);
    for (const pt of r.parts) {
      tmp.multiplyMatrices(mT, mS).multiply(pt.local); pt.P.mesh.setMatrixAt(pt.i, tmp); pt.P.mesh.instanceMatrix.needsUpdate = true;
      // three.js caches an instanced mesh's bounding sphere on its first raycast and skips rays that miss it:
      // drop it whenever an instance moves, or objects that moved since (onto their decks, say) cannot be picked
      pt.P.mesh.boundingSphere = null; pt.P.mesh.boundingBox = null;
    }
  }
  function paint(r) {
    const k = dimSet && !dimSet.has(r.id) ? 0.16 : 1;
    for (const pt of r.parts) { col.copy(r.c).multiplyScalar(k * pt.f); pt.P.mesh.setColorAt(pt.i, col); pt.P.mesh.instanceColor.needsUpdate = true; }
  }
  return {
    root, set,
    has: (id) => byId.has(id),
    item: (id) => byId.get(id) ?? null,
    /** Move an object to where it should be: { x, y, z, s } (any subset); opts { delay (s), dur (s), arc (height of a hop) } */
    go(id, to, { delay = 0, dur = 0.9, arc = 0, bounce = false, now = performance.now() } = {}) {
      const r = byId.get(id); if (!r) return;
      const P1 = new THREE.Vector3(to.x ?? r.p.x, to.y ?? r.p.y, to.z ?? r.p.z), s1 = to.s ?? r.s;
      if (RM || dur <= 0) { r.p.copy(P1); r.s = s1; r.a = null; write(r); moving.delete(r); return; }
      if (r.p.distanceToSquared(P1) < 1e-8 && Math.abs(r.s - s1) < 1e-4 && !r.a) return;
      r.a = { p0: r.p.clone(), s0: r.s, p1: P1, s1, t0: now + delay * 1000, d: dur * 1000, arc, bounce };
      moving.add(r);
    },
    get busy() { return moving.size > 0; },
    color(id, hex) { const r = byId.get(id); if (!r) return; r.c.set(hex); paint(r); },
    dim(set) { dimSet = set; for (const r of items) paint(r); },
    pos(id, out = new THREE.Vector3()) { const r = byId.get(id); return r ? out.copy(r.p) : null; },
    scale: (id) => byId.get(id)?.s ?? 0,
    /** What is under a ray: { id, d } or null. */
    pick(ray) {
      const hit = ray.intersectObjects(Object.values(pools).filter((p) => !shapes[p.mesh.userData.pool].glow).map((p) => p.mesh), false)[0];
      return hit ? { id: hit.object.userData.ids[hit.instanceId], d: hit.distance } : null;
    },
    update() {
      if (!moving.size) return;
      const now = performance.now();
      for (const r of moving) {
        const a = r.a, k = (now - a.t0) / a.d;
        if (k < 0) continue;
        const kk = Math.min(1, k), e = a.bounce ? settle(kk) : ease(kk);
        r.p.lerpVectors(a.p0, a.p1, e); if (a.arc) r.p.y += Math.sin(Math.PI * kk) * a.arc;
        r.s = a.s0 + (a.s1 - a.s0) * e;
        write(r);
        if (k >= 1) { r.a = null; moving.delete(r); }
      }
    },
    items: () => items,
  };
}
