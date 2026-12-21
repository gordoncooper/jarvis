// gfx/hardware.js: the lab's real boxes, at both of their poses.
//
// On the Hardware altitude they stand on edge on the shelf, cabled exactly as the layout says, with the
// lab console's metric bars and status frames. Going up, they lie down and spread into the node row that
// the Floor and Network altitudes stand on, and the switches move to the front. The same objects (and the
// same LEDs, driven by telemetry and health) carry through every altitude.
// Built in meters at identity (the drop-in cable kit works in world space), then scaled to world units.
import * as THREE from 'three';
import { dropIn } from '../core/assets.js';
import { isNodeModel, isSwitchModel, modelSpec } from '../data/lab.js';
import { createCableKit } from '../drop-ins/dropin-cables.js';
import { findDropIn, GLOW_LAYER } from '../drop-ins/dropin.js';
import { rampRGB, clamp } from '../core/util.js';

const RM = matchMedia('(prefers-reduced-motion: reduce)').matches;
const V = (x, y, z) => new THREE.Vector3(x, y, z);
const FRONT_Z = 0.09, BAR_H = 0.09, CAT6 = 0x2b2f36, WHITE = 0xe8e8e4, EDGE_BLUE = new THREE.Color(0x6f9be0).multiplyScalar(1.15);
const rampCol = (x) => new THREE.Color().setRGB(...rampRGB(x).map((v) => v / 255), THREE.SRGBColorSpace);
const ease = (k) => (k < 0.5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2);
function rrPts(w, d, r, y, cx, cz, seg = 5) {
  const a = w / 2, b = d / 2, P = [];
  [[a - r, b - r, 0], [-a + r, b - r, Math.PI / 2], [-a + r, -b + r, Math.PI], [a - r, -b + r, 1.5 * Math.PI]].forEach(([x, z, s]) => {
    for (let i = 0; i <= seg; i++) { const t = s + i / seg * Math.PI / 2; P.push(V(cx + x + r * Math.cos(t), y, cz + z + r * Math.sin(t))); }
  });
  return P;
}

/** layout: a jarvis.lab/1 layout (the store's, or one made up from the cluster's nodes); scale: meters → world; at: the shelf's world position. */
export async function createHardware(parent, store, { layout: L, scale, at }) {
  const group = new THREE.Group(); parent.add(group);
  const models = [...new Set(L.devices.map((d) => d.model))];
  const bases = Object.fromEntries(await Promise.all(models.map(async (m) => [m, await dropIn(m)])));
  const nodes = L.devices.filter((d) => isNodeModel(d.model)), sws = L.devices.filter((d) => isSwitchModel(d.model)), N = nodes.length;
  const DEV = L.devices.map((d) => {
    const kind = isNodeModel(d.model) ? 'node' : 'switch';
    const dv = { key: d.key, model: d.model, layout: d, d: bases[d.model].clone(), kind };
    dv.d.ref = dv; group.add(dv.d.object);
    const o = dv.d.object;
    // the model's own box, unrotated: for the flat pose and the top anchor
    o.rotation.set(0, 0, 0); o.position.set(0, 0, 0); o.updateMatrixWorld(true);
    const bb0 = new THREE.Box3().setFromObject(o, true);
    dv.c0 = bb0.getCenter(V(0, 0, 0)); dv.min0 = bb0.min.clone(); dv.max0 = bb0.max.clone();
    dv.topLocal = V(dv.c0.x, dv.max0.y, dv.c0.z);
    // shelf pose: standing on edge; width measured dynamically so any model size packs without overlap
    o.rotation.set(0, 0, -Math.PI / 2); o.updateMatrixWorld(true);
    dv._bbRot = new THREE.Box3().setFromObject(o, true);
    dv.i = kind === 'node' ? nodes.indexOf(d) : sws.indexOf(d);
    return dv;
  });
  const NODE_GAP = 0.008, GROUP_GAP = 0.025, SW_GAP = 0.006;
  let cursorX = 0;
  const nodeDevs = DEV.filter((dv) => dv.kind === 'node').sort((a, b) => a.i - b.i);
  const swDevs = DEV.filter((dv) => dv.kind === 'switch').sort((a, b) => a.i - b.i);
  for (const dv of nodeDevs) {
    const bb = dv._bbRot, w = bb.max.x - bb.min.x;
    dv.d.object.position.set(cursorX - bb.min.x, -bb.min.y, FRONT_Z - bb.max.z);
    dv.d.object.updateMatrixWorld(true);
    cursorX += w + NODE_GAP;
  }
  if (nodeDevs.length && swDevs.length) cursorX += GROUP_GAP - NODE_GAP;
  for (const dv of swDevs) {
    const bb = dv._bbRot, w = bb.max.x - bb.min.x;
    dv.d.object.position.set(cursorX - bb.min.x, -bb.min.y, FRONT_Z - bb.max.z);
    dv.d.object.updateMatrixWorld(true);
    cursorX += w + SW_GAP;
  }
  const byKey = Object.fromEntries(DEV.map((d) => [d.key, d]));
  // center the shelf on x = 0
  const all = new THREE.Box3(); DEV.forEach((d) => all.expandByObject(d.d.object));
  const shift = all.getCenter(V(0, 0, 0)); shift.y = 0; shift.z = 0;
  DEV.forEach((d) => { d.d.object.position.sub(shift); d.d.object.updateMatrixWorld(true); d.shelf = { p: d.d.object.position.clone(), q: d.d.object.quaternion.clone() }; });
  const shelfBox = new THREE.Box3(); DEV.forEach((d) => shelfBox.expandByObject(d.d.object));

  /* cables, exactly as cabled: routing from the lab console */
  const kit = createCableKit(group), cables = [];
  const ZB = FRONT_Z - 0.187 - 0.045, XR = shelfBox.max.x + 0.03;
  for (const l of L.links) {
    const A = byKey[l.a[0]], B = l.b && byKey[l.b[0]];
    if (!A) continue;
    if (l.kind === 'eth' && B && A.kind === 'node') {
      const i = A.i, y0 = 0.012 + i * 0.0055, z0 = ZB - i * 0.0045, xr = XR + i * 0.0045;
      const c = kit.connect(A.d, l.a[1], B.d, l.b[1], { color: CAT6, flow: 'duplex', lead: [0.025, 0.012],
        via: (P, Q) => [V(P.tail.x, y0 + 0.03, z0 + 0.01), V(P.tail.x + 0.02, y0, z0), V(xr - 0.03, y0, z0), V(xr, y0 + 0.01, z0 + 0.03), V(xr, Q.p.y - 0.01, FRONT_Z - 0.04), V(xr - 0.01, Q.p.y, FRONT_Z + 0.055 + i * 0.003), V(Q.tail.x + 0.03, Q.p.y, Q.tail.z + 0.03)] });
      cables.push(Object.assign(c, { kind: 'eth', dev: A, devs: [A, B] }));
    } else if (l.kind === 'uplink' && B) {
      const c = kit.connect(A.d, l.a[1], B.d, l.b[1], { color: WHITE, flow: 'surge', lead: [0.03, 0.015],
        via: (P, Q) => [V(P.p.x + 0.03, P.p.y - 0.035, FRONT_Z + 0.10), V(P.p.x + 0.065, P.p.y + 0.01, FRONT_Z + 0.12), V(Q.p.x + 0.045, Q.p.y - 0.03, FRONT_Z + 0.10), V(Q.p.x + 0.02, Q.p.y + 0.005, FRONT_Z + 0.065)] });
      cables.push(Object.assign(c, { kind: 'uplink', devs: [A, B] }));
    } else if (!B) {
      const c = kit.stub(A.d, l.a[1], { plugType: 'rj45', color: CAT6, radius: 0.0029, drop: 0.06, back: 0.16, flow: 'duplex', flowOpts: { nDown: 2, nUp: 2 } });
      cables.push(Object.assign(c, { kind: 'wan', devs: [A] }));
    }
  }
  DEV.forEach((dv, i) => { if (!dv.d.anchorNames.includes('power_in')) return; const c = kit.stub(dv.d, 'power_in', { flow: 'train', back: 0.1 + (i % 3) * 0.012, spread: 0.004 * (i - 4) }); cables.push(Object.assign(c, { kind: 'power', dev: dv, devs: [dv] })); });
  const cableObjs = []; cables.forEach((c) => cableObjs.push(c.mesh, ...c._plugs));
  // Cables and plugs fade rather than pop. Made see-through-capable once, now, so fading never recompiles a shader.
  cableObjs.forEach((o) => { o.material.transparent = true; o.material.userData.op0 = o.material.opacity; });
  cables.forEach((c) => { c.xr = 1; c.objs = [c.mesh, ...c._plugs]; });
  let show = 1, lastNow = 0;   // show 0..1: how much of the shelf's cables and overlays show

  /* the lab console's overlays: status frames and metric bars, for the shelf */
  const OV = new THREE.Group(); group.add(OV);
  DEV.forEach((dv) => {
    const bb = new THREE.Box3().setFromObject(dv.d.object, true), size = bb.getSize(V(0, 0, 0)).addScalar(0.006), c = bb.getCenter(V(0, 0, 0)), Lb = Math.min(size.x, size.y, size.z) * 0.32, pts = [];
    dv.bb = bb;
    for (const sx of [-1, 1]) for (const sy of [-1, 1]) for (const sz of [-1, 1]) { const p = V(c.x + sx * size.x / 2, c.y + sy * size.y / 2, c.z + sz * size.z / 2); pts.push(p, p.clone().add(V(-sx * Lb, 0, 0)), p, p.clone().add(V(0, -sy * Lb, 0)), p, p.clone().add(V(0, 0, -sz * Lb))); }
    dv.frame = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(pts), new THREE.LineBasicMaterial({ color: 0x3ddc84, transparent: true, opacity: 0.8 }));
    const barM = new THREE.MeshStandardMaterial({ color: 0, emissive: new THREE.Color(0x3ddc84), transparent: true, opacity: 0.9 }); barM.userData.glow = 0.32;
    dv.bar = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), barM); dv.bar.layers.enable(GLOW_LAYER);
    dv.bar.userData = { x: c.x, y: bb.max.y + 0.004, z: c.z, h: 0 }; dv.bar.scale.set(0.009, 0.001, 0.026);
    dv.track = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), new THREE.MeshBasicMaterial({ color: 0x1a2a3a, transparent: true, opacity: 0.35, depthWrite: false }));
    dv.track.scale.set(0.0144, BAR_H, 0.0325); dv.track.position.set(c.x, bb.max.y + 0.004 + BAR_H / 2, c.z);
    OV.add(dv.frame, dv.bar, dv.track);
    // a lit top edge for the row: lifts the dark chassis off the dark floor when seen from above
    const w = dv.max0.x - dv.min0.x, dd = dv.max0.z - dv.min0.z;
    const gm = new THREE.MeshBasicMaterial({ color: new THREE.Color(0x6f9be0).multiplyScalar(1.15), transparent: true, opacity: 0, blending: THREE.AdditiveBlending, depthWrite: false });
    dv.edge = new THREE.Mesh(new THREE.TubeGeometry(new THREE.CatmullRomCurve3(rrPts(w - 0.002, dd - 0.002, 0.007, dv.max0.y + 0.0006, dv.c0.x, dv.c0.z), true, 'centripetal'), 120, 0.0011, 5, true), gm);
    dv.edge.layers.enable(GLOW_LAYER); dv.edge.renderOrder = 5; dv.d.object.add(dv.edge);
    // setOpacity (X-ray) walks every mesh in the object: give the edge the record it expects; its own fade is dv.edgeO
    dv.edge.userData.base = { opacity: 1, transparent: true, depthWrite: false, castShadow: false };
    dv.edgeO = 0; dv.xr = 1;
  });
  // chassis lift: a touch of self-light so the boxes read from above on a dark floor
  DEV.forEach((dv) => dv.d.object.traverse((o) => { if (o.isMesh && !o.layers.isEnabled(GLOW_LAYER) && o.material.emissive && o !== dv.edge) { o.material.emissive.setHex(0x0a1320); o.material.emissiveIntensity = 1; } }));

  group.scale.setScalar(scale); group.position.copy(at); group.updateMatrixWorld(true);
  // how far below the shelf the cables hang: the ground sits under this at the Hardware altitude
  const hangY = (() => { const b = new THREE.Box3(); DEV.forEach((d) => b.expandByObject(d.d.object)); cables.forEach((c) => c.objs.forEach((o) => b.expandByObject(o))); return b.min.y; })();

  /* the flat row: nodes where the layout says, switches at the front */
  function setRow(rowPos, switchZ) {
    for (const dv of DEV) {
      let x, z;
      if (dv.kind === 'node') { const p = dv.nodeRec && rowPos[dv.nodeRec.id]; x = p ? p.x : (dv.i - (N - 1) / 2) * 7; z = p ? p.z : at.z; }
      else { x = (dv.i - (sws.length - 1) / 2) * 0.19 * scale; z = switchZ; }
      const lx = (x - at.x) / scale, lz = (z - at.z) / scale;
      dv.row = { p: V(lx - dv.c0.x, -dv.min0.y, lz - dv.c0.z), q: new THREE.Quaternion() };
    }
  }

  let alt = 0;
  const anim = new Map(), tq = new THREE.Quaternion();
  function relink() {
    const A = store.cluster;
    for (const dv of DEV) {
      const d = dv.layout, m = d.node || {};
      dv.nodeRec = (A && ((m.ip && A.nodeByIp[m.ip]) || A.nodes.find((x) => x.name === (m.name ?? d.key) || x.short === (m.name ?? d.key)))) || null;
      dv.id = dv.nodeRec ? dv.nodeRec.id : 'dev:' + dv.key; dv.name = dv.nodeRec ? dv.nodeRec.name : d.name || d.key;
      dv.ip = dv.nodeRec?.ip || m.ip || '';
    }
  }
  relink();
  setRow({}, at.z + 6.5);

  function paintShow() {
    const on = show > 0.005;
    cables.forEach((c) => c.objs.forEach((o) => { o.visible = on; o.material.opacity = o.material.userData.op0 * show * c.xr; }));
    OV.visible = on;
    DEV.forEach((dv) => { const k = show * dv.xr ** 1.5; dv.track.material.opacity = 0.35 * k; dv.bar.material.opacity = 0.9 * k; });
  }
  /* X-ray: a device not kept fades to a see-through shell. It also draws after everything solid and after the
     cables (render order), so the kept device's cables and lights show through it instead of being hidden by
     the depth of its shell. */
  const GHOST = { 0: 0.13, 1: 0.24 };
  function ghost(dv, v) {
    dv.d.setOpacity(v);
    const g = v < 0.999;
    dv.d.object.traverse((o) => {
      if (!o.isMesh) return;
      o.userData.ro0 ??= o.renderOrder;
      o.renderOrder = !g ? o.userData.ro0 : o.userData.dropinDepthOnly ? 9 : 10;
      if (alt !== 0 && !o.userData.dropinDepthOnly) o.castShadow = false;      // flat boxes cast no shadow (see setAlt)
    });
  }

  /* LEDs and health, from telemetry at the playhead */
  function leds() {
    for (const dv of DEV) {
      const x = store.at(dv.key), s = store.status(dv.id).s;
      const h = s === 'locate' ? 'locate' : s === 'down' ? 'down' : s === 'bad' ? 'fault' : 'ok';
      if (dv.d.health !== h) dv.d.setHealth(h);
      if (dv.kind === 'node') {
        if (!dv.ledInit) { dv.d.applyPreset('busy'); dv.ledInit = 1; }
        if (x) { dv.d.setLevel('cpu_load', Math.max(10, x.cpu)); dv.d.setState('status_led', x.cpu > 70 ? 'busy' : 'on'); }
      } else {
        if (!dv.ledInit) { dv.d.applyPreset('off'); dv.d.setState('power_led', 'on'); dv.ledInit = 1; }
        if (x) {
          dv.d.setLevel('throughput', x.tput);
          const fast = ['2.5g', '5g', '10g'].includes(modelSpec(dv.model)?.maxPortSpeed);
          for (const [p, v] of Object.entries(x.ports || {})) { const st = v.link === 'off' ? 'off' : v.link === '2.5g' && fast ? '2.5g' : '1g'; dv.d.setState(`port_${p}_link`, st); dv.d.setState(`port_${p}_act`, st === 'off' ? 'off' : 'traffic'); }
        }
      }
    }
  }
  const metric = (dv, mode) => {
    const x = store.at(dv.key);
    if (!x) return { x: 0, txt: '–' };
    if (dv.kind === 'switch') return mode === 'power' ? (x.w != null ? { x: x.w / 60, txt: `${x.w.toFixed(1)} W` } : { x: 0, txt: '–' }) : { x: x.tput / 100, txt: `${Math.round(x.tput)}% tput` };
    if (mode === 'temp') return x.temp != null ? { x: (x.temp - 30) / 60, txt: `${Math.round(x.temp)} °C` } : { x: 0, txt: '–' };
    if (mode === 'net') { const g = (x.rx || 0) + (x.tx || 0); return { x: g / 5, txt: g >= 1 ? `${g.toFixed(2)} Gb/s` : `${Math.round(g * 1000)} Mb/s` }; }
    if (mode === 'power') return x.w != null ? { x: x.w / 60, txt: `${x.w.toFixed(1)} W` } : { x: 0, txt: '–' };
    return { x: (x.cpu || 0) / 100, txt: `${Math.round(x.cpu || 0)}%` };
  };
    return {
    group, devices: DEV, metric, leds, relink, setRow, shelfBox, hangY,
    get alt() { return alt; },
    byId: (id) => DEV.find((d) => d.id === id) ?? null,
    /** The devices cabled to the router (their WAN stubs). */
    wanDevices: () => cables.filter((c) => c.kind === 'wan').flatMap((c) => c.devs),
    /** Lie down (alt ≥ 1) or stand on the shelf (alt 0). */
    setAlt(a, { delay = 0, instant = false } = {}) {
      const was = alt; alt = a;
      if ((was === 0) === (a === 0)) return;
      const now = performance.now();
      if (a !== 0) cables.forEach((c) => c.setFlowVisible(false));
      if (instant) { show = a === 0 ? 1 : 0; paintShow(); }
      // lying flat, a box's shadow is a rectangle under itself: skip the shadow pass for it
      DEV.forEach((dv) => dv.d.object.traverse((o) => { if (o.isMesh) { o.userData.cs0 ??= o.castShadow; o.castShadow = a === 0 && o.userData.cs0; } }));
      DEV.forEach((dv, i) => {
        const from = { p: dv.d.object.position.clone(), q: dv.d.object.quaternion.clone() }, to = a === 0 ? dv.shelf : dv.row;
        const order = a === 0 ? DEV.length - 1 - i : i, lead = a === 0 ? 0 : 0.18;      // lying down waits for the cables to fade
        anim.set(dv, { from, to, t0: instant ? now : now + (delay + lead + order * 0.06) * 1000, d: RM || instant ? 1 : 1100, lift: 0.06 });
      });
    },
    get busy() { return anim.size > 0; },
    update(dt, { mode, sel, hover, flows, heat, keep = null }) {
      const now = performance.now();
      const rdt = Math.min(0.5, (now - (lastNow || now)) / 1000); lastNow = now;     // the real clock: fades finish on time on slow frames
      const xk = Math.min(1, rdt * 7);
      let repaint = false;
      for (const dv of DEV) {
        const goal = keep && !keep.has(dv) ? GHOST[alt === 0 ? 0 : 1] : 1;
        if (dv.xr !== goal) { dv.xr = RM || Math.abs(goal - dv.xr) < 0.004 ? goal : dv.xr + (goal - dv.xr) * xk; ghost(dv, dv.xr); repaint = true; }
      }
      for (const c of cables) {
        const goal = keep && !c.devs.some((d) => keep.has(d)) ? 0.1 : 1;
        if (c.xr !== goal) { c.xr = RM || Math.abs(goal - c.xr) < 0.004 ? goal : c.xr + (goal - c.xr) * xk; repaint = true; }
      }
      if (repaint) paintShow();
      for (const [dv, a] of anim) {
        const k = Math.min(1, Math.max(0, (now - a.t0) / a.d)), e = ease(k), o = dv.d.object;
        o.position.lerpVectors(a.from.p, a.to.p, e); o.position.y += Math.sin(Math.PI * k) * a.lift;
        tq.copy(a.from.q).slerp(a.to.q, e); o.quaternion.copy(tq);
        if (k >= 1) anim.delete(dv);
      }
      const want = alt === 0 && !anim.size ? 1 : 0;
      if (show !== want) { show = RM ? want : Math.max(0, Math.min(1, show + (want ? rdt / 0.45 : -rdt / 0.18))); paintShow(); }
      const flat = alt !== 0;
      DEV.forEach((dv) => {
        const m = dv.edge.material, goal = flat && !anim.has(dv) ? 1 : 0; dv.edgeO += (goal - dv.edgeO) * Math.min(1, dt * 4); m.opacity = dv.edgeO * dv.xr;
        const want = heat && store.metrics ? rampCol(metric(dv, mode).x).multiplyScalar(1.25) : EDGE_BLUE;
        m.color.lerp(want, Math.min(1, dt * 3));
        if (alt === 0 && !anim.size) {
          const mm = metric(dv, mode), s = store.status(dv.id).s, b = dv.bar, u = b.userData;
          u.h += (clamp(mm.x, 0.02, 1) * BAR_H - u.h) * Math.min(1, dt * 6);
          b.scale.y = u.h; b.position.set(u.x, u.y + u.h / 2, u.z); b.material.emissive.copy(rampCol(mm.x));
          dv.frame.visible = !sel || dv === sel || dv === hover;
          dv.frame.material.color.set(s === 'bad' ? 0xff4d5e : s === 'warn' ? 0xffc233 : s === 'down' ? 0x4b576b : s === 'locate' ? 0x4fd8ff : rampCol(mm.x));
          dv.frame.material.opacity = show * (s === 'bad' || s === 'warn' || s === 'locate' ? 0.55 + 0.4 * Math.abs(Math.sin(now / 1000 * (s === 'bad' ? 6 : 3))) : dv === hover ? 0.6 : 0.35);
        }
      });
      if (alt === 0 && !anim.size) {
        const up = store.metrics?.uplink.util ?? 0, on = flows && !RM;
        cables.forEach((c) => {
          const x = c.dev && store.at(c.dev.key), dn = c.dev && store.status(c.dev.id).base === 'down';
          c.setFlowVisible(on && show > 0.9 && c.xr > 0.5 && !dn && (c.kind === 'power' ? mode === 'power' || mode === 'cpu' : mode !== 'power'));
          if (c.kind === 'eth' && x) { c.speed = 0.10 + x.rx / 2.5 * 0.5; c.speedBack = 0.08 + x.tx / 2.5 * 0.5; }
          else if (c.kind === 'uplink' || c.kind === 'wan') { c.speed = 0.12 + up * 0.35; c.speedBack = 0.1 + up * 0.2; }
          else if (c.kind === 'power') c.speed = c.dev.kind === 'node' && x ? 0.15 + x.cpu / 100 * 0.55 : 0.14;
          if (mode === 'net' && c.kind === 'eth' && x) c.setTint(rampCol((x.rx + x.tx) / 5), 0.75); else if (c._tint) c.setTint(null);
          c.setHighlight(sel && c.devs.includes(sel) ? 0x4fd8ff : null);
        });
        kit.update(dt * (store.paused || store.playT != null ? 0 : 1));
      }
      DEV.forEach((dv) => dv.d.update(dt));
    },
    /** World point at the top of a device (node: its top face once flat). */
    top(dv, out = V(0, 0, 0)) { dv.d.object.updateWorldMatrix(true, false); return dv.d.object.localToWorld(out.copy(dv.topLocal)); },
    port(dv, name, out = V(0, 0, 0)) { return dv.d.anchorWorld(name, out); },
    /** The shelf's world box, for labels and the camera. */
    worldBox(dv) { return dv.bb.clone().applyMatrix4(group.matrixWorld); },
    /** The device under a ray: { dv, d } or null. */
    pick(r) {
      const hit = r.intersectObjects(DEV.map((d) => d.d.object), true).find((h) => h.object.visible && !h.object.layers.isEnabled(GLOW_LAYER));
      const dv = hit && findDropIn(hit.object)?.ref;
      return dv ? { dv, d: hit.distance } : null;
    },
  };
}
