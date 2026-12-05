// dropin.js: loader and runtime for "dropin/1" model bundles.
// Requires three.js r160+ as an ES module (import map: "three" and "three/addons/").
//
//   const pc = await loadDropIn('./drop-ins/minipc-1l/manifest.json');
//   scene.add(pc.object);
//   pc.applyPreset('on');            // every LED defaults to off
//   pc.setLevel('cpu_load', 72);
//   // in your render loop:  pc.update(dt);
//   pc.setHealth('fault');           // or 'locate', 'down', 'ok': overlays the LEDs, then restores them
//
// LEDs carry two numbers: their surface color (emissive × intensity, kept ≤ 1 so tone
// mapping leaves the hue alone) and a separate glow amount stored on
// material.userData.glow. Meshes that can glow are put on GLOW_LAYER so a selective
// bloom pass (see dropin-glow.js) can halo only them.
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';

export const SCHEMA = 'dropin/1';
export const RUNTIME_VERSION = '1.6.0';
export const GLOW_LAYER = 11;
const sharedLoader = new GLTFLoader();
const owners = new WeakMap();          // Object3D root -> DropIn

/** Load a bundle from its manifest URL. The model path is resolved relative to the manifest. */
export async function loadDropIn(manifestUrl, { loader = sharedLoader } = {}) {
  const res = await fetch(manifestUrl);
  if (!res.ok) throw new Error(`dropin: could not fetch ${manifestUrl} (HTTP ${res.status})`);
  const manifest = await res.json();
  const modelUrl = new URL(manifest.model, new URL(manifestUrl, document.baseURI)).href;
  const gltf = await loader.loadAsync(modelUrl);
  return new DropIn(gltf.scene, manifest);
}

/** Build from an already-parsed manifest and a .glb ArrayBuffer (uploads, drag-and-drop, embedded data). */
export async function loadDropInFromBuffer(manifest, glbArrayBuffer, { loader = sharedLoader } = {}) {
  const gltf = await loader.parseAsync(glbArrayBuffer, '');
  return new DropIn(gltf.scene, manifest);
}

/** Walk up from any hit Object3D (e.g. a raycast result) to the DropIn that owns it. */
export function findDropIn(object3d) {
  for (let o = object3d; o; o = o.parent) if (owners.has(o)) return owners.get(o);
  return null;
}

const clamp01 = (x) => Math.min(1, Math.max(0, x));
const lerp = (a, b, t) => a + (b - a) * t;

/** Color at t along [[t, [r,g,b]], ...] stops, piecewise-linear. */
function sampleStops(stops, t) {
  if (t <= stops[0][0]) return stops[0][1];
  for (let i = 1; i < stops.length; i++) {
    const [t1, c1] = stops[i];
    if (t <= t1) {
      const [t0, c0] = stops[i - 1];
      const u = (t - t0) / Math.max(1e-9, t1 - t0);
      return [lerp(c0[0], c1[0], u), lerp(c0[1], c1[1], u), lerp(c0[2], c1[2], u)];
    }
  }
  return stops[stops.length - 1][1];
}

/** glow = base + gain·t^power + surge.gain·max(0,(t − surge.from)/(1 − surge.from))² */
function glowCurve(g, t) {
  if (typeof g === 'number') return g * t;
  let v = (g.base ?? 0) + (g.gain ?? 1) * Math.pow(t, g.power ?? 1);
  if (g.surge) {
    const s = Math.max(0, (t - g.surge.from) / Math.max(1e-9, 1 - g.surge.from));
    v += g.surge.gain * s * s;
  }
  return v;
}

export class DropIn {
  constructor(root, manifest) {
    if (manifest.schema !== SCHEMA) throw new Error(`dropin: expected schema ${SCHEMA}, got ${manifest.schema}`);
    this.manifest = manifest;
    this.id = manifest.id;
    this._source = root.clone(true);   // pristine copy for clone()
    this.object = root;
    root.name = manifest.id;
    owners.set(root, this);
    this._parts = {};
    this._anchors = {};
    this._emitters = {};               // light and gauge parts
    this._presses = [];
    this._listeners = {};
    this._time = 0;
    this._opacity = 1;
    this._prepass = null;              // depth-only copies, built on the first fade
    this._health = 'ok';               // see setHealth()
    this.shadowCutoff = 0;             // optional hard cut: below this opacity, cast no shadow at all
    this._shadowMats = null;           // alpha-hashed shadow materials, built on the first fade
    this._bind();
  }

  _bind() {
    const { parts = {}, anchors = {} } = this.manifest;
    // every mesh gets its own material copy, so each instance can fade and light up independently
    this.object.traverse((o) => {
      if (!o.isMesh) return;
      o.castShadow = true;
      o.receiveShadow = true;
      o.material = o.material.clone();
      o.userData.base = { opacity: o.material.opacity, transparent: o.material.transparent, depthWrite: o.material.depthWrite, castShadow: true, color: o.material.color?.clone() };
    });
    for (const [name, def] of Object.entries(parts)) {
      const node = this.object.getObjectByName(def.node);
      if (!node) { console.warn(`dropin ${this.id}: part "${name}" → node "${def.node}" not found`); continue; }
      const layers = [];
      node.traverse((o) => {
        if (!o.isMesh) return;
        o.userData.dropinPart ??= name;          // nested parts (LED inside a button) report the outer part on click
        const mult = def.layers?.[o.name] ?? { intensity: 1, glow: 1 };
        layers.push({ mat: o.material, mi: mult.intensity ?? 1, mg: mult.glow ?? 1 });
        if (def.role === 'light' || def.role === 'gauge') o.layers.enable(GLOW_LAYER);
      });
      this._parts[name] = node;
      if (def.role === 'light' || def.role === 'gauge') {
        const E = { def, layers, role: def.role, state: null, override: null, spec: null, level: def.default ?? def.min ?? 0, color: [0, 0, 0], intensity: 0, glow: 0 };
        this._emitters[name] = E;
        this.setState(name, def.role === 'gauge' ? (def.defaultState ?? 'off') : (def.default ?? 'off'));
      }
      if (def.role === 'button') node.userData.restZ = node.position.z;
    }
    for (const [name, def] of Object.entries(anchors)) {
      const node = def.node ? this.object.getObjectByName(def.node) : null;
      if (!node && !def.position) { console.warn(`dropin ${this.id}: anchor "${name}" has no node "${def.node}" and no position`); continue; }
      this.setAnchor(name, def.position ?? null, def.normal ?? null, node);
    }
  }

  get partNames() { return Object.keys(this._parts); }
  get anchorNames() { return Object.keys(this._anchors); }
  get presetNames() { return Object.keys(this.manifest.presets ?? {}); }
  statesOf(part) {
    const E = this._emitters[part];
    if (E?.role === 'gauge') return ['off', 'on'];
    return Object.keys(this.manifest.parts?.[part]?.states ?? {});
  }

  part(name) { return this._parts[name] ?? null; }
  anchor(name) { return this._anchors[name] ?? null; }

  /**
   * Create or move an anchor at runtime. position/normal are in the object's own space (meters);
   * pass null to keep the current value. The anchor's local +Z points along `normal`.
   * Anchors are children of the object, so they follow it when it moves, rotates or scales.
   */
  setAnchor(name, position = null, normal = null, existing = null) {
    let node = existing ?? this._anchors[name];
    if (!node) {
      node = new THREE.Object3D();
      node.name = `anchor_${name}`;
      this.object.add(node);
    } else if (node.parent !== this.object) {
      // re-home nested glTF anchors under the root so manifest positions are in object space
      this.object.updateMatrixWorld(true);
      this.object.attach(node);
    }
    if (position) node.position.fromArray(position);
    if (normal) {
      const n = new THREE.Vector3().fromArray(normal).normalize();
      node.quaternion.setFromUnitVectors(new THREE.Vector3(0, 0, 1), n);
    }
    this._anchors[name] = node;
    return node;
  }

  /** World-space direction an anchor faces (its +Z), e.g. to plug a cable in straight. */
  anchorWorldNormal(name, target = new THREE.Vector3()) {
    const a = this._anchors[name];
    if (!a) throw new Error(`dropin ${this.id}: no anchor "${name}"`);
    this.object.updateWorldMatrix(true, true);
    return a.getWorldDirection(target);
  }

  /** World-space position of an anchor (cable endpoints, stacking, labels). */
  anchorWorld(name, target = new THREE.Vector3()) {
    const a = this._anchors[name];
    if (!a) throw new Error(`dropin ${this.id}: no anchor "${name}"`);
    this.object.updateWorldMatrix(true, false);
    return a.getWorldPosition(target);
  }

  /** Axis-aligned collider in the object's local space, straight from the manifest. */
  colliderLocal(target = new THREE.Box3()) {
    const { size, center } = this.manifest.collider;
    const half = new THREE.Vector3(...size).multiplyScalar(0.5);
    const c = new THREE.Vector3(...center);
    return target.set(c.clone().sub(half), c.add(half));
  }

  /**
   * Light parts: one of their manifest states (or an alias from the part's "aliases").
   * Gauge parts: "on" or "off". While a health overlay is active (setHealth) the state is
   * remembered and shown again when health returns to "ok".
   */
  setState(part, state) {
    const E = this._emitters[part];
    if (!E) throw new Error(`dropin ${this.id}: "${part}" is not a light or gauge part`);
    if (E.role === 'gauge') {
      if (state !== 'on' && state !== 'off') throw new Error(`dropin ${this.id}: gauge "${part}" accepts "on" or "off"`);
    } else {
      state = E.def.aliases?.[state] ?? state;
      if (!E.def.states?.[state]) throw new Error(`dropin ${this.id}: "${part}" has no state "${state}" (has: ${this.statesOf(part).join(', ')})`);
    }
    E.state = state;
    this._apply(E);
    this._emit('state', { part, state });
    return this;
  }
  /** Show a part's state, or its health override if one is active. */
  _apply(E) {
    const shown = E.override ?? E.state;
    if (E.role === 'gauge') {
      E.spec = null;
      if (shown === 'on') this._computeGauge(E); else { E.color = [0, 0, 0]; E.intensity = 0; E.glow = 0; }
    } else {
      const spec = E.def.states[shown];
      E.spec = spec;
      E.color = spec.emissive ?? [0, 0, 0];
      E.intensity = spec.intensity ?? 1;
      E.glow = spec.glow ?? 0;
    }
    this._paint(E, 1);
  }
  /** The state you set (getState) can differ from what is lit while a health overlay is active. */
  getShownState(part) { const E = this._emitters[part]; return E ? E.override ?? E.state : null; }
  get healthNames() { return ['ok', ...Object.keys(this.manifest.health ?? {}).filter((k) => k !== 'note')]; }
  get health() { return this._health; }

  /**
   * Device-level condition from manifest.health, layered over the normal LED states:
   * "fault" (alarm blink), "locate" (identify blink), "down" (all lights off, body dimmed),
   * or "ok" to clear. Normal setState / setLevel calls keep working underneath.
   */
  setHealth(name = 'ok') {
    const H = this.manifest.health ?? {};
    if (name !== 'ok' && (!H[name] || name === 'note')) throw new Error(`dropin ${this.id}: no health "${name}" (has: ${this.healthNames.join(', ')})`);
    const spec = name === 'ok' ? null : H[name];
    this._health = name;
    for (const [part, E] of Object.entries(this._emitters)) {
      E.override = spec?.lights?.[part] ?? (spec?.allOff ? 'off' : null);
      this._apply(E);
    }
    const dim = spec?.dim ?? 1;
    this._meshes().forEach((o) => {
      const base = o.userData.base?.color;
      if (base && !o.layers.isEnabled(GLOW_LAYER)) o.material.color.copy(base).multiplyScalar(dim);   // lights handled above
    });
    this._emit('health', { health: name });
    return this;
  }
  getState(part) { return this._emitters[part]?.state ?? null; }

  /** Gauge parts: set a value in the manifest range. Turns the gauge on. */
  setLevel(part, value) {
    const E = this._emitters[part];
    if (E?.role !== 'gauge') throw new Error(`dropin ${this.id}: "${part}" is not a gauge part`);
    const { min = 0, max = 1 } = E.def;
    E.level = Math.min(max, Math.max(min, Number(value)));
    E.state = 'on';
    this._apply(E);
    this._emit('level', { part, level: E.level });
    return this;
  }
  getLevel(part) { return this._emitters[part]?.level ?? null; }
  rangeOf(part) { const d = this._emitters[part]?.def; return d?.role === 'gauge' ? { min: d.min, max: d.max, unit: d.unit ?? '' } : null; }

  /** Set several parts at once from manifest.presets (e.g. "off", "on", "busy"). */
  applyPreset(name) {
    const p = this.manifest.presets?.[name];
    if (!p) throw new Error(`dropin ${this.id}: no preset "${name}" (has: ${this.presetNames.join(', ')})`);
    for (const [part, state] of Object.entries(p)) if (this._emitters[part]) this.setState(part, state);
    this._emit('preset', { preset: name });
    return this;
  }

  _computeGauge(E) {
    const { min = 0, max = 1, ramp } = E.def;
    const t = clamp01((E.level - min) / Math.max(1e-9, max - min));
    E.color = sampleStops(ramp.stops, t);
    const [i0, i1] = ramp.intensity ?? [1, 1];
    E.intensity = lerp(i0, i1, t);
    E.glow = glowCurve(ramp.glow ?? 0, t);
  }

  _paint(E, k) {
    const [r, g, b] = E.color;
    const f = k * this._opacity;                 // LEDs fade with the object
    for (const L of E.layers) {
      L.mat.emissive.setRGB(r, g, b);
      L.mat.emissiveIntensity = E.intensity * L.mi * f;
      L.mat.userData.glow = E.glow * L.mg * f;
    }
  }

  /**
   * Fade the whole object, 0 (gone) to 1 (as modeled). Parts that are already see-through
   * (lenses, the power ring) keep their relative clarity; opaque parts keep writing depth, so
   * the object fades as a solid shell without showing its insides. LED color and glow fade too.
   */
  setOpacity(value) {
    const v = clamp01(Number(value));
    this._opacity = v;
    this.object.visible = v > 0.001;
    if (v < 1 && !this._prepass) this._buildPrepass();
    if (v < 1 && !this._shadowMats) {
      // Shadow maps are all-or-nothing per fragment, so fade by coverage: alpha hashing keeps about
      // `opacity` of the fragments, and the soft shadow filter averages that into a lighter shadow.
      this._shadowMats = {
        depth: new THREE.MeshDepthMaterial({ depthPacking: THREE.RGBADepthPacking, alphaHash: true }),
        distance: new THREE.MeshDistanceMaterial({ alphaHash: true }),
      };
    }
    if (this._shadowMats) { this._shadowMats.depth.opacity = v; this._shadowMats.distance.opacity = v; }
    if (this._prepass) this._prepass.meshes.forEach((d) => { d.visible = v < 1; });
    // Stacked surfaces each keep their own share of shadow fragments, so several layers would
    // darken the shadow far beyond the opacity. While faded, only the manifest's single closed
    // shell (fade.shadowCasters) casts, so the light crosses one surface and density ≈ opacity.
    const casters = this.manifest.fade?.shadowCasters;
    this._meshes().forEach((o) => {
      const m = o.material, base = o.userData.base;
      const caster = v >= 1 || !casters || casters.includes(o.name);
      const transparent = base.transparent || v < 1;
      if (m.transparent !== transparent) { m.transparent = transparent; m.needsUpdate = true; }
      m.opacity = base.opacity * v;
      m.depthWrite = base.depthWrite;
      o.castShadow = base.castShadow && caster && v > 0.001 && v >= this.shadowCutoff;
      o.customDepthMaterial = v < 1 ? this._shadowMats.depth : undefined;
      o.customDistanceMaterial = v < 1 ? this._shadowMats.distance : undefined;
    });
    for (const E of Object.values(this._emitters)) this._paint(E, 1);
    this._emit('opacity', { opacity: v });
    return this;
  }
  getOpacity() { return this._opacity; }

  /** The object's own meshes (not the depth-only helpers). */
  _meshes() {
    const out = [];
    this.object.traverse((o) => { if (o.isMesh && !o.userData.dropinDepthOnly) out.push(o); });
    return out;
  }

  /**
   * Depth-only twins of every opaque mesh. They draw just before the faded object (renderOrder -1
   * inside the transparent pass, so after the rest of the scene) and record only the nearest
   * surface. The object then blends only that surface, so its far walls and insides never show.
   */
  _buildPrepass() {
    const mat = new THREE.MeshBasicMaterial({ colorWrite: false, depthWrite: true, transparent: true });
    const meshes = [];
    for (const o of this._meshes()) {
      if (o.userData.base.transparent) continue;   // glass (lenses, rings) must not hide what is behind it
      const d = new THREE.Mesh(o.geometry, mat);
      d.userData.dropinDepthOnly = true;
      d.renderOrder = -1;
      d.raycast = () => {};
      o.add(d);
      meshes.push(d);
    }
    this._prepass = { mat, meshes };
  }

  /** Trigger a button part: plays a short press and emits its manifest event (default "press"). */
  press(part) {
    const node = this._parts[part];
    const def = this.manifest.parts?.[part];
    if (!node || def?.role !== 'button') return false;
    this._presses.push({ node, t: 0 });
    this._emit(def.event ?? 'press', { part });
    return true;
  }

  /** Raycast this instance. Returns { part, point, distance } or null; part is null for non-interactive surfaces. */
  pick(raycaster) {
    const hit = raycaster.intersectObject(this.object, true)[0];
    return hit ? { part: hit.object.userData.dropinPart ?? null, point: hit.point, distance: hit.distance } : null;
  }

  on(event, fn) { (this._listeners[event] ??= new Set()).add(fn); return () => this._listeners[event].delete(fn); }
  _emit(event, detail) { this._listeners[event]?.forEach((fn) => fn({ ...detail, dropin: this })); }

  /** Advance blink/pulse animations and button presses. Call once per frame with seconds elapsed. */
  update(dt) {
    this._time += dt;
    const t = this._time;
    for (const E of Object.values(this._emitters)) {
      const s = E.spec;
      if (!s || (!s.blinkHz && !s.pulseHz)) continue;
      const k = s.blinkHz
        ? (Math.floor(t * s.blinkHz * 2) % 2 === 0 ? 1 : 0.03)
        : 0.12 + 0.88 * (0.5 + 0.5 * Math.sin(t * s.pulseHz * Math.PI * 2));
      this._paint(E, k);
    }
    this._presses = this._presses.filter((p) => {
      p.t += dt;
      const depth = 0.0007 * Math.sin(Math.min(1, p.t / 0.18) * Math.PI);
      p.node.position.z = p.node.userData.restZ - depth;
      return p.t < 0.18;
    });
  }

  /** New independent instance sharing geometry with this one (starts fully opaque). */
  clone() { return new DropIn(this._source.clone(true), this.manifest); }

  /** Release the per-instance materials. Geometry is shared with clones and left alone. */
  dispose() {
    this._meshes().forEach((o) => o.material.dispose());
    this._prepass?.mat.dispose();
    this._shadowMats?.depth.dispose();
    this._shadowMats?.distance.dispose();
    this.object.removeFromParent();
    owners.delete(this.object);
  }
}
