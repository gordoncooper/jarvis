// Types for Jarvis Atlas's public API (src/index.js). The data contracts are described in docs/DATA.md.

export const VERSION: string;
export type Altitude = 'hardware' | 'floor' | 'network';
export type Mode = 'cpu' | 'temp' | 'net' | 'power';
export type Lens = 'combined' | 'exposure' | 'reach' | 'egress' | 'dns' | 'control' | 'health' | 'jarvis';
export type Preset = 'none' | 'risk' | 'openings' | 'inside' | 'platform' | 'all';
export type ColorBy = 'kind' | 'health' | 'policy' | 'maker';
/** Network layers (each a kind of path). */
export type Layer =
  | 'in' | 'lb' | 'np' | 'host' | 'web' | 'back'          // into the cluster
  | 'reach' | 'dnsq'                                       // inside
  | 'open' | 'net' | 'lan' | 'pull' | 'fwd' | 'src' | 'alert' | 'acme'   // out of the cluster
  | 'ctl' | 'hook' | 'mesh' | 'phys';                      // platform
export const ALTITUDES: Altitude[];
export const MODES: Mode[];
export const LENSES: Lens[];

/* ---------------- data ---------------- */

/** A Kubernetes object as kubectl returns it (only what the analysis reads is required). */
export interface KubeObject { apiVersion?: string; kind: string; metadata: { name: string; namespace?: string; [k: string]: unknown }; [k: string]: unknown }

/** The lab layout, schema jarvis.lab/1 (docs/DATA.md, schema/jarvis.lab.v1.schema.json). */
export interface LabLayout {
  schema: 'jarvis.lab/1';
  name?: string;
  arrangement?: 'shelf-on-edge';
  devices: LabDevice[];
  links: LabLink[];
}
export interface LabDevice {
  key: string;
  /** Drop-in model id (built-in: 'minipc-1', 'switch-8x2g5', 'switch-8p'; custom models may also be registered). */
  model: string;
  name?: string;
  /** Matches the device to a cluster node: by InternalIP, else by name (default: the key). */
  node?: { ip?: string; name?: string };
  capacityGbps?: number;
  extras?: { kind?: string; via?: string; name: string }[];
}
export interface LabLink {
  kind: 'eth' | 'uplink' | 'wan';
  /** [device key, port]: eth0 on a mini PC, port_1 … port_8 on a switch. */
  a: [string, string];
  /** The far end (not for wan). */
  b?: [string, string];
  /** wan only: what the far end is ('Router / LAN'). */
  peer?: string;
  speed?: '100m' | '1g' | '2.5g' | '5g' | '10g';
}

/** One telemetry sample. Device keys are the layout's. History arrays hold the last 300 seconds, oldest first. */
export interface Telemetry {
  t: number;
  simulated?: boolean;
  dev: Record<string, NodeMetrics | SwitchMetrics>;
  alerts?: Record<string, { sev: 'warn' | 'bad'; t: string }[]>;
  totals: { watts: number; cpu: number; ew: number };
  uplink?: { util: number };
}
export interface NodeMetrics {
  kind: 'node';
  cpu: number; mem: number; temp: number; rx: number; tx: number; w: number;   // %, %, °C, Gb/s, Gb/s, W
  gpu?: boolean;
  /** net: rx + tx, Gb/s */
  h: { cpu: ArrayLike<number>; temp: ArrayLike<number>; net: ArrayLike<number>; w: ArrayLike<number> };
}
export interface SwitchMetrics {
  kind: 'switch';
  tput: number; w: number;                                                      // %, W
  /** By port number ('1' … '8'): link state, utilization 0–1, and the device key at the other end. */
  ports: Record<string, { link: 'off' | '100m' | '1g' | '2.5g' | 'fault'; util: number; peer?: string }>;
  h: { tput: ArrayLike<number>; w: ArrayLike<number> };
}

/** Where data comes from. start() fills the store and resolves once the first snapshot is in. */
export interface AtlasSource {
  kind: string;
  start(store: AtlasStore): Promise<void>;
  stop(): void;
}
/** What a source may call. */
export interface AtlasStore {
  setCluster(items: KubeObject[], source?: { kind: string; name: string }): void;
  setLab(layout: LabLayout | null): void;
  setMetrics(sample: Telemetry | null): void;
  readonly paused: boolean;
  emit(event: 'error', error: Error): void;
}

export function sampleSource(opts?: { tickMs?: number }): AtlasSource;
/** The reference backend contract: GET <base>/cluster, GET <base>/lab, GET <base>/metrics (event stream). */
export function httpSource(base: string): AtlasSource;
/** Kubernetes objects from text: a List, an array, or several JSON documents back to back. */
export function itemsOf(text: string): KubeObject[];
/** The read-only kubectl line that dumps what Atlas reads, on any k3s cluster. Never reads Secrets. */
export const DUMP_COMMAND: string;
export const LAB_SCHEMA: 'jarvis.lab/1';
export const LAB_MODELS: Record<string, { kind: 'node' | 'switch'; ports: string[] }>;
export function validateLab(layout: unknown): { ok: boolean; errors: string[] };
/** validateLab, throwing one Error (with .errors) that lists every problem. */
export function assertLab(layout: unknown): LabLayout;

/* ---------------- mounting ---------------- */

export interface AtlasOptions {
  /** 'sample' (default), a backend base URL, a source object, or null to feed data through the controller. */
  source?: 'sample' | string | AtlasSource | null;
  /** Keyboard shortcuts: 'focus' (default; while the pointer is over Atlas or focus is inside it), 'global', 'none'. */
  keys?: 'focus' | 'global' | 'none';
  /** Keep the altitude and lens in location.hash (#network-exposure). Default false. */
  hash?: boolean;
  /** Where to start. */
  view?: { altitude?: Altitude | 0 | 1 | 2; lens?: Lens; mode?: Mode };
  /** 'full' (default): Atlas's own panels and timeline · 'bare': only the world. */
  chrome?: 'full' | 'bare';
  /** Let the user load a kubectl dump from a file (it stays in the tab). Default true. */
  dataDialog?: boolean;
  /** Where preferences live: 'local' (default, localStorage), false (memory), or your own store. */
  storage?: 'local' | false | { get(key: string): string | null; set(key: string, value: string): void };
  /** Key prefix in localStorage. Default 'jarvis.atlas.'. */
  storageKey?: string;
  /** Where the drop-in models are served (the dist/lib/drop-ins folder). Default ./drop-ins/ next to the page. */
  assetsBase?: string;
  /** A fixed render scale, or 0 (default) for the device's. */
  pixelRatio?: number;
  /** Expose window.__atlas for the console and tests. */
  debug?: boolean;
}

export interface AtlasInfo { id: string; kind: string; name: string; namespace?: string | null; model?: string }
export interface AtlasState {
  altitude: Altitude; lens: Lens; mode: Mode; colorBy: ColorBy; layers: Record<Layer, 0 | 1>;
  xray: boolean; labels: boolean; selection: string | null; paused: boolean; replaying: boolean;
  built: boolean; hasLab: boolean; source: { kind: string; name: string };
}
export interface AtlasEvents {
  built: { altitude: Altitude; hasLab: boolean };
  select: { id: string | null; from?: string; info: AtlasInfo | null };
  hover: { id: string | null; info: AtlasInfo | null };
  altitude: { altitude: Altitude };
  lens: { lens: Lens };
  data: { what: 'cluster' | 'lab'; source: { kind: string; name: string } };
  metrics: { t: number | null };
  error: Error;
}

export interface Atlas {
  readonly version: string;
  readonly root: HTMLElement;
  /** Resolves once the world is first built; rejects if the source cannot start. */
  readonly ready: Promise<Atlas>;
  readonly state: AtlasState;
  setAltitude(a: Altitude | 0 | 1 | 2): void;
  setLens(lens: Lens): void;
  setMode(mode: Mode): void;
  setLayers(layers: Partial<Record<Layer, boolean>>): void;
  setPreset(name: Preset): void;
  setColorBy(c: ColorBy): void;
  setXray(on: boolean): void;
  setLabels(on: boolean): void;
  setEffects(on: boolean): void;
  setPanels(show: boolean): void;
  select(id: string | null, opts?: { fly?: boolean }): void;
  flyTo(id: string): void;
  resetView(): void;
  locate(id: string): void;
  back(): void;
  forward(): void;
  setPaused(paused: boolean): void;
  /** Replay telemetry time t, or null for live. */
  replay(t: number | null): void;
  describe(id: string): AtlasInfo;
  loadCluster(items: KubeObject[], opts?: { name?: string }): void;
  setLab(layout: LabLayout | null): void;
  pushMetrics(sample: Telemetry): void;
  setSource(source: AtlasOptions['source']): Promise<void>;
  on<E extends keyof AtlasEvents>(event: E, fn: (detail: AtlasEvents[E]) => void): () => void;
  resize(): void;
  openSearch(): void;
  openHelp(): void;
  destroy(): void;
  /** Not a stable API. */
  readonly internals: { store: unknown; stage: unknown; world: unknown };
}

export function mountAtlas(root: HTMLElement, options?: AtlasOptions): Atlas;
