// data/source.js: where the store's data comes from.
//
// A source has two calls:  start(store) → Promise (first snapshot loaded),  stop().
// It fills the store with:
//   store.setCluster(items)   Kubernetes objects (a kubectl List's items); analyzed in data/analyze.js
//   store.setLab(layout)      the lab layout (jarvis.lab/1, validated), or null: no Hardware altitude
//   store.setMetrics(m)       telemetry, repeatedly (shape in data/sim.js)
// sampleSource() runs everything on example data. httpSource() is the contract a Jarvis backend
// would serve; it is a reference only, as no backend exists yet.
import { sampleCluster } from './sample-cluster.js';
import { SAMPLE_LAB } from './sample-lab.js';
import { createSim } from './sim.js';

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
 * Reference contract for a live backend (not wired to one yet):
 *   GET  <base>/cluster   → { items: [...] }        read-only service account, Secrets never included
 *   GET  <base>/lab       → jarvis.lab/1 or 404     the env's layout file
 *   GET  <base>/metrics   → text/event-stream of telemetry samples, one JSON per event
 */
export function httpSource(base) {
  const root = base.replace(/\/+$/, '');
  let es = null, etag = null, timer = null, stopped = false;
  async function loadCluster(store, { force = false, preserve = false } = {}) {
    const headers = (!force && etag) ? { 'If-None-Match': etag } : {};
    const url = root + '/cluster' + (force ? '?refresh=1' : '');
    const res = await fetch(url, { headers });
    if (res.status === 304) return false;
    if (!res.ok) throw new Error(`cluster fetch failed (HTTP ${res.status})`);
    etag = res.headers.get('ETag') || etag;
    const c = await res.json();
    store.setCluster(
      c.items,
      { kind: 'live', name: c.name || 'This cluster', fetchedAt: c.fetchedAt || new Date().toISOString(), ttlSeconds: c.ttlSeconds || 300 },
      { preserve },
    );
    return true;
  }
  return {
    kind: 'live',
    async start(store) {
      stopped = false; etag = null;
      await loadCluster(store, { preserve: false });
      const l = await fetch(root + '/lab');
      // a layout that does not validate is reported, and the cluster shows without the Hardware altitude
      try { store.setLab(l.ok ? await l.json() : null); } catch (e) { store.setLab(null); store.emit('error', e); }
      if (stopped) return;
      es = new EventSource(root + '/metrics');
      es.onmessage = (e) => { if (!store.paused) store.setMetrics(JSON.parse(e.data)); };
      es.addEventListener('cluster', () => {
        if (!stopped && !store.paused) loadCluster(store, { preserve: true }).catch((err) => store.emit('error', err));
      });
      // Safety-net periodic ETag check in case SSE reconnects across a snapshot rotation
      const pollMs = Math.max(30000, ((store.source?.ttlSeconds || 300) * 1000) / 2);
      timer = setInterval(() => {
        if (!stopped && !store.paused) loadCluster(store, { preserve: true }).catch(() => {});
      }, pollMs);
    },
    async refresh(store) {
      return loadCluster(store, { force: true, preserve: true });
    },
    stop() { stopped = true; es?.close(); es = null; clearInterval(timer); timer = null; },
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
  if (!out.length) throw new Error('no Kubernetes objects found');
  return out;
}

/** The one-line command that dumps what the analysis reads, on any k3s cluster. */
export const DUMP_COMMAND = 'for r in nodes namespaces pods services endpointslices networkpolicies ingresses events validatingwebhookconfigurations mutatingwebhookconfigurations apiservices gateways.gateway.networking.k8s.io httproutes.gateway.networking.k8s.io grpcroutes.gateway.networking.k8s.io tlsroutes.gateway.networking.k8s.io tcproutes.gateway.networking.k8s.io udproutes.gateway.networking.k8s.io gitrepositories.source.toolkit.fluxcd.io ocirepositories.source.toolkit.fluxcd.io helmrepositories.source.toolkit.fluxcd.io kustomizations.kustomize.toolkit.fluxcd.io helmreleases.helm.toolkit.fluxcd.io providers.notification.toolkit.fluxcd.io alerts.notification.toolkit.fluxcd.io certificates.cert-manager.io clusterissuers.cert-manager.io issuers.cert-manager.io ingressroutes.traefik.io ingressroutetcps.traefik.io ingressrouteudps.traefik.io apps.hosting.jarvis.io; do kubectl get "$r" -A -o json --show-managed-fields 2>/dev/null; done > cluster-net.json; kubectl -n kube-system get configmap coredns coredns-custom -o json 2>/dev/null >> cluster-net.json';
