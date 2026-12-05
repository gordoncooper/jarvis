// gfx/stage.js: one renderer, one scene, one camera for the whole world.
//
// The canvas fills its host element and the panels float over it, so the stage keeps the picture centered
// in the space the panels leave (camera.setViewOffset), not in the element. It owns the lights (the lab
// console's), the bloom pipeline, the orbit rig, pointer input and the frame loop with its quality ladder.
// It follows the element's size (ResizeObserver), not the window's.
//
//   const st = createStage(el, { onFrame(dt, T), onPick(e), onHover(e), onDouble(e), pixelRatio })
//   st.insets({ l, r, t, b })        pixels the panels cover on each side
//   st.shadowAround(center, radius)   where the key light's shadows should be sharp
//   st.setFx(on), st.Q                 effects switch and quality level
//   st.dispose()                       stops the loop and frees the GPU context, its buffers and the canvas
import * as THREE from 'three';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';
import { createPost } from '../core/glow.js';
import { createOrbit } from '../core/orbit.js';

const RM = matchMedia('(prefers-reduced-motion: reduce)').matches;
const LIFT = 0.03;       // how far above the middle of the free space the pivot sits, as a share of its height

export function createStage(el, { onFrame, onPick, onHover, onDouble, pixelRatio = 0 }) {
  const PRQ = +pixelRatio || 0;        // a fixed render scale (tests), or 0 for the device's
  const renderer = new THREE.WebGLRenderer({ antialias: false, powerPreference: 'high-performance' });
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1;
  const canvas = renderer.domElement;
  canvas.className = 'cv';
  el.prepend(canvas);

  const scene = new THREE.Scene();
  {
    const c = document.createElement('canvas'); c.width = c.height = 512;
    const g = c.getContext('2d'), r = g.createRadialGradient(256, 230, 10, 256, 256, 380);
    r.addColorStop(0, '#101a28'); r.addColorStop(0.55, '#080c13'); r.addColorStop(1, '#04060a');
    g.fillStyle = r; g.fillRect(0, 0, 512, 512);
    scene.background = new THREE.CanvasTexture(c); scene.background.colorSpace = THREE.SRGBColorSpace;
    const pm = new THREE.PMREMGenerator(renderer);
    scene.environment = pm.fromScene(new RoomEnvironment(), 0.04).texture; pm.dispose();
  }
  scene.fog = new THREE.FogExp2(0x05080d, 0.0042);
  const camera = new THREE.PerspectiveCamera(36, 1, 0.05, 1400);
  const orbit = createOrbit(camera, canvas, { min: 2, max: 230 });
  orbit.controls.enabled = true;

  /* the lab console's lighting: cool key front-left, blue fill right, cyan and violet rims behind */
  const hemi = new THREE.HemisphereLight(0x9fb4d6, 0x0a0c10, 0.5);
  const key = new THREE.DirectionalLight(0xf3f6ff, 2.1);
  key.castShadow = true; key.shadow.mapSize.set(2048, 2048);
  const KEY_DIR = new THREE.Vector3(-0.55, 1, 0.85).normalize();
  const fill = new THREE.DirectionalLight(0x8fb0ff, 0.4); fill.position.set(1, 0.3, 0.5);
  const rimA = new THREE.DirectionalLight(0x3fd2ff, 1.4); rimA.position.set(0.9, 0.6, -1);
  const rimB = new THREE.DirectionalLight(0xb06bff, 1.0); rimB.position.set(-1, 0.4, -0.8);
  scene.add(hemi, key, key.target, fill, rimA, rimB);

  const post = createPost(renderer);
  post.setView(scene, camera);

  const ins = { l: 0, r: 0, t: 0, b: 0 }, goal = { l: 0, r: 0, t: 0, b: 0 };
  const Q = { level: 0, adapt: !navigator.webdriver, fx: true };
  const prFor = () => { const d = Math.min(devicePixelRatio || 1, 2); return PRQ || (Q.level >= 3 ? 1 : Q.level >= 1 ? Math.min(d, 1.5) : d); };
  function resize() {
    const w = Math.max(1, el.clientWidth), h = Math.max(1, el.clientHeight), pr = prFor();
    renderer.setPixelRatio(pr); renderer.setSize(w, h, false); post.setSize(w, h, pr);
    camera.aspect = w / h;
    // center the picture in the space the panels leave, a touch above the middle: with the timeline along the
    // bottom, the true middle reads as low
    camera.setViewOffset(w, h, Math.round((ins.r - ins.l) / 2), Math.round((ins.b - ins.t) / 2 + LIFT * Math.max(0, h - ins.t - ins.b)), w, h);
    camera.updateProjectionMatrix();
  }
  const ro = new ResizeObserver(resize);
  ro.observe(el);
  resize();

  /* pointer: click to select, hover to point, wheel to zoom */
  let down = null, hov = null;
  canvas.addEventListener('pointerdown', (e) => { down = [e.clientX, e.clientY]; orbit.cancel(); });
  canvas.addEventListener('pointerup', (e) => { if (down && Math.hypot(e.clientX - down[0], e.clientY - down[1]) <= 5) onPick(e); down = null; });
  canvas.addEventListener('pointermove', (e) => { hov = e; });
  canvas.addEventListener('dblclick', (e) => onDouble?.(e));
  canvas.addEventListener('pointerleave', () => { hov = null; onHover(null); });
  el.addEventListener('wheel', (e) => {
    if (!(e.target === canvas || e.target.closest('.labels'))) return;
    e.preventDefault(); e.stopPropagation();
    orbit.wheel(e, canvas.getBoundingClientRect());
  }, { capture: true, passive: false });

  let last = performance.now(), perf = { n: 0, s: 0 }, busyUntil = 0;
  renderer.setAnimationLoop((now) => {
    const dt = Math.min(0.05, Math.max(0, (now - last) / 1000)); last = now;
    if (hov) { onHover(hov); hov = null; }
    if (ins.l !== goal.l || ins.r !== goal.r || ins.t !== goal.t || ins.b !== goal.b) {
      const k = RM ? 1 : Math.min(1, dt * 7);
      for (const s of ['l', 'r', 't', 'b']) { ins[s] += (goal[s] - ins[s]) * k; if (Math.abs(goal[s] - ins[s]) < 0.5) ins[s] = goal[s]; }
      resize();
    }
    orbit.update(dt);
    onFrame(dt, RM ? 0 : now / 1000);
    post.render();
    // A slow device steps down one rung at a time and never back up (that would oscillate).
    // Not while the world is moving between altitudes: that is a burst, not the steady cost.
    if (Q.adapt && Q.fx && !document.hidden && now > busyUntil) {
      perf.n++; perf.s += dt;
      if (perf.n >= 90) {
        const avg = perf.s / perf.n; perf = { n: 0, s: 0 };
        if (avg > 0.042 && Q.level < 5) {
          Q.level++;
          if (Q.level >= 4) post.enabled = false;
          if (Q.level >= 5) renderer.shadowMap.enabled = false;
          resize(); S.onQuality?.(Q.level);
        }
      }
    } else perf = { n: 0, s: 0 };
  });

  const S = {
    THREE, renderer, canvas, scene, camera, orbit, post, Q,
    /** Pixels covered by floating panels: { l, r, t, b }. */
    insets(o, { instant = false } = {}) { Object.assign(goal, o); if (instant) { Object.assign(ins, goal); resize(); } },
    get inset() { return { ...goal }; },
    /** Sharp shadows in a sphere of radius r around c. */
    shadowAround(c, r) {
      key.target.position.copy(c); key.position.copy(c).addScaledVector(KEY_DIR, r * 3);
      Object.assign(key.shadow.camera, { left: -r, right: r, top: r, bottom: -r, near: r * 0.5, far: r * 6 });
      key.shadow.bias = -0.0004; key.shadow.normalBias = r * 0.004;
      key.shadow.camera.updateProjectionMatrix();
    },
    /**
     * How far from target t, looking back along dir, the camera must be for every point in pts to show in
     * the space the panels leave (with a margin). Binary search on the real projection, view offset included.
     */
    fit(pts, t, dir, { margin = 0.06, min = 2, max = 500 } = {}) {
      const W = Math.max(1, el.clientWidth), H = Math.max(1, el.clientHeight);
      const xL = 2 * goal.l / W - 1 + margin, xR = 1 - 2 * goal.r / W - margin, yB = -1 + 2 * goal.b / H + margin, yT = 1 - 2 * goal.t / H - margin;
      const keep = { ...ins }; Object.assign(ins, goal); resize();
      const p0 = camera.position.clone(), q0 = camera.quaternion.clone(), v = new THREE.Vector3();
      const ok = (d) => {
        camera.position.copy(t).addScaledVector(dir, d); camera.lookAt(t); camera.updateMatrixWorld(true);
        return pts.every((p) => { v.copy(p).project(camera); return v.z < 1 && v.x >= xL && v.x <= xR && v.y >= yB && v.y <= yT; });
      };
      let lo = min, hi = max;
      if (!ok(hi)) lo = hi;
      else for (let i = 0; i < 22; i++) { const m = (lo + hi) / 2; ok(m) ? (hi = m) : (lo = m); }
      camera.position.copy(p0); camera.quaternion.copy(q0); camera.updateMatrixWorld(true);
      Object.assign(ins, keep); resize();
      return hi;
    },
    /** Pause the quality ladder for ms (transitions). */
    hold(ms) { busyUntil = performance.now() + ms; },
    setFx(on) { Q.fx = on; post.enabled = on && Q.level < 4; renderer.shadowMap.enabled = on && Q.level < 5; if (!on) Q.adapt = false; },
    ray(e, out = new THREE.Raycaster()) {
      const r = canvas.getBoundingClientRect();
      out.setFromCamera(new THREE.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1), camera);
      return out;
    },
    resize,
    /** Stop drawing and free the GPU: the canvas leaves the page. */
    dispose() {
      renderer.setAnimationLoop(null); ro.disconnect(); orbit.dispose?.(); post.dispose?.();
      scene.traverse((o) => { o.geometry?.dispose?.(); for (const m of [].concat(o.material || [])) { for (const v of Object.values(m)) if (v?.isTexture) v.dispose(); m.dispose?.(); } });
      renderer.dispose(); renderer.forceContextLoss(); canvas.remove();
    },
  };
  return S;
}
