// The lab layout contract: the sample passes, and each kind of mistake is named.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { validateLab, assertLab, LAB_MODELS, LAB_SCHEMA, registerModel } from '../src/data/lab.js';
import { SAMPLE_LAB } from '../src/data/sample-lab.js';

const copy = () => structuredClone(SAMPLE_LAB);
const errorsOf = (lab) => validateLab(lab).errors.join('\n');

test('the sample layout is valid', () => {
  assert.deepEqual(validateLab(SAMPLE_LAB), { ok: true, errors: [] });
});

test('not a layout at all', () => {
  assert.equal(validateLab(null).ok, false);
  assert.match(errorsOf({ schema: 'jarvis.lab/2', devices: [], links: [] }), /schema: expected "jarvis.lab\/1"/);
  assert.match(errorsOf({ schema: LAB_SCHEMA }), /devices: expected an array/);
});

test('devices: unknown model, duplicate key, duplicate IP, a switch as a node', () => {
  const a = copy(); a.devices[0].model = 'nuc';
  assert.match(errorsOf(a), /devices\[0\]\.model: unknown model "nuc"/);
  const b = copy(); b.devices[1].key = b.devices[0].key;
  assert.match(errorsOf(b), /devices\[1\]\.key: "node-1" is used twice/);
  const c = copy(); c.devices[1].node.ip = c.devices[0].node.ip;
  assert.ok(errorsOf(c).includes(`devices[1].node.ip: ${c.devices[0].node.ip} is used twice`));
  const d = copy(); d.devices.find((x) => x.key === 'sw25').node = { ip: '10.0.0.9' };
  assert.match(errorsOf(d), /a switch is not a cluster node/);
});

test('links: missing device, wrong port, a port cabled twice, wrong ends, two routers', () => {
  const a = copy(); a.links[0].b = ['sw9', 'port_1'];
  assert.match(errorsOf(a), /links\[0\]\.b\[0\]: no device "sw9"/);
  const b = copy(); b.links[0].b = ['sw25', 'port_9'];
  assert.match(errorsOf(b), /links\[0\]\.b\[1\]: switch-8x2g5 has no port "port_9"/);
  const c = copy(); c.links[1].b = ['sw25', 'port_1'];
  assert.match(errorsOf(c), /sw25\/port_1 is already cabled/);
  const d = copy(); d.links[0] = { kind: 'eth', a: ['sw25', 'port_1'], b: ['sw1g', 'port_3'], speed: '1g' };
  assert.match(errorsOf(d), /an eth link runs from a node \(a\) to a switch port \(b\)/);
  const e = copy(); e.links.push({ kind: 'wan', a: ['sw1g', 'port_3'], peer: 'Second router' });
  assert.match(errorsOf(e), /at most one wan link/);
});

test('assertLab throws one error listing every problem', () => {
  const a = copy(); a.devices[0].model = 'nuc'; a.links[0].speed = '40g';
  assert.throws(() => assertLab(a), (e) => /Invalid lab layout/.test(e.message) && /devices\[0\]\.model/.test(e.message) && /links\[0\]\.speed/.test(e.message) && e.errors.length >= 2);
  assert.equal(assertLab(SAMPLE_LAB), SAMPLE_LAB);
});

test('the JSON Schema describes the same models and ports', () => {
  const s = JSON.parse(fs.readFileSync(new URL('../schema/jarvis.lab.v1.schema.json', import.meta.url)));
  assert.equal(s.$id, LAB_SCHEMA);
  const modelRe = new RegExp(s.properties.devices.items.properties.model.pattern);
  for (const id of Object.keys(LAB_MODELS)) assert.match(id, modelRe);
  assert.deepEqual(s.properties.devices.items.properties.model.examples.sort(), Object.keys(LAB_MODELS).sort());
  const port = new RegExp(s.$defs.end.prefixItems[1].pattern);
  for (const m of Object.values(LAB_MODELS)) for (const p of m.ports) assert.match(p, port);
});

test('contributors can register additional hardware models such as minipc-2', () => {
  registerModel('minipc-2', { kind: 'node', label: 'Mini PC 2', ports: ['eth0', 'eth1'] });
  try {
    const custom = copy();
    custom.devices[0].model = 'minipc-2';
    custom.links[0].a = [custom.devices[0].key, 'eth1'];
    assert.deepEqual(validateLab(custom), { ok: true, errors: [] });
  } finally {
    delete LAB_MODELS['minipc-2'];
  }
});
