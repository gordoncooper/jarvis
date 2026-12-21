// core/store.js: the one place the world and the interface read from.
//
// Holds the data snapshot (cluster objects and their analysis, the lab layout, live metrics), joins lab
// devices to Kubernetes nodes, and carries the selection, hover, located machines and the replay playhead.
//
// Ids are global and the same at every altitude:
//   node:<k8s name>   a cluster node; a lab device matched to it uses this id too
//   dev:<layout key>  a lab device with no cluster node (switches, a NAS outside k3s, …)
//   pod:/svc:/ns:/…   cluster objects, as data/analyze.js names them
//
// Events (store.on(name, fn) → off): 'data' ({ what: 'cluster' | 'lab' }), 'metrics' (each telemetry sample),
// 'playhead', 'select' ({ id, from }), 'hover' (id), 'locate' (id), 'world' (from the world: { what: 'built' |
// 'alt' | 'lens' }), 'error' (a source's non-fatal problem).
import { analyze } from '../data/analyze.js';
import { assertLab } from '../data/lab.js';

export function createStore() {
  const fns = {};
  const S = {
    cluster: null,        // analysis of the cluster objects (data/analyze.js); null until loaded
    items: null,          // the raw objects it came from
    lab: null,            // the lab layout (jarvis.lab/1) with devices joined to nodes
    metrics: null,        // the latest telemetry (data/sim.js shape)
    source: { kind: 'sample', name: 'Sample: home lab' },
    sel: null, hover: null,
    located: new Set(),
    on(ev, fn) { (fns[ev] ??= new Set()).add(fn); return () => fns[ev].delete(fn); },
    /** One listener's failure must not stop the others (or the data flow that emitted it): report it and go on. */
    emit(ev, d) { fns[ev]?.forEach((fn) => { try { fn(d); } catch (e) { (globalThis.reportError || console.error)(e); } }); },

    /** Load cluster objects (a kubectl List's items). Throws if they hold no nodes or pods. */
    setCluster(items, source, { preserve = false } = {}) {
      const A = analyze(items);
      if (!A.nodes.length && !A.pods.length) throw new Error('No Nodes or Pods in what was loaded');
      const prevSel = preserve ? S.sel : null;
      S.items = items; S.cluster = A;
      if (source) S.source = source;
      S.join();
      if (prevSel && (A.R[prevSel] || S.lab?.byId?.[prevSel])) S.sel = prevSel;
      else S.sel = null;
      S.emit('data', { what: 'cluster', preserve });
      if (!preserve) S.select(null);
    },
    /** Load the lab layout (jarvis.lab/1), or null for none. Throws, listing every problem, if it is not valid. */
    setLab(layout) { if (layout) assertLab(layout); S.lab = layout ? { ...layout, devices: layout.devices.map((d) => ({ ...d })) } : null; S.join(); S.emit('data', { what: 'lab' }); },
    setMetrics(m) { S.metrics = m; S.emit('metrics', m); },

    /** Match lab devices to cluster nodes by InternalIP, then by name. */
    join() {
      if (!S.lab) return;
      const A = S.cluster;
      S.lab.byId = {}; S.lab.byNode = {};
      for (const d of S.lab.devices) {
        const m = d.node || {}, n = A && ((m.ip && A.nodeByIp[m.ip]) || A.nodes.find((x) => x.name === (m.name ?? d.key) || x.short === (m.name ?? d.key)));
        d.nodeRec = n || null;
        d.id = n ? n.id : 'dev:' + d.key;
        S.lab.byId[d.id] = d;
        if (n) S.lab.byNode[n.name] = d;
      }
    },
    device(id) { return S.lab?.byId[id] ?? null; },
    /** The lab device a cluster node runs on, if the layout has it. */
    deviceOfNode(name) { return S.lab?.byNode[name] ?? null; },
    /** Telemetry for a device key ('node-3', 'sw25'), or null. */
    m(key) { return S.metrics?.dev[key] ?? null; },

    /** The timeline's playhead: null is live, otherwise the telemetry time (metrics.t) being shown. */
    playT: null,
    setPlay(t) { S.playT = t == null || !S.metrics || t >= S.metrics.t ? null : Math.max(S.metrics.t - (S.metrics.dev[Object.keys(S.metrics.dev)[0]]?.h.cpu?.length ?? 1) + 1, Math.round(t)); S.emit('playhead', S.playT); },
    /** Telemetry for a device key at the playhead (live when the playhead is null). */
    at(key) {
      const m = S.metrics?.dev[key];
      if (!m || S.playT == null) return m ?? null;
      const H = m.h, n = (H.cpu || H.tput).length, i = Math.max(0, Math.min(n - 1, n - 1 - (S.metrics.t - S.playT)));
      if (m.kind === 'node') {
        const net = H.net ? H.net[i] : 0;
        return {
          ...m,
          cpu: H.cpu ? H.cpu[i] : m.cpu,
          mem: H.mem ? H.mem[i] : m.mem,
          temp: H.temp ? H.temp[i] : (m.temp ?? null),
          rx: net * 0.62,
          tx: net * 0.38,
          w: H.w ? H.w[i] : (m.w ?? null),
        };
      }
      return { ...m, tput: H.tput ? H.tput[i] : m.tput, w: H.w ? H.w[i] : (m.w ?? null) };
    },

    /**
     * One state for a device or node, used at every altitude to light the objects the same way:
     * 'locate' (blue blink), 'down' (NotReady or unreachable), 'bad' (critical), 'warn', 'ok'.
     */
    status(id) {
      const d = S.device(id), n = S.cluster?.R[id], key = d?.key;
      const why = [];
      let s = 'ok';
      if (n && n.kind === 'Node') {
        if (!n.ready) { s = 'down'; why.push({ sev: 'bad', t: 'Node is not Ready' }); }
        if (n.netUn) { s = 'down'; why.push({ sev: 'bad', t: 'NetworkUnavailable' }); }
      }
      for (const a of (key && S.metrics?.alerts?.[key]) || []) {
        why.push(a);
        if (s === 'ok' || (s === 'warn' && a.sev === 'bad')) s = a.sev;
      }
      return { s: S.located.has(id) ? 'locate' : s, base: s, why };
    },
    toggleLocate(id) { if (!id) return; S.located.has(id) ? S.located.delete(id) : S.located.add(id); S.emit('locate', id); },

    select(id, opts = {}) { S.sel = id || null; S.emit('select', { id: S.sel, ...opts }); },
    setHover(id) { if (id !== S.hover) { S.hover = id; S.emit('hover', id); } },
  };
  return S;
}
