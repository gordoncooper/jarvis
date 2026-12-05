// gfx/arcs.js: every path of light in one draw call.
//
// Each arc is one instance of a ribbon strip; the vertex shader bends it into a lifted curve between its
// two ends, faces it to the camera and sways it a little; the fragment shader runs pulses of light from
// start to end. The CPU only touches an arc when its ends move or its emphasis changes.
//
//   const arcs = createArcs(parent);
//   arcs.set([{ key, a, b, color, width, lit, speed }])   a, b: Vector3; lit: 0.35 dim · 1 normal · 2 highlight
//   arcs.ends((arc) => [a, b])     re-read every arc's ends (while things move)
//   arcs.lit((arc) => v)           re-read every arc's emphasis
//   arcs.pick(event, camera, rect) → { arc, d, px } nearest within a few pixels
// Each arc behaves like a cable with some weight: it is born slack and snaps taut with an overshoot, and when
// its ends move its middle lags behind and swings back (a damped spring per arc, stepped only while it moves).
import * as THREE from 'three';
import { GLOW_LAYER } from '../core/glow.js';

const SEG = 28;
const RM = matchMedia('(prefers-reduced-motion: reduce)').matches;
const VS = `
attribute float aT; attribute float aSide;
attribute vec3 aA; attribute vec3 aB; attribute vec3 aCol; attribute vec4 aP; attribute vec4 aQ; attribute vec3 aW;
uniform float uTime, uSway;
varying float vT, vSide; varying vec3 vCol; varying vec4 vP, vQ;
void main(){
  float d = distance(aA, aB);
  float lift = aP.y > 0. ? aP.y : min(8., .8 + d * .15);
  vec3 c = (aA + aB) * .5 + vec3(0., lift * 2., 0.) + aW * 2.;   // aW: how far the middle is from rest
  float t = aT;
  vec3 p = mix(mix(aA, c, t), mix(c, aB, t), t);
  vec3 tg = normalize(mix(c - aA, aB - c, t) + vec3(1e-5));
  float sw = sin(uTime * .8 + t * 5. + aQ.x * 6.2832) * .14 * sin(3.14159 * t) * uSway * min(1., d / 12.);
  p.x += sw; p.z += sw * .6;
  vec3 side = normalize(cross(tg, normalize(cameraPosition - p)) + vec3(1e-6));
  p += side * aSide * aP.x * (aP.z > 1.5 ? 2.2 : aP.z > .9 ? 1. : .8);
  vT = t; vSide = aSide; vCol = aCol; vP = aP; vQ = aQ;
  gl_Position = projectionMatrix * viewMatrix * vec4(p, 1.);
}`;
const FS = `
uniform float uTime, uFade;
varying float vT, vSide; varying vec3 vCol; varying vec4 vP, vQ;
void main(){
  float grow = clamp((uTime - vQ.y) / .55, 0., 1.);
  if (vT > grow * grow * (3. - 2. * grow)) discard;
  float edge = 1. - smoothstep(.1, 1., abs(vSide));
  float len = max(vQ.z, 1.), n = max(1., floor(len / 6.));
  float x = fract(vT * n - uTime * vP.w * 3.2 / len * n + vQ.x);
  float pulse = pow(x, 16.) * 1.6 + pow(x, 4.) * .25;
  float lit = vP.z;
  float a = edge * (.2 + pulse) * lit * uFade;
  if (vQ.w > .5) a *= .3 + .7 * smoothstep(-.2, .2, sin(uTime * 5.2));      // broken: an alarm blink, so it never reads as a risk color
  gl_FragColor = vec4(vCol, a);
}`;

export function createArcs(parent) {
  // the strip every arc is drawn from: SEG+1 pairs of vertices along t, one on each side
  const t = [], sd = [], idx = [];
  for (let i = 0; i <= SEG; i++) { t.push(i / SEG, i / SEG); sd.push(-1, 1); }
  for (let i = 0; i < SEG; i++) { const a = i * 2; idx.push(a, a + 1, a + 2, a + 1, a + 3, a + 2); }
  const strip = { position: new THREE.Float32BufferAttribute(new Float32Array((SEG + 1) * 2 * 3), 3), aT: new THREE.Float32BufferAttribute(t, 1), aSide: new THREE.Float32BufferAttribute(sd, 1) };
  const index = new THREE.Uint16BufferAttribute(idx, 1);
  const mat = new THREE.ShaderMaterial({
    vertexShader: VS, fragmentShader: FS, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, side: THREE.DoubleSide,
    uniforms: { uTime: { value: 0 }, uFade: { value: 1 }, uSway: { value: 1 } },
  });
  const mesh = new THREE.Mesh(new THREE.InstancedBufferGeometry(), mat);
  mesh.frustumCulled = false; mesh.renderOrder = 6; mesh.layers.enable(GLOW_LAYER);
  parent.add(mesh);
  let cap = 0, list = [], A, B, C, P, Q, Wt;
  const K = 55, DAMP = 5.2, moving = new Set();     // the spring: about 1.2 swings a second, settling in two or three
  const col = new THREE.Color();
  /**
   * Room for n arcs. A bigger buffer gets a new geometry: three.js fixes a geometry's largest instance
   * count the first time it draws it, so growing the old one in place would leave the extra arcs undrawn.
   */
  function grow(n) {
    if (n <= cap) return;
    cap = Math.max(64, n * 1.5 | 0);
    const mk = (k) => new THREE.InstancedBufferAttribute(new Float32Array(cap * k), k).setUsage(THREE.DynamicDrawUsage);
    A = mk(3); B = mk(3); C = mk(3); P = mk(4); Q = mk(4); Wt = mk(3);
    const g = new THREE.InstancedBufferGeometry();
    Object.entries(strip).forEach(([k, v]) => g.setAttribute(k, v));
    g.setIndex(index);
    Object.entries({ aA: A, aB: B, aCol: C, aP: P, aQ: Q, aW: Wt }).forEach(([k, v]) => g.setAttribute(k, v));
    g.instanceCount = 0;
    const old = mesh.geometry; mesh.geometry = g; old.dispose();
  }
  grow(64);
  const now = () => performance.now() / 1000;
  return {
    mesh, material: mat,
    get list() { return list; },
    /** Replace the arcs. Arcs whose key was already drawn keep their place (no grow-in); new ones grow in. */
    set(next, { stagger = 0.012 } = {}) {
      const old = new Map(list.map((a) => [a.key, a]));
      grow(next.length);
      moving.clear();
      let fresh = 0;
      next.forEach((a, i) => {
        const o = old.get(a.key);
        a.born = RM ? -1e3 : o ? o.born : now() + Math.min(fresh++ * stagger, 0.6);
        a.phase = o ? o.phase : Math.random();
        a.i = i;
        if (o) { a.w = o.w; a.v = o.v; }
        else {   // a new cable arrives slack, a little to one side, and springs taut
          const d = a.a.distanceTo(a.b), lift = a.lift || Math.min(8, 0.8 + d * 0.15), side = new THREE.Vector3(a.b.z - a.a.z, 0, a.a.x - a.b.x).normalize();
          a.w = RM ? new THREE.Vector3() : new THREE.Vector3(0, -lift * 0.55, 0).addScaledVector(side, (Math.random() - 0.5) * Math.min(3, d * 0.08));
          a.v = new THREE.Vector3();
        }
        if (a.w.lengthSq() > 1e-6 || a.v.lengthSq() > 1e-6) moving.add(a);
        A.setXYZ(i, a.a.x, a.a.y, a.a.z); B.setXYZ(i, a.b.x, a.b.y, a.b.z);
        col.set(a.color).multiplyScalar(a.gain ?? 1.6); C.setXYZ(i, col.r, col.g, col.b);
        P.setXYZW(i, a.width ?? 0.05, a.lift ?? 0, a.lit ?? 1, a.speed ?? 1);
        Q.setXYZW(i, a.phase, a.born, a.a.distanceTo(a.b) * 1.25, a.bad ? 1 : 0);   // w: broken, so it blinks
        Wt.setXYZ(i, a.w.x, a.w.y, a.w.z);
      });
      list = next; mesh.geometry.instanceCount = next.length;
      [A, B, C, P, Q, Wt].forEach((x) => (x.needsUpdate = true));
    },
    /** Re-read every arc's ends. A cable whose ends moved keeps its middle where it was for a moment (it has weight). */
    ends(fn) {
      const m0 = new THREE.Vector3(), m1 = new THREE.Vector3();
      list.forEach((a, i) => {
        const [p, q] = fn(a);
        if (!RM) {
          m0.addVectors(a.a, a.b).multiplyScalar(0.5); m1.addVectors(p, q).multiplyScalar(0.5);
          const dm = m1.sub(m0);
          if (dm.lengthSq() > 1e-8) { a.w.addScaledVector(dm, -0.8); moving.add(a); }
        }
        a.a.copy(p); a.b.copy(q); A.setXYZ(i, p.x, p.y, p.z); B.setXYZ(i, q.x, q.y, q.z); Q.setZ(i, p.distanceTo(q) * 1.25);
      });
      A.needsUpdate = B.needsUpdate = Q.needsUpdate = true;
    },
    lit(fn) { list.forEach((a, i) => { a.lit = fn(a); P.setZ(i, a.lit); }); P.needsUpdate = true; },
    /** Change pulse speeds without the pulses jumping: shift each arc's phase so the pulse stays where it is now. */
    speed(fn) {
      const T = mat.uniforms.uTime.value;
      list.forEach((a, i) => {
        const w = fn(a), w0 = a.speed ?? 1;
        if (Math.abs(w - w0) < 1e-3) return;
        const len = Math.max(Q.getZ(i), 1), n = Math.max(1, Math.floor(len / 6));
        a.phase = (((a.phase + T * (w - w0) * 3.2 / len * n) % 1) + 1) % 1; a.speed = w;
        P.setW(i, w); Q.setX(i, a.phase);
      });
      P.needsUpdate = Q.needsUpdate = true;
    },
    /** Every frame: the clock for the pulses, and the springs of the cables still swinging. */
    update(time, dt = 0.016) {
      mat.uniforms.uTime.value = time;
      if (!moving.size) return;
      const h = Math.min(dt, 0.033), n = h > 0.017 ? 2 : 1, s = h / n;
      for (const a of moving) {
        for (let k = 0; k < n; k++) {      // semi-implicit Euler, stable at these rates
          a.v.x += (-K * a.w.x - DAMP * a.v.x) * s; a.v.y += (-K * a.w.y - DAMP * a.v.y) * s; a.v.z += (-K * a.w.z - DAMP * a.v.z) * s;
          a.w.addScaledVector(a.v, s);
        }
        const L = Math.max(1, a.w.length()); if (L > 12) a.w.multiplyScalar(12 / L);     // never a wild fling
        if (a.w.lengthSq() < 1e-6 && a.v.lengthSq() < 1e-6) { a.w.set(0, 0, 0); a.v.set(0, 0, 0); moving.delete(a); }
        Wt.setXYZ(a.i, a.w.x, a.w.y, a.w.z);
      }
      Wt.needsUpdate = true;
    },
    /** Points along an arc (no sway), for picking, flying to it and placing its label. */
    point(a, tt, out = new THREE.Vector3()) {
      const d = a.a.distanceTo(a.b), lift = a.lift || Math.min(8, 0.8 + d * 0.15);
      const w = a.w || { x: 0, y: 0, z: 0 }, cx = (a.a.x + a.b.x) / 2 + w.x * 2, cy = (a.a.y + a.b.y) / 2 + lift * 2 + w.y * 2, cz = (a.a.z + a.b.z) / 2 + w.z * 2, u = 1 - tt;
      return out.set(u * u * a.a.x + 2 * u * tt * cx + tt * tt * a.b.x, u * u * a.a.y + 2 * u * tt * cy + tt * tt * a.b.y, u * u * a.a.z + 2 * u * tt * cz + tt * tt * a.b.z);
    },
    pick(e, camera, rect, maxPx = e.pointerType === 'touch' ? 14 : 7) {
      const mx = e.clientX - rect.left, my = e.clientY - rect.top, v = new THREE.Vector3(), w = new THREE.Vector3();
      let best = null, bd = maxPx;
      for (const a of list) {
        if (a.lit < 0.5) continue;
        let px = 0, py = 0, ok = false;
        for (let i = 0; i <= 16; i++) {
          this.point(a, i / 16, v); w.copy(v); v.project(camera);
          const x = (v.x + 1) / 2 * rect.width, y = (1 - v.y) / 2 * rect.height, vis = v.z < 1 && v.z > -1;
          if (ok && vis) {
            const dx = x - px, dy = y - py, l2 = dx * dx + dy * dy;
            let k = l2 ? ((mx - px) * dx + (my - py) * dy) / l2 : 0; k = Math.max(0, Math.min(1, k));
            const d = Math.hypot(px + k * dx - mx, py + k * dy - my);
            if (d < bd) { bd = d; best = { arc: a, d: w.distanceTo(camera.position), px: d }; }
          }
          px = x; py = y; ok = vis;
        }
      }
      return best;
    },
  };
}
