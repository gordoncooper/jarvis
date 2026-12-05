// Data in: parsing kubectl output, the analysis, the store's join of lab devices to nodes, telemetry.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { itemsOf, DUMP_COMMAND } from '../src/data/source.js';
import { analyze, isPrivate } from '../src/data/analyze.js';
import { sampleCluster } from '../src/data/sample-cluster.js';
import { SAMPLE_LAB } from '../src/data/sample-lab.js';
import { createSim, HISTORY } from '../src/data/sim.js';
import { createStore } from '../src/core/store.js';

test('itemsOf reads a List, an array, and documents back to back', () => {
  const pod = { kind: 'Pod', metadata: { name: 'a' } }, node = { kind: 'Node', metadata: { name: 'n' } };
  assert.equal(itemsOf(JSON.stringify({ kind: 'List', items: [pod, node] })).length, 2);
  assert.equal(itemsOf(JSON.stringify([pod, node])).length, 2);
  assert.equal(itemsOf(JSON.stringify(pod) + '\n' + JSON.stringify({ kind: 'List', items: [node] })).length, 2);
  assert.throws(() => itemsOf('not json'), /no Kubernetes objects/);
});

test('the dump command never reads Secrets', () => {
  assert.doesNotMatch(DUMP_COMMAND, /\bsecrets?\b/i);
});

test('analysis of a stock k3s cluster and of the sample', () => {
  const k3s = analyze(JSON.parse(fs.readFileSync(new URL('../tools/fixtures/k3s-default.json', import.meta.url))).items);
  assert.ok(k3s.nodes.length >= 1 && k3s.pods.length >= 1);
  assert.ok(k3s.detect.k3s && !k3s.detect.jarvis, 'a stock k3s cluster is k3s, not Jarvis');
  const A = analyze(sampleCluster().items);
  assert.equal(A.nodes.length, 7);
  assert.ok(A.pods.length > 20);
  assert.ok(A.detect.jarvis, 'the sample is a Jarvis cluster');
  for (const n of A.nodes) assert.match(n.id, /^node:/);
});

test('the store joins lab devices to cluster nodes by InternalIP', () => {
  const store = createStore();
  store.setCluster(sampleCluster().items, { kind: 'sample', name: 'test' });
  store.setLab(SAMPLE_LAB);
  const nodes = store.lab.devices.filter((d) => d.model === 'minipc-1l');
  assert.equal(nodes.length, 7);
  for (const d of nodes) { assert.match(d.id, /^node:/); assert.ok(d.nodeRec); }
  for (const d of store.lab.devices.filter((x) => x.model !== 'minipc-1l')) assert.equal(d.id, 'dev:' + d.key);
  assert.throws(() => store.setLab({ ...SAMPLE_LAB, schema: 'nope' }), /Invalid lab layout/);
  assert.throws(() => store.setCluster([]), /No Nodes or Pods/);
});

test('telemetry samples have the documented shape', () => {
  const sim = createSim(SAMPLE_LAB);
  let m; for (let i = 0; i < 3; i++) m = sim.tick();
  assert.equal(typeof m.t, 'number');
  assert.deepEqual(Object.keys(m.dev).sort(), SAMPLE_LAB.devices.map((d) => d.key).sort());
  for (const key of ['cpu', 'mem', 'temp', 'rx', 'tx', 'w']) assert.equal(typeof m.dev['node-1'][key], 'number');
  for (const key of ['cpu', 'temp', 'net', 'w']) assert.equal(m.dev['node-1'].h[key].length, HISTORY);
  assert.equal(m.dev.sw25.kind, 'switch');
  assert.ok(['off', '100m', '1g', '2.5g', 'fault'].includes(m.dev.sw25.ports['1'].link));
  for (const key of ['watts', 'cpu', 'ew']) assert.equal(typeof m.totals[key], 'number');
});

test('isPrivate tells private ranges from public ones', () => {
  for (const c of ['10.0.0.0/8', '10.42.1.0/24', '172.16.0.0/12', '192.168.50.21/32', '127.0.0.1']) assert.equal(isPrivate(c), true, c);
  for (const c of ['0.0.0.0/0', '8.8.8.8/32', '172.32.0.0/16', '10.0.0.0/7']) assert.equal(isPrivate(c), false, c);
});
