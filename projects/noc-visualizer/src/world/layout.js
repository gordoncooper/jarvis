// world/layout.js: where everything sits, in world units, on the Floor and Network altitudes.
//
// Pure: it reads the cluster model and returns positions (and writes the deck geometry onto the
// namespace records, so descriptions can use it). Servers stand in a row at the front; namespace decks sit on
// terraces behind them, grouped into bands, decks within a band pulled toward what they talk to.
export const NZ = 16;                 // z of the first node row
export const S = 25;                  // hardware scale: meters → world units
export const NODE_TOP = 0.039 * S;    // height of a mini-PC lying flat
const CELL = 1.45, COLS = 5, RISE = 1.5;

/** The height a Service's column stands at. */
const svcH = (s) => (s.type === 'LoadBalancer' ? 1.2 : s.type === 'NodePort' ? 0.85 : 0.55);

export function layout(A, { showEmpty = false, hardware = false } = {}) {
  const out = { nodes: {}, items: [], podFloor: {}, decks: [], bands: [], ext: {}, bounds: null };
  /* the node row */
  const nodes = A.nodes, per = Math.min(Math.max(nodes.length, 1), 8);
  nodes.forEach((n, i) => {
    const r = Math.floor(i / per), cnt = Math.min(per, nodes.length - r * per);
    n.x = ((i % per) - (cnt - 1) / 2) * 7; n.z = NZ + r * 6;
    out.nodes[n.id] = { x: n.x, z: n.z };
  });
  const nZ = nodes.length ? Math.max(...nodes.map((n) => n.z)) : NZ, xs = nodes.map((n) => n.x);
  /* pods standing on their nodes (the Floor) */
  nodes.forEach((n) => {
    const ps = n.pods.filter((p) => !p.svclb);
    ps.forEach((p, k) => {
      const layer = Math.floor(k / 24), kk = k % 24, inLayer = Math.min(24, ps.length - layer * 24), rows = Math.ceil(inLayer / 6), row = Math.floor(kk / 6), inRow = Math.min(6, inLayer - row * 6);
      out.podFloor[p.id] = { x: n.x + (kk % 6 - (inRow - 1) / 2) * 0.72, y: NODE_TOP + 0.36 + layer * 0.62, z: n.z + (row - (rows - 1) / 2) * 0.72 };
    });
  });
  /* namespaces: decks on terraces */
  const show = A.nsList.filter((n) => showEmpty || !n.empty), sysNs = show.filter((n) => /^kube-/.test(n.name) || n.name === 'default'), rest = show.filter((n) => !sysNs.includes(n)), groups = [];
  if (A.detect.jarvis) {
    const core = rest.filter((n) => n.layer === 'platform' || n.layer === 'feature').sort((a, b) => a.layer.localeCompare(b.layer) * -1 || a.name.localeCompare(b.name)), apps = rest.filter((n) => n.layer === 'app');
    groups.push(core, apps, rest.filter((n) => !core.includes(n) && !apps.includes(n)));
  } else groups.push(rest);
  show.forEach((n) => {
    n.items = [...n.apps.map((a) => ({ id: a.id, t: 'app' })), ...n.gws.map((g) => ({ id: g.id, t: 'gw' })),
      ...n.svcs.slice().sort((a, b) => (b.type === 'LoadBalancer') - (a.type === 'LoadBalancer') || a.name.localeCompare(b.name)).map((s) => ({ id: s.id, t: 'svc' })),
      ...n.routes.map((r) => ({ id: r.id, t: 'rt' })), ...n.ings.map((r) => ({ id: r.id, t: 'rt' })), ...n.certs.map((c) => ({ id: c.id, t: 'cert' })),
      ...(n.fluxN ? [{ id: 'flux:' + n.name, t: 'flux' }] : []), ...n.pods.map((p) => ({ id: p.id, t: 'pod' })), ...(n.svclb ? [{ id: 'svclb:' + n.name, t: 'svclb' }] : [])];
    n.rows = Math.max(1, Math.ceil(n.items.length / COLS)); n.w = COLS * CELL + 1.4; n.d = n.rows * CELL + 1.6;
  });
  // who talks to whom: policies, routes and LoadBalancers pull decks toward each other
  const W = new Map(), addW = (a, b, w) => { if (!a || !b || a === b) return; [[a, b], [b, a]].forEach(([x, y]) => { if (!W.has(x)) W.set(x, new Map()); W.get(x).set(y, (W.get(x).get(y) || 0) + w); }); };
  A.reach.forEach((r) => { if (!r.dns) addW(r.from, r.to, 1); });
  A.gws.forEach((g) => g.routes.forEach((r) => r.backs.forEach((b) => addW(A.nsMap[g.ns], A.nsMap[b.ns], 1))));
  A.routes.forEach((r) => r.backs.forEach((b) => addW(A.nsMap[r.ns], A.nsMap[b.ns], 0.5)));
  const exposed = (n) => n.svcs.filter((v) => v.type === 'LoadBalancer' || v.type === 'NodePort').length + n.pods.filter((q) => q.hostNet).length;
  const deg = (n) => [...(W.get(n) || new Map()).values()].reduce((t, v) => t + v, 0);
  const lbX = (n) => { const r = []; n.svcs.forEach((v) => (v.lb || []).forEach((ip) => { const nd = A.nodeByIp[ip]; if (nd) r.push(nd.x); })); n.pods.forEach((q) => { if (q.hostNet && q.node) r.push(q.node.x); }); return r; };
  const GN = A.detect.jarvis ? ['Jarvis platform', 'Hosted apps', 'Other'] : ['Workloads'], GC = A.detect.jarvis ? [0xc98bff, 0x4fd8ff, 0x5c8dff] : [0x4fd8ff];
  const bands = [{ t: 'System', c: 0x7d8aa0, list: sysNs }, ...groups.map((g, i) => ({ t: GN[i] || 'Other', c: GC[i] || 0x5c8dff, list: g }))].filter((g) => g.list.length);
  const rows = [];
  bands.forEach((g) => {
    const gc = Math.max(2, Math.min(5, Math.ceil(Math.sqrt(g.list.length * 1.2))));
    const Ls = g.list.slice().sort((x, y) => exposed(y) - exposed(x) || deg(y) - deg(x) || x.name.localeCompare(y.name)); g.rows = [];
    for (let i = 0; i < Ls.length; i += gc) { const r = { list: Ls.slice(i, i + gc), band: g }; rows.push(r); g.rows.push(r); }
  });
  const slotX = (r) => { const tw = r.list.reduce((t, n) => t + n.w, 0) + (r.list.length - 1) * 1.4; let x = -tw / 2; r.list.forEach((n) => { n.x = x + n.w / 2; x += n.w + 1.4; }); };
  rows.forEach(slotX);
  for (let it = 0; it < 8; it++) rows.forEach((r) => {
    const want = new Map();
    r.list.forEach((n) => { let sw = 0, sx = 0; (W.get(n) || new Map()).forEach((w, o) => { if (o.x != null && show.includes(o)) { sw += w; sx += w * o.x; } }); lbX(n).forEach((x) => { sw += 0.6; sx += 0.6 * x; }); want.set(n, sw ? sx / sw : n.x); });
    r.list.sort((x, y) => want.get(x) - want.get(y)); slotX(r);
  });
  let z = nZ - 9, y = 6.6, first = true;
  bands.forEach((g, gi) => {
    if (gi) { y += 0.8; z -= 1.4; }
    g.rows.forEach((r) => { if (!first) y += RISE; first = false; const d = Math.max(0, ...r.list.map((n) => n.d)); r.y = y; r.zc = z - d / 2; r.d = d; r.list.forEach((n) => { n.y = y; n.z = r.zc; }); z -= d + 1.6; });
  });
  const minZ = z, topY = y;
  bands.forEach((g) => g.rows.forEach((r, ri) => {
    const xl = Math.min(...r.list.map((n) => n.x - n.w / 2)) - 0.7, xr = Math.max(...r.list.map((n) => n.x + n.w / 2)) + 0.7;
    out.bands.push({ t: g.t, c: g.c, first: !ri, count: g.list.length, x: (xl + xr) / 2, y: r.y - 0.62, z: r.zc, w: xr - xl, d: r.d + 1.3, xl });
  }));
  show.forEach((n) => {
    out.decks.push({ id: n.id, x: n.x, y: n.y, z: n.z, w: n.w, d: n.d, sys: sysNs.includes(n) });
    n.items.forEach((it, k) => {
      const x = n.x - n.w / 2 + 1.15 + (k % COLS) * CELL, zz = n.z - n.d / 2 + 1.15 + Math.floor(k / COLS) * CELL, top = n.y + 0.12;
      let yy = top + 0.35, h = 1;
      if (it.t === 'svc') { const s = A.R[it.id]; h = svcH(s); yy = s.headless ? top + 0.42 : top + h / 2; }
      else if (it.t === 'gw') yy = top; else if (it.t === 'rt') yy = top + 0.12; else if (it.t === 'svclb') yy = top + 0.09;
      else if (it.t === 'app') yy = top + 0.68; else if (it.t === 'cert') yy = top + 0.52; else if (it.t === 'flux') yy = top + 0.26;
      out.items.push({ id: it.id, t: it.t, ns: n.id, x, y: yy, z: zz, h, top });
    });
  });
  /* the outside, and what traffic leaves for */
  const xmin = Math.min(-20, ...xs, ...show.map((n) => n.x - n.w / 2)), xmax = Math.max(20, ...xs, ...show.map((n) => n.x + n.w / 2)), curtZ = nZ + 10 + (hardware ? 0.5 : 0);
  const backZ = minZ - 7;
  out.ext = {
    curtZ, xmin, xmax, topY, backZ,
    addrs: A.ext.map((ip, i) => ({ id: 'addr:' + ip, x: xmin + 4 + i * 4, y: 5, z: curtZ - 3 })),
    cidrs: A.cidrs.map((c, i) => ({ id: 'ext:' + c, cidr: c, big: !c.endsWith('/32'), x: -((A.cidrs.length - 1) * 8) / 2 + i * 8, y: topY + 1.6 + (i % 2) * 2.4, z: backZ - (i % 2) * 2 })),
    public: { id: 'ext:public', x: Math.max(14, A.cidrs.length * 4 + 8), y: topY + 4.5, z: backZ - 9 },
    resolver: { id: 'ext:resolver', x: -Math.max(14, A.cidrs.length * 4 + 8), y: topY + 2, z: backZ - 3 },
    wan: { id: 'lab:router', x: 8, y: 2.6, z: curtZ },
  };
  out.switchZ = nZ + 6.5;
  out.bounds = { cx: (xmin + xmax) / 2, xmin, xmax, zmin: backZ - 12, zmax: curtZ, nZ, ytop: topY, span: Math.max(xmax - xmin, curtZ - backZ), minZ,
    rowW: (xs.length ? Math.max(...xs) - Math.min(...xs) : 0) + 8 };
  return out;
}
