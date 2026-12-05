// dropin-cables.js: plugs, cables and animated flows between drop-in anchors (three.js r160+).
//
//   import { createCableKit } from './dropin-cables.js';
//   const kit = createCableKit(scene);
//
//   // a patch cable from a node's rear Ethernet jack to switch port 3, with traffic flowing both ways
//   const link = kit.connect(node, 'eth0', sw25, 'port_3', { color: 0x2b2f36, flow: 'duplex' });
//   link.speed = 0.4;  link.speedBack = 0.2;          // fraction of the cable length per second
//
//   // a power cord stub that fades into empty space, with power flowing into the device
//   const cord = kit.stub(node, 'power_in', { flow: 'train' });
//
//   // in the render loop, before glow.render():
//   kit.update(dt);
//
// Flows:
//   'duplex'  green packets switch → node (speed) and cyan packets node → switch (speedBack)
//   'surge'   bursts of light travelling inside the cable jacket (needs the uBloom hook in the bundled dropin-glow.js)
//   'train'   bursts of tumbling cubes, used for DC power
//   'orbs'    evenly spaced glowing packets in one direction
// Each cable: { curve, mesh, material, length, from, to, speed, speedBack, flow,
//               setFlow(name, opts), setVisible(v), setFlowVisible(v), setTint(color|null, amount), setHighlight(color|null), dispose() }
//
// Curves run from the first anchor to the second; a flow's forward direction is the same way.
// Stubs run from their free end into the device, so their flow goes into the device.
import * as THREE from 'three';
import { GLOW_LAYER } from './dropin.js';

export const CABLES_VERSION = '1.0.0';

const V = (x, y, z) => new THREE.Vector3(x, y, z);
const wrap = (t) => ((t % 1) + 1) % 1;
const smooth = (a, b, x) => { const t = Math.min(1, Math.max(0, (x - a) / (b - a))); return t * t * (3 - 2 * t); };

// Plug sizes in meters [width, height, depth]; depth is how far the plug sticks out of the jack.
export const PLUGS = {
  rj45: [0.0118, 0.0084, 0.02],
  dc: [0.0085, 0.0085, 0.014],
  usbc: [0.0084, 0.0026, 0.016],
};

const fadeTexture = (() => {
  let tex = null;
  return () => {
    if (tex) return tex;
    const W = 128, d = new Uint8Array(W * 4);
    for (let i = 0; i < W; i++) { const a = Math.min(1, Math.pow(i / (W * 0.42), 1.6)); d.set([255, a * 255, 255, 255], i * 4); }
    tex = new THREE.DataTexture(d, W, 1); tex.needsUpdate = true; tex.magFilter = tex.minFilter = THREE.LinearFilter;
    return tex;
  };
})();

function glowMat(color, glow) {
  const m = new THREE.MeshStandardMaterial({ color: 0x000000, emissive: new THREE.Color(color), emissiveIntensity: 1 });
  m.userData.glow = glow;
  return m;
}

/* ---------- flows ---------- */
const sphereGeo = new THREE.SphereGeometry(1, 12, 8);
const cubeGeo = new THREE.BoxGeometry(1, 1, 1);
const dummy = new THREE.Object3D();

const surgeVS = `varying float vS; varying vec3 vN; varying vec3 vV;
  void main(){ vS = uv.x; vec4 mv = modelViewMatrix * vec4(position, 1.0);
    vN = normalize(normalMatrix * normal); vV = -mv.xyz; gl_Position = projectionMatrix * mv; }`;
const surgeFS = `uniform vec3 uColor; uniform float uPhase, uLen, uBloom, uBase, uTail, uCount;
  varying float vS; varying vec3 vN; varying vec3 vV;
  void main(){
    float d = (vS - uPhase) * uLen;
    float sp = uLen / uCount;
    float behind = fract(-d / sp) * sp;                 // distance behind the nearest burst head
    float I = exp(-behind / uTail) * smoothstep(0.0, 0.004, behind) + uBase;
    float core = pow(abs(dot(normalize(vN), normalize(vV))), 1.6);   // dimmer at the edges: seen through the jacket
    gl_FragColor = vec4(uColor * I * core * mix(0.85, 1.7, uBloom), 1.0);
  }`;

export const FLOWS = {
  /** Packets both ways: `down` color moves end → start (switch → node for kit.connect(node, …, switch, …)). */
  duplex(c, { down = 0x59e38f, up = 0x4fd8ff, size = 0.0032, nDown = 3, nUp = 2, glow = 1.6 } = {}) {
    const mk = (col, n) => Array.from({ length: n }, () => { const m = new THREE.Mesh(sphereGeo, glowMat(col, glow)); m.scale.setScalar(size); return m; });
    const a = mk(down, nDown), b = mk(up, nUp);
    let t = Math.random(), u = Math.random();
    return {
      objects: [...a, ...b],
      update(dt) {
        t = wrap(t + dt * c.speed); u = wrap(u + dt * c.speedBack);
        a.forEach((m, k) => m.position.copy(c.curve.getPointAt(wrap(-t + k / nDown))));
        b.forEach((m, k) => m.position.copy(c.curve.getPointAt(wrap(u + k / nUp))));
      },
    };
  },
  /** Evenly spaced packets moving start → end. */
  orbs(c, { color = 0x59e38f, size = 0.0034, count = 3, glow = 1.6 } = {}) {
    const ms = Array.from({ length: count }, () => { const m = new THREE.Mesh(sphereGeo, glowMat(color, glow)); m.scale.setScalar(size); return m; });
    let t = Math.random();
    return { objects: ms, update(dt) { t = wrap(t + dt * c.speed); ms.forEach((m, k) => m.position.copy(c.curve.getPointAt(wrap(t + k / count)))); } };
  },
  /** Bursts of tumbling cubes start → end; on a faded stub they grow in as they leave the faded end. */
  train(c, { color = 0xff9f43, size = 0.0036, per = 4, trains = 2, gap = 0.009, glow = 1.5 } = {}) {
    const m = new THREE.InstancedMesh(cubeGeo, glowMat(color, glow), per * trains);
    const step = gap / c.length, fadeIn = c.fade ? [c.fade * 0.43, c.fade] : null;
    let t = Math.random(), spin = 0;
    return {
      objects: [m],
      update(dt) {
        t = wrap(t + dt * c.speed); spin += dt * 4;
        for (let r = 0; r < trains; r++) for (let i = 0; i < per; i++) {
          const s = wrap(t + r / trains - i * step);
          dummy.position.copy(c.curve.getPointAt(s)); dummy.rotation.set(spin + i, spin * 0.7, 0);
          dummy.scale.setScalar(size * (fadeIn ? smooth(fadeIn[0], fadeIn[1], s) : 1));
          dummy.updateMatrix(); m.setMatrixAt(r * per + i, dummy.matrix);
        }
        m.instanceMatrix.needsUpdate = true;
      },
    };
  },
  /** Light bursts inside the jacket, start → end. Uses dropin-glow.js's uBloom hook for its halo. */
  surge(c, { color = 0xd08cff, bursts = 2, tail = 0.05, base = 0.05 } = {}) {
    const m = new THREE.ShaderMaterial({
      uniforms: { uColor: { value: new THREE.Color(color) }, uPhase: { value: 0 }, uLen: { value: c.length }, uBloom: { value: 0 },
                  uBase: { value: base }, uTail: { value: tail }, uCount: { value: bursts } },
      vertexShader: surgeVS, fragmentShader: surgeFS, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    });
    const shell = new THREE.Mesh(new THREE.TubeGeometry(c.curve, c.segments, c.radius * 1.06, 12), m);
    shell.renderOrder = 2;
    let ph = 0;
    return { objects: [shell], glowless: true, update(dt) { ph = wrap(ph + dt * c.speed * 0.7); m.uniforms.uPhase.value = ph; }, material: m };
  },
};

/* ---------- the kit ---------- */
export function createCableKit(scene, { plugColor = null, roughness = 0.55 } = {}) {
  const cables = new Set();
  const mat = (c) => new THREE.MeshStandardMaterial({ color: c, roughness, metalness: 0.05 });

  /** A plug seated in a drop-in anchor. Returns { mesh, p, n, tail } in world space; tail is where the cable leaves the plug. */
  function plug(dropin, anchor, { type = 'rj45', size = PLUGS[type], color = 0x2b2f36 } = {}) {
    dropin.object.updateMatrixWorld(true);
    const q = dropin.anchor(anchor).getWorldQuaternion(new THREE.Quaternion());
    const n = V(0, 0, 1).applyQuaternion(q), p = dropin.anchorWorld(anchor);
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(...size), mat(plugColor ?? color));
    mesh.quaternion.copy(q);
    mesh.position.copy(p).addScaledVector(n, size[2] / 2 - 0.004);    // 4 mm inside the jack
    mesh.castShadow = true;
    scene.add(mesh);
    return { mesh, p, n, tail: p.clone().addScaledVector(n, size[2] - 0.004) };
  }

  /** A tube along points (world space). opts: color, radius, fade (0–1: fraction of length faded in from the start), flow, flowOpts, meta. */
  function cable(points, { color = 0x2b2f36, radius = 0.0029, fade = 0, flow = null, flowOpts = {}, meta = {} } = {}) {
    const curve = new THREE.CatmullRomCurve3(points, false, 'centripetal');
    const material = mat(color);
    if (fade) { material.alphaMap = fadeTexture(); material.transparent = true; }
    const segments = Math.max(80, points.length * 30);
    const mesh = new THREE.Mesh(new THREE.TubeGeometry(curve, segments, radius, 10), material);
    mesh.castShadow = !fade;
    scene.add(mesh);
    const c = {
      curve, mesh, material, radius, segments, fade, length: curve.getLength(), color: new THREE.Color(color),
      speed: 0.25, speedBack: 0.15, flow: null, _flow: null, _plugs: [], _flowVisible: true, ...meta,
      setFlow(name, opts = {}) {
        if (c._flow) { c._flow.objects.forEach((o) => { scene.remove(o); if (o.material?.isShaderMaterial) o.geometry.dispose(); o.material?.dispose?.(); });   // sphere/cube geometry is shared
          c._flow = null;
        }
        c.flow = name;
        if (!name) return c;
        if (!FLOWS[name]) throw new Error(`dropin-cables: no flow "${name}" (has: ${Object.keys(FLOWS).join(', ')})`);
        c._flow = FLOWS[name](c, opts);
        c._flow.objects.forEach((o) => { o.frustumCulled = false; if (!c._flow.glowless) o.layers.enable(GLOW_LAYER); o.visible = c._flowVisible; scene.add(o); });
        return c;
      },
      setFlowVisible(v) { c._flowVisible = v; c._flow?.objects.forEach((o) => (o.visible = v)); return c; },
      setVisible(v) { mesh.visible = v; c._plugs.forEach((p) => (p.visible = v)); return c.setFlowVisible(v); },
      _tint: null, _hl: null,
      /** Blend the jacket toward a color (e.g. a utilisation ramp); null clears. */
      setTint(col, amount = 0.75) { c._tint = col == null ? null : [new THREE.Color(col), amount]; c._paint(); return c; },
      /** Strong selection highlight; null clears. Wins over the tint. */
      setHighlight(col) { c._hl = col == null ? null : new THREE.Color(col); c._paint(); return c; },
      _paint() {
        material.color.copy(c.color); material.emissive.set(0);
        if (c._tint) { material.color.lerp(c._tint[0], c._tint[1]); material.emissive.copy(c._tint[0]).multiplyScalar(0.18 * c._tint[1]); }
        if (c._hl) { material.color.lerp(c._hl, 0.7); material.emissive.copy(c._hl).multiplyScalar(0.15); }
      },
      dispose() { c.setFlow(null); scene.remove(mesh); mesh.geometry.dispose(); material.dispose(); c._plugs.forEach((p) => { scene.remove(p); p.geometry.dispose(); p.material.dispose(); }); cables.delete(c); },
    };
    if (flow) c.setFlow(flow, flowOpts);
    cables.add(c);
    return c;
  }

  /**
   * Plug both ends and run a cable between two anchors.
   * opts.lead: [a, b] meters the cable leaves each plug straight before bending (default [0.025, 0.015]).
   * opts.via: extra world points, or a function (A, B) => points, between the two leads.
   *           A and B are { p, n, tail } for each end. Without it the cable sags midway.
   */
  function connect(devA, anchorA, devB, anchorB, { plugType = 'rj45', color = 0x2b2f36, radius = 0.0029, lead = [0.025, 0.015], via = null, sag = 0.03, flow = null, flowOpts, meta = {} } = {}) {
    const A = plug(devA, anchorA, { type: plugType, color }), B = plug(devB, anchorB, { type: plugType, color });
    const la = A.tail.clone().addScaledVector(A.n, lead[0]), lb = B.tail.clone().addScaledVector(B.n, lead[1]);
    const mid = typeof via === 'function' ? via(A, B) : via ?? [la.clone().lerp(lb, 0.5).add(V(0, -sag, 0))];
    const c = cable([A.tail, la, ...mid, lb, B.tail], { color, radius, flow, flowOpts, meta: { from: [devA, anchorA], to: [devB, anchorB], ...meta } });
    c._plugs.push(A.mesh, B.mesh);
    return c;
  }

  /**
   * A cord that leaves an anchor, drops away and fades into empty space (for power you do not want to route).
   * The curve runs from the free end to the plug, so flows go into the device.
   * opts.path: function (A) => points from the free end up to (not including) A.tail; default goes back and down.
   */
  function stub(dev, anchor, { plugType = 'dc', color = 0x16181c, radius = 0.0021, drop = 0.13, back = 0.1, spread = 0, path = null, fade = 0.42, flow = null, flowOpts, meta = {} } = {}) {
    const A = plug(dev, anchor, { type: plugType, color });
    const pts = path ? path(A) : [
      A.tail.clone().addScaledVector(A.n, back).add(V(spread, -drop, 0)),
      A.tail.clone().addScaledVector(A.n, back * 0.55).add(V(spread * 0.5, -drop * 0.46, 0)),
      A.tail.clone().addScaledVector(A.n, 0.045).add(V(0, -0.012, 0)),
      A.tail.clone().addScaledVector(A.n, 0.016),
    ];
    const c = cable([...pts, A.tail], { color, radius, fade, flow, flowOpts, meta: { to: [dev, anchor], ...meta } });
    c._plugs.push(A.mesh);
    return c;
  }

  /** Advance every flow. Call once per frame. */
  function update(dt) { for (const c of cables) if (c._flow && c._flowVisible) c._flow.update(dt); }

  return { plug, cable, connect, stub, update, cables, FLOWS, PLUGS };
}
