// data/lab.js: the lab layout contract (schema jarvis.lab/1) and its validator.
//
// The layout is the one piece Atlas cannot discover from Kubernetes: which box is which, what is cabled to
// which port, and where the router is. It comes from the operator, per env. Without it Atlas still works on
// any k3s cluster: nodes stand on the Floor as generic machines and the Hardware altitude is off.
// The full description is in docs/DATA.md; schema/jarvis.lab.v1.schema.json is the same contract as JSON Schema.

export const LAB_SCHEMA = 'jarvis.lab/1';
export const DEFAULT_NODE_MODEL = 'minipc-1';

/**
 * Known drop-in models and the ports a cable can plug into on each.
 * Shipped defaults are registered here; contributors and adopters can add more models
 * (e.g. minipc-2, switch-16p) by dropping a model folder into drop-ins/ (auto-loaded from
 * drop-ins/catalog.json) or calling registerModel().
 */
export const LAB_MODELS = {
  'minipc-1': { kind: 'node', label: 'Mini PC 1', ports: ['eth0'] },
  'switch-8x2g5': { kind: 'switch', label: '8-port 2.5G switch', ports: [1, 2, 3, 4, 5, 6, 7, 8].map((i) => `port_${i}`), maxPortSpeed: '2.5g' },
  'switch-8p': { kind: 'switch', label: '8-port gigabit switch', ports: [1, 2, 3, 4, 5, 6, 7, 8].map((i) => `port_${i}`), maxPortSpeed: '1g' },
};

const MODEL_ID = /^[a-z0-9][a-z0-9_-]{0,62}$/;

/** Register an additional hardware drop-in model so layouts and the 3D renderer recognize it. */
export function registerModel(id, spec) {
  if (typeof id !== 'string' || !MODEL_ID.test(id)) throw new Error(`Invalid model id ${JSON.stringify(id)}`);
  if (!spec || (spec.kind !== 'node' && spec.kind !== 'switch')) throw new Error(`Model "${id}": kind must be "node" or "switch"`);
  if (!Array.isArray(spec.ports) || !spec.ports.length) throw new Error(`Model "${id}": ports must be a non-empty array`);
  LAB_MODELS[id] = {
    kind: spec.kind,
    label: spec.label || spec.name || id,
    ports: [...spec.ports],
    ...(spec.maxPortSpeed ? { maxPortSpeed: spec.maxPortSpeed } : {}),
  };
  return LAB_MODELS[id];
}

/** Register every model listed in a drop-ins/catalog.json payload. */
export function registerCatalog(catalog) {
  const list = Array.isArray(catalog?.models) ? catalog.models : Array.isArray(catalog) ? catalog : [];
  for (const m of list) {
    if (m?.id && (m.kind === 'node' || m.kind === 'switch') && Array.isArray(m.ports) && m.ports.length) {
      registerModel(m.id, m);
    }
  }
}

export const modelSpec = (id) => LAB_MODELS[id] || null;
export const isNodeModel = (id) => (LAB_MODELS[id] ? LAB_MODELS[id].kind === 'node' : !/^switch/.test(id || ''));
export const isSwitchModel = (id) => (LAB_MODELS[id] ? LAB_MODELS[id].kind === 'switch' : /^switch/.test(id || ''));

export const LINK_KINDS = ['eth', 'uplink', 'wan'];
export const LINK_SPEEDS = ['100m', '1g', '2.5g', '5g', '10g'];
const KEY = /^[a-z0-9][a-z0-9_-]{0,62}$/i;
const IPV4 = /^(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}$/;

/**
 * Check a layout against jarvis.lab/1. Returns { ok, errors: [string] }; each error names the field
 * (devices[3].model, links[8].b[1]) and what is wrong. Atlas refuses a layout with errors rather than
 * drawing a lab that is not there.
 */
export function validateLab(lab) {
  const errors = [], err = (path, msg) => errors.push(`${path}: ${msg}`);
  if (!lab || typeof lab !== 'object' || Array.isArray(lab)) return { ok: false, errors: ['layout: expected an object'] };
  if (lab.schema !== LAB_SCHEMA) err('schema', `expected "${LAB_SCHEMA}", got ${JSON.stringify(lab.schema)}`);
  if (lab.name != null && typeof lab.name !== 'string') err('name', 'expected a string');
  if (lab.arrangement != null && lab.arrangement !== 'shelf-on-edge') err('arrangement', 'only "shelf-on-edge" is supported');
  const devices = Array.isArray(lab.devices) ? lab.devices : (err('devices', 'expected an array'), []);
  const links = Array.isArray(lab.links) ? lab.links : (err('links', 'expected an array'), []);

  const byKey = new Map(), ips = new Set();
  devices.forEach((d, i) => {
    const p = `devices[${i}]`;
    if (!d || typeof d !== 'object') return err(p, 'expected an object');
    if (typeof d.key !== 'string' || !KEY.test(d.key)) err(`${p}.key`, 'expected letters, digits, - or _ (1-63 characters)');
    else if (byKey.has(d.key)) err(`${p}.key`, `"${d.key}" is used twice`);
    else byKey.set(d.key, d);
    if (!LAB_MODELS[d.model]) err(`${p}.model`, `unknown model ${JSON.stringify(d.model)}; known: ${Object.keys(LAB_MODELS).join(', ')}`);
    if (d.name != null && typeof d.name !== 'string') err(`${p}.name`, 'expected a string');
    if (d.node != null) {
      if (typeof d.node !== 'object') err(`${p}.node`, 'expected { ip } or { name }');
      else {
        if (d.node.ip != null && !IPV4.test(d.node.ip)) err(`${p}.node.ip`, 'expected an IPv4 address');
        else if (d.node.ip) { if (ips.has(d.node.ip)) err(`${p}.node.ip`, `${d.node.ip} is used twice`); ips.add(d.node.ip); }
        if (d.node.name != null && typeof d.node.name !== 'string') err(`${p}.node.name`, 'expected a string');
      }
      if (LAB_MODELS[d.model]?.kind === 'switch') err(`${p}.node`, 'a switch is not a cluster node');
    }
    if (d.capacityGbps != null && !(typeof d.capacityGbps === 'number' && d.capacityGbps > 0)) err(`${p}.capacityGbps`, 'expected a positive number');
    if (d.extras != null) {
      if (!Array.isArray(d.extras)) err(`${p}.extras`, 'expected an array');
      else d.extras.forEach((x, k) => { if (!x || typeof x.name !== 'string') err(`${p}.extras[${k}].name`, 'expected a string'); });
    }
  });

  const used = new Map();
  const end = (path, e) => {
    if (!Array.isArray(e) || e.length !== 2) return err(path, 'expected [device key, port]'), null;
    const [key, port] = e, d = byKey.get(key);
    if (!d) return err(`${path}[0]`, `no device "${key}"`), null;
    const m = LAB_MODELS[d.model];
    if (m && !m.ports.includes(port)) return err(`${path}[1]`, `${d.model} has no port "${port}"; ports: ${m.ports.join(', ')}`), null;
    const u = `${key}/${port}`;
    if (used.has(u)) err(path, `${u} is already cabled (in ${used.get(u)})`);
    else used.set(u, path);
    return { d, m, port };
  };

  let wans = 0;
  links.forEach((l, i) => {
    const p = `links[${i}]`;
    if (!l || typeof l !== 'object') return err(p, 'expected an object');
    if (!LINK_KINDS.includes(l.kind)) err(`${p}.kind`, `expected one of ${LINK_KINDS.join(', ')}`);
    if (l.speed != null && !LINK_SPEEDS.includes(l.speed)) err(`${p}.speed`, `expected one of ${LINK_SPEEDS.join(', ')}`);
    const a = end(`${p}.a`, l.a);
    if (l.kind === 'wan') {
      wans++;
      if (l.b != null) err(`${p}.b`, 'a wan link has no b end (use peer for what is at the far end)');
      if (a?.m && a.m.kind !== 'switch') err(`${p}.a`, 'a wan link starts on a switch port');
      return;
    }
    const b = end(`${p}.b`, l.b);
    if (a && b && a.d.key === b.d.key) err(p, `links "${a.d.key}" to itself`);
    if (l.kind === 'eth' && a?.m && b?.m && !(a.m.kind === 'node' && b.m.kind === 'switch')) {
      err(p, 'an eth link runs from a node (a) to a switch port (b)');
    }
    if (l.kind === 'uplink' && a?.m && b?.m && !(a.m.kind === 'switch' && b.m.kind === 'switch')) {
      err(p, 'an uplink runs between two switches');
    }
  });
  if (wans > 1) err('links', `at most one wan link is supported (found ${wans})`);

  return { ok: errors.length === 0, errors };
}

/** Validate a layout or throw one Error listing every problem. */
export function assertLab(lab) {
  const r = validateLab(lab);
  if (!r.ok) {
    const e = new Error(`Invalid lab layout (${r.errors.length} problem${r.errors.length === 1 ? '' : 's'}):\n  ` + r.errors.join('\n  '));
    e.errors = r.errors;
    throw e;
  }
  return lab;
}
