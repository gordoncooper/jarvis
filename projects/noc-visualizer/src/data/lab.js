// data/lab.js: the lab layout contract (schema jarvis.lab/1) and its validator.
//
// The layout is the one piece Atlas cannot discover from Kubernetes: which box is which, what is cabled to
// which port, and where the router is. It comes from the operator, per env. Without it Atlas still works on
// any k3s cluster: nodes stand on the Floor as generic machines and the Hardware altitude is off.
// The full description is in docs/DATA.md; schema/jarvis.lab.v1.schema.json is the same contract as JSON Schema.

export const LAB_SCHEMA = 'jarvis.lab/1';

/** The models Atlas can draw (its drop-in objects), and the ports a cable can plug into on each. */
export const LAB_MODELS = {
  'minipc-1l': { kind: 'node', ports: ['eth0'] },
  'switch-8x2g5': { kind: 'switch', ports: [1, 2, 3, 4, 5, 6, 7, 8].map((i) => `port_${i}`) },
  'switch-8p': { kind: 'switch', ports: [1, 2, 3, 4, 5, 6, 7, 8].map((i) => `port_${i}`) },
};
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
    if (used.has(u)) err(`${path}`, `${u} is already cabled (${used.get(u)})`); else used.set(u, path);
    return d;
  };
  links.forEach((l, i) => {
    const p = `links[${i}]`;
    if (!l || typeof l !== 'object') return err(p, 'expected an object');
    if (!LINK_KINDS.includes(l.kind)) err(`${p}.kind`, `expected one of ${LINK_KINDS.join(', ')}`);
    if (l.speed != null && !LINK_SPEEDS.includes(l.speed)) err(`${p}.speed`, `expected one of ${LINK_SPEEDS.join(', ')}`);
    const A = end(`${p}.a`, l.a);
    if (l.kind === 'wan') {
      if (l.b != null) err(`${p}.b`, 'a wan link has no far device: name it with peer');
      if (l.peer != null && typeof l.peer !== 'string') err(`${p}.peer`, 'expected a string');
      return;
    }
    const B = end(`${p}.b`, l.b);
    const kindOf = (d) => LAB_MODELS[d?.model]?.kind;
    if (l.kind === 'eth' && A && B && !(kindOf(A) === 'node' && kindOf(B) === 'switch')) err(p, 'an eth link runs from a node (a) to a switch port (b)');
    if (l.kind === 'uplink' && A && B && !(kindOf(A) === 'switch' && kindOf(B) === 'switch')) err(p, 'an uplink runs between two switches');
  });
  if (links.filter((l) => l?.kind === 'wan').length > 1) err('links', 'at most one wan link (the router)');
  return { ok: errors.length === 0, errors };
}

/** validateLab, throwing one Error that lists every problem. */
export function assertLab(lab) {
  const r = validateLab(lab);
  if (!r.ok) throw Object.assign(new Error('Invalid lab layout:\n  ' + r.errors.join('\n  ')), { errors: r.errors });
  return lab;
}
