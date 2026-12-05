// gfx/scenery.js: what isn't a cluster object: the floor, each node's heat pad, the bands' bases, the
// wall where the outside begins, and the destinations traffic leaves for (public addresses, private ranges,
// upstream DNS).
import * as THREE from 'three';
import { GLOW_LAYER } from '../core/glow.js';
import { rampRGB } from '../core/util.js';

const VS_UV = 'varying vec2 u;void main(){u=uv;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}';
const NOISE = 'float h3(vec3 p){return fract(sin(dot(p,vec3(127.1,311.7,74.7)))*43758.5453);}float n3(vec3 p){vec3 i=floor(p),f=fract(p);f=f*f*(3.-2.*f);return mix(mix(mix(h3(i),h3(i+vec3(1,0,0)),f.x),mix(h3(i+vec3(0,1,0)),h3(i+vec3(1,1,0)),f.x),f.y),mix(mix(h3(i+vec3(0,0,1)),h3(i+vec3(1,0,1)),f.x),mix(h3(i+vec3(0,1,1)),h3(i+vec3(1,1,1)),f.x),f.y),f.z);}float fbm(vec3 p){float s=0.,a=.5;for(int i=0;i<5;i++){s+=a*n3(p);p*=2.03;a*=.5;}return s;}';
const GLOWTEX = (() => { const c = document.createElement('canvas'); c.width = c.height = 128; const x = c.getContext('2d'), g = x.createRadialGradient(64, 64, 0, 64, 64, 64); g.addColorStop(0, 'rgba(255,255,255,1)'); g.addColorStop(0.2, 'rgba(255,255,255,.75)'); g.addColorStop(0.5, 'rgba(255,255,255,.22)'); g.addColorStop(1, 'rgba(255,255,255,0)'); x.fillStyle = g; x.fillRect(0, 0, 128, 128); return new THREE.CanvasTexture(c); })();
const glow = (c, o = 1, b = 1.6) => new THREE.MeshBasicMaterial({ color: new THREE.Color(c).multiplyScalar(b), transparent: true, opacity: o, blending: THREE.AdditiveBlending, depthWrite: false });
const G = (o) => { o.traverse((x) => { if (x.material?.blending === THREE.AdditiveBlending) { x.layers.enable(GLOW_LAYER); x.renderOrder = 5; } }); return o; };
function rrPts(w, d, r, y, seg = 5) { const a = w / 2, b = d / 2, P = []; [[a - r, b - r, 0], [-a + r, b - r, Math.PI / 2], [-a + r, -b + r, Math.PI], [a - r, -b + r, 1.5 * Math.PI]].forEach(([cx, cz, s]) => { for (let i = 0; i <= seg; i++) { const t = s + i / seg * Math.PI / 2; P.push(new THREE.Vector3(cx + r * Math.cos(t), y, cz + r * Math.sin(t))); } }); return P; }

export function createScenery(scene) {
  const SHU = [];
  const shader = (o) => { const m = new THREE.ShaderMaterial(o); if (m.uniforms?.t) SHU.push(m); return m; };
  /* The floor: a fine grid fading into the dark, laid so its major lines run through the nodes, under every
     altitude. On the Floor and Network each node sends out rings that light the grid as they roll past, and
     racers: comets running out along the grid lines from it, faster and brighter the more traffic the node
     carries. Rings and racers glow (the shader draws itself in the bloom pass, uBloom, with only the light in it). */
  const floorM = shader({ transparent: true, depthWrite: false, uniforms: { t: { value: 0 }, cc: { value: new THREE.Vector2() }, go: { value: new THREE.Vector2() }, np: { value: 0 },
      pu: { value: Array.from({ length: 16 }, () => new THREE.Vector3()) }, pk: { value: new Array(16).fill(0.3) }, rp: { value: new Array(16).fill(0) }, fade: { value: 0 }, act: { value: 0 }, uBloom: { value: 0 } },
    vertexShader: 'varying vec3 wp;void main(){vec4 w=modelMatrix*vec4(position,1.);wp=w.xyz;gl_Position=projectionMatrix*viewMatrix*w;}',
    fragmentShader: 'uniform float t,fade,act,uBloom;uniform vec2 cc,go;uniform int np;uniform vec3 pu[16];uniform float pk[16],rp[16];varying vec3 wp;' +
      'float ln(vec2 p,float s,float w){vec2 q=p/s,fw=fwidth(q);vec2 g=abs(fract(q-.5)-.5)/(fw*w);return (1.-min(min(g.x,g.y),1.))*(1.-smoothstep(.12,.45,max(fw.x,fw.y)));}' +
      'float thin(float d){float w=max(fwidth(d)*1.3,.07);return exp(-d*d/(w*w));}' +
      'void main(){vec2 p=wp.xz;float dc=length(p-cc);float fd=1.-smoothstep(25.,130.,dc);vec2 q=p-go;float maj=ln(q,7.,1.3),mnr=ln(q,1.75,1.);' +
      'vec3 grid=(vec3(.16,.28,.42)*mnr*.13+vec3(.24,.42,.62)*maj*.26)*fd;vec3 g=vec3(0.);' +
      'for(int i=0;i<16;i++){if(i>=np)break;vec3 P=pu[i];float k=.35+.65*pk[i];vec2 d=p-P.xy;float r=length(d);' +
        'float ph=fract(t*.15+P.z),R=ph*50.,life=(1.-ph)*(1.-ph),edge=exp(-abs(r-R)*1.8);' +
        'g+=vec3(.2,.7,1.)*(edge*(.28+maj*1.6)+exp(-max(0.,R-r)*.3)*step(r,R)*.035)*life*k;' +
        'for(int a=0;a<4;a++){vec2 ax=a==0?vec2(1.,0.):a==1?vec2(-1.,0.):a==2?vec2(0.,1.):vec2(0.,-1.);' +
          // rp: each node's racer phase, advanced on the CPU at the node's own speed, so a change of speed never jumps them
          'float s=dot(d,ax),l=abs(dot(d,vec2(-ax.y,ax.x))),h=fract(rp[i]+P.z*3.7+float(a)*.29)*72.;' +
          'float body=(s>2.6&&s<h)?exp(-(h-s)*.22):0.,head=exp(-pow((s-h)*.8,2.))*step(2.6,s);' +
          'g+=vec3(.3,.76,1.)*(body*.42+head*1.3)*thin(l)*smoothstep(0.,9.,h)*(1.-h/72.)*k;}}' +
      'g*=(1.-smoothstep(45.,170.,dc))*act;vec3 c=uBloom>.5?g*.6:grid+g;' +
      'c=pow(c,vec3(2.2));float a=clamp(max(c.r,max(c.g,c.b))*4.,0.,1.)*fade;gl_FragColor=vec4(c,a);}' });
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(700, 700), floorM); floor.rotation.x = -Math.PI / 2; floor.renderOrder = -5; scene.add(floor);
  const catcher = new THREE.Mesh(new THREE.PlaneGeometry(700, 700), new THREE.ShadowMaterial({ color: 0x000000, opacity: 0, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 }));
  catcher.rotation.x = -Math.PI / 2; catcher.position.y = 0.02; catcher.receiveShadow = true; scene.add(catcher);
  floor.raycast = () => {}; catcher.raycast = () => {};
  const world = new THREE.Group(); scene.add(world);
  let pads = {}, ext = new THREE.Group(), bands = new THREE.Group(), regs = {};
  world.add(ext, bands);

  function build(L, A, { hardware }) {
    world.clear(); world.add(ext, bands); ext.clear(); bands.clear(); pads = {}; regs = {};
    /* node heat pads: a soft pool under each node, colored by load on the Floor */
    for (const n of A.nodes) {
      const p = L.nodes[n.id], m = new THREE.Mesh(new THREE.PlaneGeometry(8.6, 8.2), new THREE.MeshBasicMaterial({ map: GLOWTEX, color: 0x4fd8ff, transparent: true, opacity: 0, blending: THREE.AdditiveBlending, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -6, polygonOffsetUnits: -6 }));
      m.rotation.x = -Math.PI / 2; m.position.set(p.x, 0.06, p.z); world.add(m); pads[n.id] = m;
    }
    /* band bases */
    for (const b of L.bands) {
      const base = new THREE.Mesh(new THREE.BoxGeometry(b.w, 0.06, b.d), new THREE.MeshBasicMaterial({ color: b.c, transparent: true, opacity: 0.06, depthWrite: false }));
      base.position.set(b.x, b.y, b.z); bands.add(base);
      const rim = new THREE.Mesh(new THREE.TubeGeometry(new THREE.CatmullRomCurve3(rrPts(b.w, b.d, 0.3, 0), true, 'centripetal'), 200, 0.025, 5, true), glow(b.c, 0.3, 1.1));
      rim.position.copy(base.position); bands.add(G(rim));
    }
    const E = L.ext;
    /* the wall where the outside begins */
    const w = E.xmax - E.xmin + 12;
    const wall = new THREE.Mesh(new THREE.PlaneGeometry(w, 13), shader({ transparent: true, depthWrite: false, side: THREE.DoubleSide, blending: THREE.AdditiveBlending, uniforms: { t: { value: 0 }, c: { value: new THREE.Color(0x4fd8ff) }, w: { value: w } }, vertexShader: VS_UV,
      fragmentShader: 'uniform float t,w;uniform vec3 c;varying vec2 u;void main(){vec2 p=vec2(u.x*w,u.y*13.);vec2 g=abs(fract(p/1.5)-.5);float grid=smoothstep(.45,.5,max(g.x,g.y));' +
        'float band=exp(-pow((u.y-fract(t*.07))*9.,2.));float e=smoothstep(0.,.06,u.x)*smoothstep(1.,.94,u.x)*smoothstep(0.,.3,u.y)*smoothstep(1.,.72,u.y);float a=(grid*.07+band*.09+.008)*e;gl_FragColor=vec4(c,a);}' }));
    wall.position.set((E.xmin + E.xmax) / 2, 6.5, E.curtZ); wall.renderOrder = 2; ext.add(wall); regs['ext:outside'] = wall;
    const halo = (c, s, o = 0.6) => { const h = new THREE.Sprite(new THREE.SpriteMaterial({ map: GLOWTEX, color: c, transparent: true, opacity: o, blending: THREE.AdditiveBlending, depthWrite: false })); h.scale.set(s, s, 1); return h; };
    for (const a of E.addrs) { const g = new THREE.Group(); g.add(new THREE.Mesh(new THREE.TorusGeometry(0.8, 0.07, 8, 48), glow(0xffc233)), halo(0xffc233, 3.2, 0.45)); g.position.set(a.x, a.y, a.z); ext.add(G(g)); regs[a.id] = g; }
    if (hardware) { const g = new THREE.Group(); g.add(new THREE.Mesh(new THREE.TorusGeometry(0.7, 0.06, 8, 48), glow(0x4fd8ff, 0.9)), halo(0x4fd8ff, 3, 0.4)); g.position.set(E.wan.x, E.wan.y, E.wan.z); ext.add(G(g)); regs['lab:router'] = g; }
    for (const c of E.cidrs) {
      const g = new THREE.Group(), R = c.big ? 1.6 : 1, t1 = new THREE.Mesh(new THREE.TorusGeometry(R, 0.06, 8, 96), glow(0xffd23f, 0.95)), t2 = new THREE.Mesh(new THREE.TorusGeometry(R * 0.76, 0.04, 8, 80), glow(0xffe58a, 0.8));
      t2.rotation.y = Math.PI / 2; g.add(t1, t2, new THREE.Mesh(new THREE.SphereGeometry(0.26, 16, 12), glow(0xfff0b8)), halo(0xffd23f, R * 3.2, 0.5));
      g.userData.spin = [t1, t2]; g.position.set(c.x, c.y, c.z); ext.add(G(g)); regs[c.id] = g;
    }
    { // public addresses: a planet
      const g = new THREE.Group();
      const core = new THREE.Mesh(new THREE.SphereGeometry(2.4, 64, 40), shader({ uniforms: { t: { value: 0 } }, vertexShader: 'varying vec3 n,v,p;void main(){n=normalize(normalMatrix*normal);p=position;vec4 mv=modelViewMatrix*vec4(position,1.);v=normalize(-mv.xyz);gl_Position=projectionMatrix*mv;}',
        fragmentShader: 'uniform float t;varying vec3 n,v,p;' + NOISE + 'void main(){vec3 q=normalize(p);float l=smoothstep(.5,.56,fbm(q*2.4+1.7));float la=fract(asin(q.y)/3.1416*12.),lo=fract(atan(q.z,q.x)/6.2832*24.);float gl=max(1.-smoothstep(0.,.05,min(la,1.-la)),1.-smoothstep(0.,.03,min(lo,1.-lo)));' +
          'vec3 c=mix(vec3(.07,.02,.03),vec3(.34,.06,.08),l);float city=step(.985,h3(floor(q*60.)))*l;c+=vec3(1.,.75,.5)*city*1.2;c+=vec3(1.,.4,.38)*gl*.22;float f=pow(1.-max(dot(n,v),0.),2.4);c+=vec3(1.,.28,.3)*f*1.1;gl_FragColor=vec4(pow(c,vec3(2.2)),1.);}' }));
      const shell = new THREE.Mesh(new THREE.IcosahedronGeometry(4.6, 1), new THREE.MeshBasicMaterial({ color: 0xff3b4f, wireframe: true, transparent: true, opacity: 0.22, blending: THREE.AdditiveBlending, depthWrite: false }));
      const orbit = new THREE.Group(), ring = new THREE.Mesh(new THREE.TorusGeometry(5.6, 0.03, 6, 160), glow(0xff8a6a, 0.55)); ring.rotation.x = Math.PI / 2; orbit.add(ring);
      [0, 2.1, 4.2].forEach((a) => { const m = new THREE.Mesh(new THREE.SphereGeometry(0.22, 16, 12), glow(0xffc2b0)); m.position.set(Math.cos(a) * 5.6, 0, Math.sin(a) * 5.6); orbit.add(m); });
      orbit.rotation.set(0.35, 0, 0.18); g.add(core, shell, orbit, halo(0xff3b4f, 15, 0.22)); g.userData.spin = [core, shell, orbit];
      g.position.set(E.public.x, E.public.y, E.public.z); ext.add(G(g)); regs['ext:public'] = g;
    }
    { // upstream DNS: a satellite
      const g = new THREE.Group(); g.add(new THREE.Mesh(new THREE.BoxGeometry(0.5, 0.5, 0.5), new THREE.MeshStandardMaterial({ color: 0x9fe8ff, emissive: 0x9fe8ff, emissiveIntensity: 0.5 })));
      [-1, 1].forEach((s) => { const pn = new THREE.Mesh(new THREE.BoxGeometry(0.9, 0.03, 0.42), glow(0x8f9bff, 0.7)); pn.position.x = s * 0.75; g.add(pn); });
      const rg = new THREE.Mesh(new THREE.TorusGeometry(0.95, 0.04, 8, 64), glow(0x9fe8ff, 0.8)); rg.rotation.x = 1.2; g.add(rg, halo(0x9fe8ff, 3, 0.4)); g.userData.spin = [g];
      g.position.set(E.resolver.x, E.resolver.y, E.resolver.z); ext.add(G(g)); regs['ext:resolver'] = g;
    }
    for (const [id, o] of Object.entries(regs)) o.userData.id = id;
    const b = L.bounds, cz = (b.minZ + b.nZ) / 2;
    floorM.uniforms.cc.value.set(b.cx, b.nZ - 6); floorM.uniforms.np.value = Math.min(16, A.nodes.length);
    if (A.nodes.length) floorM.uniforms.go.value.set(L.nodes[A.nodes[0].id].x, L.nodes[A.nodes[0].id].z);
    A.nodes.slice(0, 16).forEach((n, i) => floorM.uniforms.pu.value[i].set(L.nodes[n.id].x, L.nodes[n.id].z, i * 0.17));
    return { cz };
  }
  const tmpC = new THREE.Color(), pkGoal = new Array(16).fill(0.3);
  // a wide, soft pool of light on the ground under the shelf, at the Hardware altitude
  const POOLTEX = (() => { const c = document.createElement('canvas'); c.width = c.height = 256; const x = c.getContext('2d'), g = x.createRadialGradient(128, 128, 0, 128, 128, 128);
    [[0, 1], [0.18, 0.82], [0.4, 0.46], [0.62, 0.2], [0.82, 0.06], [1, 0]].forEach(([o, a]) => g.addColorStop(o, `rgba(255,255,255,${a})`)); x.fillStyle = g; x.fillRect(0, 0, 256, 256); return new THREE.CanvasTexture(c); })();
  const pool = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.MeshBasicMaterial({ map: POOLTEX, color: 0x7cc2e4, transparent: true, opacity: 0, blending: THREE.AdditiveBlending, depthWrite: false }));
  pool.rotation.x = -Math.PI / 2; pool.renderOrder = -3; pool.visible = false; pool.raycast = () => {}; scene.add(pool);
  return {
    build, floorM, catcher, ext, bands,
    reg: (id) => regs[id] ?? null,
    /** The outside object under a ray: { id, d } or null (the wall only when nothing else is hit). */
    pick(ray) {
      if (!ext.visible) return null;
      const hits = ray.intersectObjects(ext.children, true);
      const up = (o) => { while (o && o.userData.id == null) o = o.parent; return o?.userData.id ?? null; };
      const h = hits.find((x) => up(x.object) !== 'ext:outside') || hits[0];
      return h ? { id: up(h.object), d: h.distance + (up(h.object) === 'ext:outside' ? 1e3 : 0) } : null;
    },
    /** The shelf's world box (the Hardware altitude's pose): the pool of light spreads under it. */
    shelf(box) {
      if (!box) { pool.scale.set(0.001, 0.001, 1); return; }
      const c = box.getCenter(new THREE.Vector3()), sz = box.getSize(new THREE.Vector3()), r = Math.max(sz.x, sz.z);
      pool.position.set(c.x, 0, c.z); pool.scale.set(r * 6.5, r * 5.5, 1);
    },
    /** ground: 0..1, the grid (every altitude); floor: 0..1, the Floor's life on it (rings, racers, pads,
        shadows: Floor and up); net: 0..1, the Network's scenery; gy: the ground's height. At the Hardware altitude
        the ground sinks below the cables that hang under the shelf, so nothing ever cuts them. */
    fade({ ground = 1, floor: kf, net, gy = 0 }) {
      floorM.uniforms.fade.value = ground; floorM.uniforms.act.value = kf;
      pool.material.opacity = 0.1 * ground * (1 - kf); pool.visible = pool.material.opacity > 0.004; pool.position.y = gy + 0.04;
      catcher.material.opacity = 0.4 * kf;
      floor.visible = ground > 0.01; catcher.visible = kf > 0.01;
      floor.position.y = gy; catcher.position.y = gy + 0.02;
      ext.visible = net > 0.01; bands.visible = net > 0.01;
      ext.traverse((o) => { if (o.material) { o.material.userData.o0 ??= o.material.opacity; o.material.opacity = o.material.userData.o0 * net; o.material.transparent = true; } });
      bands.traverse((o) => { if (o.material) { o.material.userData.o0 ??= o.material.opacity; o.material.opacity = o.material.userData.o0 * net; } });
      for (const m of Object.values(pads)) m.visible = kf > 0.01;
    },
    /** Heat pads: x 0..1 load (null: the quiet Network color). */
    /** How busy each node's network is, 0..1, in the order the nodes were built: the racers follow it. */
    activity(xs) { xs.slice(0, 16).forEach((x, i) => (pkGoal[i] = x)); },
    pad(id, x, k) { const m = pads[id]; if (!m) return; if (x == null) m.material.color.set(0x4fd8ff); else m.material.color.copy(tmpC.setRGB(...rampRGB(x).map((v) => v / 255), THREE.SRGBColorSpace)); m.material.opacity = k * (x == null ? 0.3 : 0.3 + 0.7 * Math.min(1, x)); },
    update(dt, T) {
      SHU.forEach((m) => (m.uniforms.t.value = T));
      // racers: ease each node's activity toward its latest reading, then advance its phase at that speed
      const pk = floorM.uniforms.pk.value, rp = floorM.uniforms.rp.value, e = Math.min(1, dt * 1.2);
      for (let i = 0; i < 16; i++) { pk[i] += (pkGoal[i] - pk[i]) * e; rp[i] = (rp[i] + dt * (0.1 + 0.22 * pk[i])) % 1; } ext.children.forEach((g) => (g.userData.spin || []).forEach((o, i) => { o.rotation.y += dt * (0.12 + i * 0.1); })); },
  };
}

/* the selection beacon: a ring and a beam at the selection's base, and click ripples */
export function createBeacon(scene) {
  const g = new THREE.Group(), col = 0x4fd8ff;
  const beam = new THREE.Mesh(new THREE.CylinderGeometry(0.55, 0.55, 16, 32, 1, true), new THREE.ShaderMaterial({ transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, side: THREE.DoubleSide, uniforms: { c: { value: new THREE.Color(col) }, t: { value: 0 } }, vertexShader: VS_UV,
    fragmentShader: 'uniform vec3 c;uniform float t;varying vec2 u;void main(){float a=pow(1.-u.y,3.)*.14*(.7+.3*sin(u.y*46.-t*7.));gl_FragColor=vec4(c,a);}' }));
  beam.position.y = 8; g.add(beam);
  const ring = new THREE.Mesh(new THREE.TorusGeometry(1, 0.035, 8, 72), glow(col, 0.95)); ring.rotation.x = Math.PI / 2; g.add(ring);
  const r2 = new THREE.Group(); for (let k = 0; k < 4; k++) { const a = new THREE.Mesh(new THREE.TorusGeometry(1.25, 0.025, 6, 24, Math.PI * 0.3), glow(col, 0.8)); a.rotation.z = k * Math.PI / 2; r2.add(a); }
  r2.rotation.x = Math.PI / 2; g.add(r2);
  g.traverse((o) => { o.renderOrder = 8; o.layers.enable(GLOW_LAYER); }); g.visible = false; scene.add(g);
  const RIP = []; for (let i = 0; i < 6; i++) { const m = new THREE.Mesh(new THREE.RingGeometry(0.9, 1, 72), glow(col, 0)); m.rotation.x = -Math.PI / 2; m.visible = false; m.renderOrder = 8; m.layers.enable(GLOW_LAYER); scene.add(m); RIP.push({ m, t0: -1, s: 1 }); }
  return {
    show(p, r, beamOn = true) { if (!p) { g.visible = false; return; } g.visible = true; g.position.copy(p); ring.scale.setScalar(r); r2.scale.setScalar(r); beam.visible = beamOn; },
    ripple(p, s = 1) { const r = RIP.find((x) => x.t0 < 0) || RIP.reduce((a, b) => (a.t0 < b.t0 ? a : b)); r.t0 = performance.now(); r.s = s; r.m.position.copy(p); r.m.visible = true; },
    update(dt, T) {
      beam.material.uniforms.t.value = T; r2.rotation.z += dt * 1.4; ring.material.opacity = 0.75 + 0.25 * Math.sin(T * 4);
      const now = performance.now();
      RIP.forEach((r) => { if (r.t0 < 0) return; const e = (now - r.t0) / 950; if (e >= 1) { r.t0 = -1; r.m.visible = false; return; } r.m.scale.setScalar(r.s * (1 + e * 5)); r.m.material.opacity = (1 - e) * (1 - e) * 0.9; });
    },
  };
}
