// Jarvis Atlas: the lab and its network as one world at three altitudes. This is the public API: an app
// mounts Atlas into one of its own elements, feeds it data (or lets a source do that), drives it, listens to
// it, and takes it down again. docs/INTEGRATION.md walks through it; src/atlas.d.ts has the types.
//
//   import { mountAtlas } from '@jarvis/atlas';
//   import '@jarvis/atlas/atlas.css';
//   const atlas = mountAtlas(document.querySelector('#atlas'), { source: 'https://cluster.example/api/atlas' });
//   atlas.on('select', ({ id, info }) => …);
//   await atlas.ready;
//   atlas.setAltitude('network'); atlas.select('node:node-3', { fly: true });
//   atlas.destroy();
import { createShell, NO_SOURCE } from './shell/shell.js';
import { sampleSource, httpSource, itemsOf, DUMP_COMMAND } from './data/source.js';
import { validateLab, assertLab, LAB_SCHEMA, LAB_MODELS, DEFAULT_NODE_MODEL, registerModel, registerCatalog, modelSpec } from './data/lab.js';
import { setDropInRoot } from './core/assets.js';
import { ALTS, METRICS, NET_LENSES } from './world/atlas.js';

export const VERSION = '0.1.0';
export { sampleSource, httpSource, itemsOf, DUMP_COMMAND, validateLab, assertLab, LAB_SCHEMA, LAB_MODELS, DEFAULT_NODE_MODEL, registerModel, registerCatalog, modelSpec };

/** The three altitudes, lowest first. */
export const ALTITUDES = ALTS.map((a) => a.id);
/** What the machines can be colored by on Hardware and the Floor. */
export const MODES = METRICS.map((m) => m.id);
/** The Network altitude's lenses. */
export const LENSES = NET_LENSES.map((l) => l.id);

const DEFAULTS = {
  source: 'sample',        // 'sample' | a backend URL (string) | a source object { start(store), stop() } | null
  keys: 'focus',           // 'focus': while the pointer is over Atlas or focus is inside it · 'global' · 'none'
  hash: false,             // keep the altitude and lens in location.hash (#network-exposure)
  view: null,              // where to start: { altitude, lens, mode }
  chrome: 'full',          // 'full': Atlas's own panels · 'bare': only the world, for an app with its own panels
  dataDialog: true,        // let the user load a kubectl dump from a file (stays in the tab)
  storage: 'local',        // where preferences live (X-ray): 'local' (localStorage), false (memory), or { get, set }
  storageKey: 'jarvis.atlas.',
  assetsBase: null,        // where the drop-in models are served (default: ./drop-ins/ next to the page)
  pixelRatio: 0,           // a fixed render scale, or 0 for the device's
  debug: false,            // window.__atlas = { store, stage, W } for the console and tests
};

/**
 * Build Atlas inside root (an element the host sizes; Atlas fills it) and start its data source.
 * Returns the controller. One Atlas per element; destroy() frees the element again.
 */
export function mountAtlas(root, options = {}) {
  if (!root || root.nodeType !== 1) throw new TypeError('mountAtlas: root must be an element');
  if (root.__atlas) throw new Error('mountAtlas: this element already holds an Atlas; destroy() it first');
  const o = { ...DEFAULTS, ...options };
  if (o.assetsBase) setDropInRoot(o.assetsBase);

  const listeners = {};
  const emit = (ev, d) => listeners[ev]?.forEach((fn) => { try { fn(d); } catch (e) { console.error(e); } });
  const shell = createShell(root, { ...o, source: sourceOf(o.source), prefs: prefsOf(o), onError: (e) => emit('error', e) });
  const { store, world: W, actions } = shell;
  const alt = () => ALTITUDES[W.st.alt];

  store.on('select', ({ id, from }) => emit('select', { id, from, info: id ? describe(id) : null }));
  store.on('hover', (id) => emit('hover', { id, info: id ? describe(id) : null }));
  store.on('world', ({ what }) => {
    if (what === 'built') emit('built', { altitude: alt(), hasLab: W.hasLab });
    if (what === 'alt') emit('altitude', { altitude: alt() });
    if (what === 'lens') emit('lens', { lens: W.st.lens });
  });
  store.on('data', ({ what }) => emit('data', { what, source: { ...store.source } }));
  store.on('metrics', (m) => emit('metrics', { t: m?.t ?? null }));
  store.on('error', (e) => emit('error', e));
  shell.started.catch(() => {});      // reported through 'error' and the stage's message; ready rejects too

  /** What an id is: { id, kind, name }. kind is a Kubernetes kind ('Node', 'Pod', 'Service', …), 'Device' for a
      lab box, 'Path' for a path or cable, 'Destination' for something outside the cluster. */
  function describe(id) {
    const r = W.A?.R?.[id], d = store.device(id);
    if (r) return { id, kind: r.kind, name: r.name ?? r.short ?? id, namespace: r.ns ?? null };
    if (d) return { id, kind: 'Device', name: d.name ?? d.key, model: d.model };
    if (/^(phys\||seg:|edge:)/.test(id)) { const a = W.arcOf?.(id); return { id, kind: 'Path', name: W.tip?.(id) || (a && W.linkName(a)) || id }; }
    if (/^(ext:|lab:|cidr:)/.test(id)) return { id, kind: 'Destination', name: W.tip?.(id) || id };
    return { id, kind: 'Unknown', name: id };
  }

  const api = {
    version: VERSION,
    root,
    /** Resolves once the world is first built (data and models in); rejects if the source cannot start. */
    ready: null,
    /** A snapshot of what Atlas shows. */
    get state() {
      const st = W.st;
      return {
        altitude: alt(), lens: st.lens, mode: st.mode, colorBy: st.colorBy, layers: { ...st.layers },
        xray: st.xray, labels: st.labels, selection: store.sel, paused: !!store.paused, replaying: store.playT != null,
        built: !!W.built, hasLab: !!W.hasLab, source: { ...store.source },
      };
    },

    /* ----- where Atlas looks ----- */
    /** 'hardware' | 'floor' | 'network' (or 0, 1, 2). */
    setAltitude: (a) => actions.setAltitude(a),
    /** A Network lens (LENSES); goes up to the Network if needed. */
    setLens: (id) => actions.setLens(id),
    /** What Hardware and the Floor color the machines by (MODES). */
    setMode: (m) => actions.setMode(m),
    /** Turn Network layers on or off: { lb: true, net: false }. */
    setLayers: (layers) => actions.setLayers(layers),
    /** A layer preset: 'none' | 'risk' | 'openings' | 'inside' | 'platform' | 'all'. */
    setPreset: (name) => actions.setPreset(name),
    /** Color the Network by 'kind' | 'health' | 'policy' | 'maker'. */
    setColorBy: (c) => actions.setColorBy(c),
    setXray: (on) => actions.setXray(on),
    setLabels: (on) => actions.setLabels(on),
    setEffects: (on) => actions.setEffects(on),
    /** Atlas's own panels (chrome 'full'): hide or show them, like the \ key. */
    setPanels: (show) => actions.setPanels(show),
    /** Select an id (or null). { fly: true } also flies the camera to it. */
    select: (id, opts) => actions.select(id, opts),
    flyTo: (id) => actions.flyTo(id),
    resetView: () => actions.reset(),
    /** Blink a machine blue at every altitude (again to stop). */
    locate: (id) => actions.locate(id),
    back: () => actions.back(),
    forward: () => actions.forward(),
    /** Pause or resume live telemetry; replay(null) returns to live, replay(t) shows telemetry time t. */
    setPaused: (p) => actions.setPaused(p),
    replay: (t) => store.setPlay(t),
    describe,

    /* ----- data, when the host feeds it (source: null) or replaces the source ----- */
    /** Kubernetes objects (a kubectl List's items, Secrets never needed). Throws if they hold no Nodes or Pods. */
    loadCluster: (items, { name = 'This cluster' } = {}) => store.setCluster(items, { kind: 'api', name }),
    /** The lab layout (jarvis.lab/1), or null for none. Throws, listing every problem, if it does not validate. */
    setLab: (layout) => store.setLab(layout),
    /** One telemetry sample (docs/DATA.md). */
    pushMetrics: (sample) => store.setMetrics(sample),
    /** Swap the data source (same forms as the source option). */
    setSource: (s) => actions.setSource(sourceOf(s)),

    /* ----- events and life ----- */
    /** Events: 'built', 'select', 'hover', 'altitude', 'lens', 'data', 'metrics', 'error'. Returns an unsubscribe. */
    on(ev, fn) { (listeners[ev] ??= new Set()).add(fn); return () => listeners[ev].delete(fn); },
    /** Re-measure after the host moved or resized panels around Atlas (resizes of the root are seen already). */
    resize: () => actions.layout(),
    openSearch: () => actions.openSearch(),
    openHelp: () => actions.openHelp(),
    destroy() { shell.destroy(); for (const k in listeners) delete listeners[k]; delete root.__atlas; },

    /** Internals for tooling: not a stable API. */
    get internals() { return { store, stage: shell.stage, world: W }; },
  };
  api.ready = Promise.all([shell.started, shell.built]).then(() => api);
  api.ready.catch(() => {});          // a host that never awaits it hears of failures through 'error'
  root.__atlas = api;
  return api;
}

function sourceOf(s) {
  if (s === 'sample') return sampleSource();
  if (s == null || s === 'none') return NO_SOURCE;
  if (typeof s === 'string') return httpSource(s.replace(/\/$/, ''));
  if (typeof s.start === 'function') return s;
  throw new TypeError('mountAtlas: source must be "sample", a URL, a source object, or null');
}

function prefsOf({ storage, storageKey }) {
  if (storage && typeof storage.get === 'function') return storage;
  const mem = new Map();
  if (storage !== 'local') return { get: (k) => mem.get(k) ?? null, set: (k, v) => mem.set(k, v) };
  return {
    get(k) { try { return localStorage.getItem(storageKey + k); } catch { return mem.get(k) ?? null; } },
    set(k, v) { try { localStorage.setItem(storageKey + k, v); } catch { mem.set(k, v); } },
  };
}
