// data/source.js: where the store's data comes from.
//
// A source has two calls:  start(store) → Promise (first snapshot loaded),  stop().
// It fills the store with:
//   store.setCluster(items)   Kubernetes objects (a kubectl List's items); analyzed in data/analyze.js
//   store.setLab(layout)      optional physical layout (jarvis.lab/1, validated), or null
//   store.setMetrics(m)       telemetry, repeatedly (shape in data/sim.js)
// sampleSource() runs everything on example data. httpSource() reads raw cluster topology and
// kubelet counters from core's cluster-read service and computes Atlas rates, history, switch
// port estimates, and alerts client-side.
import { sampleCluster } from './sample-cluster.js';
import { SAMPLE_LAB } from './sample-lab.js';
import { createSim, HISTORY } from './sim.js';
import { isSwitchModel, registerCatalog } from './lab.js';

const VIRTUAL_IFACE_RE = /^(lo|flannel|cni|veth|docker|tailscale|kube-ipvs|cilium|wg|virbr|br-|cali)/;
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

class Ring {
  constructor(n = HISTORY) { this.a = new Float32Array(n); this.n = n; this.len = 0; this.i = 0; }
  push(v, count = 1) {
    for (let k = 0; k < count; k++) {
      this.a[this.i] = v;
      this.i = (this.i + 1) % this.n;
      this.len = Math.min(this.len + 1, this.n);
    }
  }
  slice() {
    const o = new Array(this.len);
    for (let j = 0; j < this.len; j++) o[j] = Number(this.a[(this.i - this.len + j + this.n) % this.n].toFixed(2));
    return o;
  }
}

function parseLinkGbps(speed) {
  const s = String(speed || '').toLowerCase();
  if (s.includes('10g')) return 10;
  if (s.includes('2.5g')) return 2.5;
  if (s.includes('100m')) return 0.1;
  return 1;
}

function linkTag(speed) {
  const s = String(speed || '').toLowerCase();
  if (s.includes('2.5g')) return '2.5g';
  if (s.includes('100m')) return '100m';
  return '1g';
}

function sumInterfaces(ifaces, predicate) {
  let rx = 0, tx = 0, matched = 0;
  for (const iface of ifaces || []) {
    if (!iface?.name || !predicate(iface.name)) continue;
    rx += Number(iface.rxBytes || 0);
    tx += Number(iface.txBytes || 0);
    matched++;
  }
  return { rx, tx, matched };
}

/**
 * Pure adapter from cluster-read's raw GET /stats payload to Atlas's telemetry shape.
 * Computes per-node CPU/mem/disk/NIC rates, flannel east-west traffic, per-pod rates,
 * optional unmanaged-switch port utilization, alerts, and 5-minute history client-side.
 */
export function createStatsAdapter() {
  let tick = 0;
  let prevSampleT = null;
  const prevNodes = new Map();
  const prevPods = new Map();
  const nodeRings = new Map();
  const swRings = new Map();

  function getNodeRings(key) {
    let r = nodeRings.get(key);
    if (!r) { r = { cpu: new Ring(), mem: new Ring(), net: new Ring() }; nodeRings.set(key, r); }
    return r;
  }
  function getSwRings(key) {
    let r = swRings.get(key);
    if (!r) { r = { tput: new Ring() }; swRings.set(key, r); }
    return r;
  }

  return {
    push(raw, { cluster = null, lab = null } = {}) {
      const sampleT = Number(raw?.t || Math.floor(Date.now() / 1000));
      const interval = Math.max(1, Number(raw?.intervalSeconds || 15));
      const dt = prevSampleT != null && sampleT > prevSampleT ? sampleT - prevSampleT : interval;
      const step = prevSampleT == null ? 1 : clamp(Math.round(dt), 1, 60);
      tick += step;
      prevSampleT = sampleT;

      const dev = {};
      const alerts = {};
      let cpuSum = 0, cpuCount = 0, ewGbps = 0, physSumGbps = 0, hasFlannel = false;

      const rawNodes = raw?.nodes || {};
      for (const [nodeName, n] of Object.entries(rawNodes)) {
        const key = lab?.byNode?.[nodeName]?.key || nodeName;
        const prev = prevNodes.get(nodeName);
        const cores = Math.max(1, Number(n.cores || 1));
        const memBytes = Math.max(1, Number(n.memBytes || 1));
        const cpuNs = Number(n.cpuNanoSeconds || 0);
        const cpuTimeMs = n.cpuTime ? Date.parse(n.cpuTime) : NaN;
        const prevTimeMs = prev?.cpuTimeMs;
        const nodeDt = Number.isFinite(cpuTimeMs) && Number.isFinite(prevTimeMs) && cpuTimeMs > prevTimeMs
          ? (cpuTimeMs - prevTimeMs) / 1000
          : dt;

        let cpu = 0;
        if (prev && cpuNs >= prev.cpuNs && nodeDt > 0) {
          cpu = clamp(((cpuNs - prev.cpuNs) / (nodeDt * 1e9 * cores)) * 100, 0, 100);
        } else if (n.cpuUsageNanoCores) {
          cpu = clamp((Number(n.cpuUsageNanoCores) / (cores * 1e9)) * 100, 0, 100);
        }

        const mem = clamp((Number(n.memWorkingSetBytes || 0) / memBytes) * 100, 0, 100);
        const disk = Number(n.fsCapacityBytes || 0) > 0
          ? clamp((Number(n.fsUsedBytes || 0) / Number(n.fsCapacityBytes)) * 100, 0, 100)
          : null;

        let phys = sumInterfaces(n.interfaces, (name) => !VIRTUAL_IFACE_RE.test(name));
        if (!phys.matched) phys = sumInterfaces(n.interfaces, (name) => name !== 'lo');
        const fl = sumInterfaces(n.interfaces, (name) => name.startsWith('flannel'));

        let rx = 0, tx = 0;
        if (prev && nodeDt > 0) {
          if (phys.rx >= prev.physRx) rx = ((phys.rx - prev.physRx) * 8) / (nodeDt * 1e9);
          if (phys.tx >= prev.physTx) tx = ((phys.tx - prev.physTx) * 8) / (nodeDt * 1e9);
          if (fl.matched) {
            hasFlannel = true;
            const flRx = fl.rx >= prev.flRx ? ((fl.rx - prev.flRx) * 8) / (nodeDt * 1e9) : 0;
            const flTx = fl.tx >= prev.flTx ? ((fl.tx - prev.flTx) * 8) / (nodeDt * 1e9) : 0;
            ewGbps += flRx + flTx;
          }
        }
        physSumGbps += rx + tx;

        prevNodes.set(nodeName, { cpuNs, cpuTimeMs, physRx: phys.rx, physTx: phys.tx, flRx: fl.rx, flTx: fl.tx });

        const rings = getNodeRings(key);
        rings.cpu.push(cpu, step);
        rings.mem.push(mem, step);
        rings.net.push(rx + tx, step);

        const gpus = Array.isArray(n.gpus) ? n.gpus : [];
        dev[key] = {
          kind: 'node',
          cpu: Number(cpu.toFixed(1)),
          mem: Number(mem.toFixed(1)),
          disk: disk != null ? Number(disk.toFixed(1)) : null,
          temp: null,
          rx: Number(rx.toFixed(4)),
          tx: Number(tx.toFixed(4)),
          w: null,
          gpu: gpus.length > 0,
          gpus,
          h: { cpu: rings.cpu.slice(), mem: rings.mem.slice(), net: rings.net.slice() },
        };
        if (n.ready !== false) { cpuSum += cpu; cpuCount++; }
        else (alerts[key] ??= []).push({ sev: 'bad', t: `${nodeName} is NotReady` });
      }

      // Per-pod live CPU, memory, and network rates
      const pods = {};
      for (const [podKey, p] of Object.entries(raw?.pods || {})) {
        const prev = prevPods.get(podKey);
        const cpuNs = Number(p.cpuNanoSeconds || 0);
        const cpuTimeMs = p.cpuTime ? Date.parse(p.cpuTime) : NaN;
        const podDt = Number.isFinite(cpuTimeMs) && Number.isFinite(prev?.cpuTimeMs) && cpuTimeMs > prev.cpuTimeMs
          ? (cpuTimeMs - prev.cpuTimeMs) / 1000
          : dt;
        let cpuM = 0;
        if (prev && cpuNs >= prev.cpuNs && podDt > 0) {
          cpuM = ((cpuNs - prev.cpuNs) / (podDt * 1e6));
        } else if (p.cpuUsageNanoCores) {
          cpuM = Number(p.cpuUsageNanoCores) / 1e6;
        }
        const rxB = Number(p.rxBytes || 0);
        const txB = Number(p.txBytes || 0);
        const rxKbps = prev && rxB >= prev.rxB && podDt > 0 ? ((rxB - prev.rxB) * 8) / (podDt * 1000) : 0;
        const txKbps = prev && txB >= prev.txB && podDt > 0 ? ((txB - prev.txB) * 8) / (podDt * 1000) : 0;
        prevPods.set(podKey, { cpuNs, cpuTimeMs, rxB, txB });
        pods[podKey] = {
          cpu_m: Number(cpuM.toFixed(1)),
          mem_mi: Number((Number(p.memWorkingSetBytes || 0) / (1024 * 1024)).toFixed(1)),
          rx_kbps: Number(rxKbps.toFixed(1)),
          tx_kbps: Number(txKbps.toFixed(1)),
        };
      }

      // Optional unmanaged-switch port utilization derived from connected nodes
      if (lab?.devices && lab?.links) {
        for (const d of lab.devices) {
          if (!isSwitchModel(d.model)) continue;
          const cap = Number(d.capacityGbps || 8);
          const ports = {};
          let swSum = 0;
          for (const l of lab.links) {
            let swPort = null, peerKey = null;
            if (l.a?.[0] === d.key) { swPort = String(l.a[1]); peerKey = l.b?.[0]; }
            else if (l.b?.[0] === d.key) { swPort = String(l.b[1]); peerKey = l.a?.[0]; }
            if (!swPort) continue;
            const peer = peerKey ? dev[peerKey] : null;
            const speedGbps = parseLinkGbps(l.speed);
            const gbps = peer?.kind === 'node' ? (peer.rx + peer.tx) : 0;
            swSum += gbps;
            ports[swPort] = {
              link: linkTag(l.speed),
              util: Number(clamp(gbps / speedGbps, 0, 1).toFixed(3)),
              peer: peerKey || 'uplink',
            };
          }
          const tput = clamp((swSum / Math.max(0.1, cap)) * 100, 0, 100);
          const rings = getSwRings(d.key);
          rings.tput.push(tput, step);
          dev[d.key] = {
            kind: 'switch',
            tput: Number(tput.toFixed(1)),
            w: null,
            ports,
            h: { tput: rings.tput.slice() },
          };
        }
      }

      // Surface unhealthy pods per node as machine alerts
      if (cluster?.pods) {
        const badReasons = new Set(['CrashLoopBackOff', 'ImagePullBackOff', 'ErrImagePull', 'OOMKilled']);
        for (const p of cluster.pods) {
          if (p.svclb || !p.node) continue;
          if (p.phase === 'Failed' || badReasons.has(p.reason)) {
            const key = lab?.byNode?.[p.node.name]?.key || p.node.name;
            (alerts[key] ??= []).push({ sev: 'bad', t: `${p.ns}/${p.name}: ${p.reason || p.phase}` });
          }
        }
      }

      const ew = hasFlannel ? ewGbps : physSumGbps;
      return {
        t: tick,
        simulated: false,
        dev,
        pods,
        alerts,
        totals: {
          watts: null,
          cpu: Number((cpuCount ? cpuSum / cpuCount : 0).toFixed(1)),
          ew: Number(ew.toFixed(4)),
        },
        uplink: { util: Number(clamp(physSumGbps / 1.0, 0, 1).toFixed(3)) },
      };
    },
  };
}

export function sampleSource({ tickMs = 1000 } = {}) {
  let timer = null;
  return {
    kind: 'sample',
    async start(store) {
      store.setCluster(sampleCluster().items, { kind: 'sample', name: 'Sample: home lab' });
      store.setLab(SAMPLE_LAB);
      const sim = createSim(SAMPLE_LAB, { down: (key) => store.lab?.devices.find((d) => d.key === key)?.nodeRec?.ready === false });
      store.setMetrics(sim.tick());
      timer = setInterval(() => { if (!store.paused) store.setMetrics(sim.tick()); }, tickMs);
    },
    stop() { clearInterval(timer); },
  };
}

/**
 * Live backend source backed by core's cluster-read service:
 *   GET <base>/cluster   → { fetchedAt, ttlSeconds, items }  read-only, Secrets never included
 *   GET <base>/stats     → raw kubelet node/pod counters + DRA GPU inventory (polled every ~15s)
 *   GET ./lab.json       → optional jarvis.lab/1 served by Atlas itself (404 when unconfigured)
 */
export function httpSource(base, { labUrl = './lab.json', catalogUrl = './drop-ins/catalog.json' } = {}) {
  const root = base.replace(/\/+$/, '');
  let clusterEtag = null, statsEtag = null, clusterTimer = null, statsTimer = null, stopped = false;
  let adapter = createStatsAdapter();

  async function loadCluster(store, { force = false, preserve = false } = {}) {
    const headers = (!force && clusterEtag) ? { 'If-None-Match': clusterEtag } : {};
    const url = root + '/cluster' + (force ? '?refresh=1' : '');
    const res = await fetch(url, { headers });
    if (res.status === 304) return false;
    if (!res.ok) throw new Error(`cluster fetch failed (HTTP ${res.status})`);
    clusterEtag = res.headers.get('ETag') || clusterEtag;
    const c = await res.json();
    store.setCluster(
      c.items,
      { kind: 'live', name: c.name || 'This cluster', fetchedAt: c.fetchedAt || new Date().toISOString(), ttlSeconds: c.ttlSeconds || 300 },
      { preserve },
    );
    return true;
  }

  async function loadStats(store) {
    if (stopped || store.paused) return null;
    const headers = statsEtag ? { 'If-None-Match': statsEtag } : {};
    const res = await fetch(root + '/stats', { headers });
    if (res.status === 304) return null;
    if (!res.ok) return null;
    statsEtag = res.headers.get('ETag') || statsEtag;
    const raw = await res.json();
    if (stopped || store.paused) return raw;
    store.setMetrics(adapter.push(raw, { cluster: store.cluster, lab: store.lab }));
    return raw;
  }

  return {
    kind: 'live',
    async start(store) {
      stopped = false;
      clusterEtag = null;
      statsEtag = null;
      adapter = createStatsAdapter();
      await loadCluster(store, { preserve: false });
      try {
        const cat = await fetch(catalogUrl);
        if (cat.ok && (cat.headers.get('Content-Type') || '').includes('json')) registerCatalog(await cat.json());
      } catch { /* catalog is optional */ }
      try {
        const l = await fetch(labUrl);
        const ct = l.headers.get('Content-Type') || '';
        store.setLab(l.ok && ct.includes('json') ? await l.json() : null);
      } catch (e) {
        store.setLab(null);
        store.emit('error', e);
      }
      if (stopped) return;
      const firstStats = await loadStats(store).catch(() => null);
      if (stopped) return;
      const statsMs = Math.max(5000, ((firstStats?.intervalSeconds || 15) * 1000));
      statsTimer = setInterval(() => {
        loadStats(store).catch(() => {});
      }, statsMs);
      const pollMs = Math.max(30000, ((store.source?.ttlSeconds || 300) * 1000) / 2);
      clusterTimer = setInterval(() => {
        if (!stopped && !store.paused) loadCluster(store, { preserve: true }).catch(() => {});
      }, pollMs);
    },
    async refresh(store) {
      return loadCluster(store, { force: true, preserve: true });
    },
    stop() {
      stopped = true;
      clearInterval(statsTimer); statsTimer = null;
      clearInterval(clusterTimer); clusterTimer = null;
    },
  };
}

/** Kubernetes objects from pasted or dropped text: a List, an array, or several JSON documents back to back. */
export function itemsOf(text) {
  const out = [];
  const add = (j) => { if (Array.isArray(j)) j.forEach(add); else if ((j && j.kind === 'List') || (j && Array.isArray(j.items))) (j.items || []).forEach(add); else if (j && j.kind) out.push(j); };
  const t = text.trim();
  try { add(JSON.parse(t)); return out; } catch { /* several documents */ }
  let depth = 0, start = -1, inS = false, escp = false;
  for (let i = 0; i < t.length; i++) {
    const c = t[i];
    if (inS) { if (escp) escp = false; else if (c === '\\') escp = true; else if (c === '"') inS = false; continue; }
    if (c === '"') inS = true;
    else if (c === '{') { if (!depth) start = i; depth++; }
    else if (c === '}') { depth--; if (!depth && start >= 0) { add(JSON.parse(t.slice(start, i + 1))); start = -1; } }
  }
  if (!out.length) throw new Error('That holds no Kubernetes objects (expected a kubectl -o json List, an array, or objects).');
  return out;
}

/**
 * The kubectl command the welcome screen gives to users who want to read their own cluster without a server.
 * It deliberately omits Secrets (and only reads the two CoreDNS ConfigMaps, not ConfigMaps cluster-wide).
 */
export const DUMP_COMMAND = [
  'kubectl get nodes,namespaces,pods,services,endpointslices,networkpolicies,ingresses,events,\\',
  '  validatingwebhookconfigurations,mutatingwebhookconfigurations,validatingadmissionpolicies,apiservices,\\',
  '  gateways,httproutes,grpcroutes,tlsroutes,tcproutes,udproutes,\\',
  '  gitrepositories,ocirepositories,helmrepositories,kustomizations,helmreleases,providers,alerts,\\',
  '  certificates,issuers,clusterissuers,ingressroutes,ingressroutetcps,ingressrouteudps,\\',
  '  apps.hosting.jarvis.io,resourceslices,resourceclaims,replicationsources -A -o json > cluster.json',
  'kubectl -n kube-system get cm coredns coredns-custom -o json >> cluster.json 2>/dev/null || true',
].join('\n');
