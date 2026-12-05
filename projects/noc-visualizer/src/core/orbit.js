// core/orbit.js: the camera rig. OrbitControls for drag and pinch, plus:
//   - an eased, delta-scaled wheel zoom (three r160's own wheel zoom jumps on smooth wheels): in toward
//     whatever is under the cursor (rig.pickPoint(raycaster) can name that point; a ground plane otherwise),
//     out straight back from the pivot, so zooming out never flings the pivot away across the world;
//   - panning that grabs: the point under the pointer when the drag starts stays under the pointer, moving
//     along the ground (or, where there is no ground, in the plane facing the camera: rig.groundPan);
//   - a pivot that sits on what is in the middle of the view: after a zoom or a pan it moves along the line of
//     sight onto the surface there (nothing on screen moves), so turning works around what you are looking at,
//     not a point left hanging in the air by a zoom toward the pointer. Turning alone never moves it: drag after
//     drag turns around the same point;
//   - a pivot that stays inside the world (rig.bounds, a Box3): zooms aim inside it, the pivot settles only
//     inside it, and anything that still strays is eased back, never snapped, so the view cannot jump;
//   - eased camera flights, which may start after a delay. A flight is never clamped by the distance and angle
//     limits (rig.limits): they take hold when it lands, so flying between altitudes with different limits is
//     one smooth move, not a snap to the new limit followed by the flight.
// Mouse: left drag turns, right or middle drag (or Shift + left) pans, the wheel zooms. Touch: OrbitControls' own.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

const RM = matchMedia('(prefers-reduced-motion: reduce)').matches;
const ease = (k) => (k < 0.5 ? 4 * k * k * k : 1 - Math.pow(-2 * k + 2, 3) / 2);

export function createOrbit(camera, dom, { min = 1, max = 100, maxPolar = Math.PI, rate = 0.00105, toCursor = true } = {}) {
  const controls = new OrbitControls(camera, dom);
  Object.assign(controls, { enableDamping: true, dampingFactor: 0.12, minDistance: min, maxDistance: max, maxPolarAngle: maxPolar, rotateSpeed: 0.7, panSpeed: 1 });   // the wheel never reaches OrbitControls (the stage keeps it); pinch still does
  controls.mouseButtons = { LEFT: THREE.MOUSE.ROTATE, MIDDLE: THREE.MOUSE.PAN, RIGHT: THREE.MOUSE.PAN };
  controls.enabled = false;
  const ray = new THREE.Raycaster(), ndc = new THREE.Vector2(), plane = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0), P = new THREE.Vector3();
  const zoom = { to: null, at: new THREE.Vector3() };
  const clampV = new THREE.Vector3(), fwd = new THREE.Vector3(), Q = new THREE.Vector3(), hplane = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0);
  let fly = null;
  const lim = { min, max, polar: maxPolar };
  /** Put the limits back after a flight, widened to wherever the camera is now, so taking hold never moves it. */
  function holdLimits() {
    const off = camera.position.clone().sub(controls.target), r = off.length(), pol = r > 1e-6 ? Math.acos(Math.max(-1, Math.min(1, off.y / r))) : 0;
    Object.assign(controls, { minDistance: Math.min(lim.min, r), maxDistance: Math.max(lim.max, r), maxPolarAngle: Math.max(lim.polar, pol) });
  }
  const endFly = () => { if (fly) { fly = null; holdLimits(); } };
  /** Move the pivot along the line of sight onto whatever is in the middle of the view. The view does not change. */
  function reground() {
    if (fly) return;
    camera.getWorldDirection(fwd);
    ray.ray.set(camera.position, fwd);
    let hit = rig.pickPoint?.(ray) ?? null;
    if (!hit && !controls.screenSpacePanning) {          // nothing there: the pivot's own height, if the line of sight reaches it
      hplane.constant = -controls.target.y;
      if (ray.ray.intersectPlane(hplane, Q)) hit = Q;
    }
    if (!hit) return;
    let d = hit.distanceTo(camera.position);
    // only where the line of sight runs through the world: a far floor behind everything is no pivot
    if (rig.bounds) {
      const b = rig.bounds, o = camera.position;
      let t0 = 0, t1 = Infinity;
      for (const k of ['x', 'y', 'z']) {
        if (Math.abs(fwd[k]) < 1e-9) { if (o[k] < b.min[k] || o[k] > b.max[k]) return; continue; }
        let a = (b.min[k] - o[k]) / fwd[k], c = (b.max[k] - o[k]) / fwd[k]; if (a > c) [a, c] = [c, a];
        t0 = Math.max(t0, a); t1 = Math.min(t1, c);
      }
      if (t0 > t1) return;                                       // the line of sight misses the world: keep the pivot
      d = Math.min(t1, Math.max(t0, d));
    }
    d = Math.min(controls.maxDistance, Math.max(controls.minDistance, d));
    controls.target.copy(camera.position).addScaledVector(fwd, d);
  }
  // Before OrbitControls sees a press (capture runs first at the target): a turn starts from the right pivot,
  // and a pan is ours entirely, so OrbitControls never sees it.
  let pan = null;
  const V3 = () => new THREE.Vector3();
  dom.addEventListener('pointerdown', (e) => {
    if (!controls.enabled) return;
    const zooming = zoom.to != null;
    endFly(); zoom.to = null;
    const isPan = e.pointerType !== 'touch' && (e.button === 1 || e.button === 2 || (e.button === 0 && (e.shiftKey || e.ctrlKey || e.metaKey)));
    if (!isPan) { if (zooming) reground(); return; }      // a zoom cut short has not settled its pivot yet; otherwise keep it
    e.preventDefault(); e.stopImmediatePropagation();
    const rect = dom.getBoundingClientRect(), A = rig.pointUnder(e, rect, V3());
    const n = controls.screenSpacePanning ? camera.getWorldDirection(V3()).negate() : V3().set(0, 1, 0);
    pan = { id: e.pointerId, plane: new THREE.Plane().setFromNormalAndCoplanarPoint(n, A), A, rect };
    dom.setPointerCapture(e.pointerId); dom.style.cursor = 'grabbing';
  }, { capture: true });
  dom.addEventListener('pointermove', (e) => {
    if (!pan || e.pointerId !== pan.id) return;
    const r = pan.rect;
    ndc.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    ray.setFromCamera(ndc, camera);
    if (!ray.ray.intersectPlane(pan.plane, Q)) return;           // pointer above the horizon: hold still
    const d = pan.A.clone().sub(Q), lim = camera.position.distanceTo(controls.target) * 0.5;
    if (d.length() > lim) d.setLength(lim);                       // grazing angles cannot fling the view
    camera.position.add(d); controls.target.add(d);
  });
  const endPan = (e) => { if (pan && e.pointerId === pan.id) { try { dom.releasePointerCapture(pan.id); } catch { /* already released */ } pan = null; dom.style.cursor = ''; reground(); } };
  dom.addEventListener('pointerup', endPan); dom.addEventListener('pointercancel', endPan);

  const rig = {
    controls, camera,
    /** (raycaster) → Vector3 | null: the point under the cursor, for zooming toward it. */
    pickPoint: null,
    /** Box3 the pivot must stay in, or null. */
    bounds: null,
    get groundPan() { return !controls.screenSpacePanning; },
    set groundPan(v) { controls.screenSpacePanning = !v; },
    get busy() { return !!fly; },
    get panning() { return !!pan; },
    reground,
    /** The point the cursor is over: the picked object, else the ground (or the pivot's depth). */
    pointUnder(e, rect, out = P) {
      ndc.set(((e.clientX - rect.left) / rect.width) * 2 - 1, -((e.clientY - rect.top) / rect.height) * 2 + 1);
      ray.setFromCamera(ndc, camera);
      const hit = rig.pickPoint?.(ray);
      if (hit) return out.copy(hit);
      const dist = camera.position.distanceTo(controls.target);
      if (!controls.screenSpacePanning) {          // the ground, if it is in front and not absurdly far
        plane.normal.set(0, 1, 0); plane.constant = 0;
        if (ray.ray.intersectPlane(plane, out) && out.distanceTo(camera.position) < dist * 4) return out;
      }
      // else the plane through the pivot, facing the camera
      plane.setFromNormalAndCoplanarPoint(camera.getWorldDirection(new THREE.Vector3()).negate(), controls.target);
      return ray.ray.intersectPlane(plane, out) ? out : out.copy(controls.target);
    },
    /** Distance and angle limits: { min, max, polar }. During a flight they wait for it to land. */
    limits(o) { Object.assign(lim, o); if (!fly) holdLimits(); },
    /** Wheel event from the stage (already kept from OrbitControls). */
    wheel(e, rect) {
      endFly();
      const dy = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 400 : 1), k = e.ctrlKey ? rate * 7.6 : rate;
      const cur = zoom.to ?? camera.position.distanceTo(controls.target);
      zoom.to = Math.min(controls.maxDistance, Math.max(controls.minDistance, cur * Math.exp(Math.max(-600, Math.min(600, dy)) * k)));
      // in: toward what is under the cursor (inside the world); out: straight back from the pivot
      if (dy < 0 && toCursor) { zoom.at.copy(rig.pointUnder(e, rect)); if (rig.bounds) zoom.at.clamp(rig.bounds.min, rig.bounds.max); }
      else zoom.at.copy(controls.target);
    },
    /** Zoom in on the point under the cursor by a factor (double-click). */
    zoomAt(e, rect, f = 0.45) {
      endFly();
      zoom.at.copy(rig.pointUnder(e, rect)); if (rig.bounds) zoom.at.clamp(rig.bounds.min, rig.bounds.max);
      zoom.to = Math.max(controls.minDistance, camera.position.distanceTo(controls.target) * f);
    },
    /** Zoom by a factor toward the pivot (buttons: 0.7 in, 1.43 out). */
    zoomBy(f) {
      endFly();
      const cur = zoom.to ?? camera.position.distanceTo(controls.target);
      zoom.to = Math.min(controls.maxDistance, Math.max(controls.minDistance, cur * f));
      zoom.at.copy(controls.target);
    },
    /** Fly to a camera position p looking at t (Vector3s), over ms, starting after delay ms. */
    flyTo(p, t, ms = 900, delay = 0) {
      zoom.to = null;
      if (RM) { fly = null; camera.position.copy(p); controls.target.copy(t); holdLimits(); controls.update(); return; }
      fly = { p0: camera.position.clone(), t0: controls.target.clone(), p1: p.clone(), t1: t.clone(), s: performance.now() + delay, d: ms };
      Object.assign(controls, { minDistance: 0, maxDistance: Infinity, maxPolarAngle: Math.PI });
    },
    /** Keep the viewing direction, move to look at t from distance d. */
    flyToPoint(t, d, ms) { const dir = camera.position.clone().sub(controls.target).setLength(d); rig.flyTo(t.clone().add(dir), t, ms); },
    set(p, t) { fly = null; zoom.to = null; camera.position.copy(p); controls.target.copy(t); holdLimits(); controls.update(); },
    cancel() { endFly(); zoom.to = null; },
    dispose() { fly = null; zoom.to = null; controls.dispose(); },
    update(dt) {
      if (fly) {
        const k = Math.min(1, Math.max(0, (performance.now() - fly.s) / fly.d)), e = ease(k);
        camera.position.lerpVectors(fly.p0, fly.p1, e); controls.target.lerpVectors(fly.t0, fly.t1, e);
        if (k >= 1) endFly();
      } else if (zoom.to != null) {
        const d = camera.position.distanceTo(controls.target), nd = RM ? zoom.to : d + (zoom.to - d) * (1 - Math.exp(-dt * 11)), f = nd / d;
        camera.position.sub(zoom.at).multiplyScalar(f).add(zoom.at);
        controls.target.sub(zoom.at).multiplyScalar(f).add(zoom.at);
        if (Math.abs(zoom.to - nd) < 0.004 * zoom.to) { zoom.to = null; reground(); }
      }
      // limits widened to hold an interrupted flight close again as the camera moves back inside them (never pushing it)
      if (!fly && (controls.maxDistance > lim.max || controls.minDistance < lim.min || controls.maxPolarAngle > lim.polar)) {
        const off = camera.position.clone().sub(controls.target), r = off.length(), pol = r > 1e-6 ? Math.acos(Math.max(-1, Math.min(1, off.y / r))) : 0;
        controls.maxDistance = Math.max(lim.max, Math.min(controls.maxDistance, r)); controls.minDistance = Math.min(lim.min, Math.max(controls.minDistance, r));
        controls.maxPolarAngle = Math.max(lim.polar, Math.min(controls.maxPolarAngle, pol));
      }
      controls.update();
      // the pivot stays in the world: ease it (and the camera with it) back inside, never in the middle of a zoom.
      // Eased, not snapped: a snap is a jump of the whole view.
      if (rig.bounds && !fly && zoom.to == null) {
        clampV.copy(controls.target).clamp(rig.bounds.min, rig.bounds.max).sub(controls.target);
        if (clampV.lengthSq() > 1e-8) {
          if (!pan && clampV.lengthSq() > 1e-4) clampV.multiplyScalar(RM ? 1 : 1 - Math.exp(-Math.min(dt, 0.1) * 9));
          controls.target.add(clampV); camera.position.add(clampV);
        }
      }
    },
  };
  return rig;
}
