// Data in: parsing kubectl output, the analysis, the store's join of lab devices to nodes, telemetry.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { itemsOf, DUMP_COMMAND, createStatsAdapter } from '../src/data/source.js';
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

test('optional DRA GPUs, ValidatingAdmissionPolicies and VolSync backups are discovered', () => {
  const items = [
    { apiVersion: 'v1', kind: 'Node', metadata: { name: 'gpu-1' }, status: { addresses: [{ type: 'InternalIP', address: '192.0.2.7' }], conditions: [{ type: 'Ready', status: 'True' }] } },
    { apiVersion: 'v1', kind: 'Namespace', metadata: { name: 'app-llm' } },
    { apiVersion: 'v1', kind: 'Pod', metadata: { name: 'llm-0', namespace: 'app-llm' }, spec: { nodeName: 'gpu-1', containers: [{ name: 'c', image: 'img' }] }, status: { phase: 'Running', conditions: [{ type: 'Ready', status: 'True' }] } },
    { apiVersion: 'resource.k8s.io/v1', kind: 'ResourceSlice', metadata: { name: 'gpu-1-slice' }, spec: { nodeName: 'gpu-1', pool: { name: 'gpu-1' }, devices: [{ name: 'gpu-0', attributes: { type: { string: 'gpu' }, productName: { string: 'Test GPU 16G' }, driverVersion: { version: '580.1.0' } }, capacity: { memory: { value: '16311Mi' } } }] } },
    { apiVersion: 'resource.k8s.io/v1', kind: 'ResourceClaim', metadata: { name: 'llm-gpu', namespace: 'app-llm' }, status: { reservedFor: [{ resource: 'pods', name: 'llm-0' }], allocation: { devices: { results: [{ pool: 'gpu-1', device: 'gpu-0' }] } } } },
    { apiVersion: 'admissionregistration.k8s.io/v1', kind: 'ValidatingAdmissionPolicy', metadata: { name: 'app-file' } },
    { apiVersion: 'volsync.backube/v1alpha1', kind: 'ReplicationSource', metadata: { name: 'data', namespace: 'app-llm' }, spec: { sourcePVC: 'data' }, status: { lastSyncTime: '2026-01-01T00:00:00Z' } },
  ];
  const A = analyze(items);
  assert.equal(A.nodes[0].gpus.length, 1);
  assert.equal(A.nodes[0].gpus[0].product, 'Test GPU 16G');
  assert.equal(A.nodes[0].gpus[0].claimedBy.id, 'pod:app-llm/llm-0');
  assert.equal(A.pods[0].gpuClaim.product, 'Test GPU 16G');
  assert.equal(A.admitPolicies.length, 1);
  assert.equal(A.backups.length, 1);
});

test('createStatsAdapter converts raw /stats counters into Atlas telemetry, pod rates, switch load, and history', () => {
  const adapter = createStatsAdapter();
  const lab = {
    devices: [
      { key: 'n1', model: 'minipc-1l', name: 'Node 1' },
      { key: 'sw1', model: 'switch-8x2g5', name: 'Switch', capacityGbps: 8 },
    ],
    links: [{ a: ['n1', 'eth0'], b: ['sw1', '1'], speed: '2.5GbE' }],
    byNode: { 'node-a': { key: 'n1' } },
  };
  const s1 = adapter.push({
    t: 1000,
    intervalSeconds: 15,
    nodes: {
      'node-a': {
        ip: '192.0.2.1', ready: true, cores: 4, memBytes: 16 * 1024 ** 3,
        cpuTime: '2026-01-01T00:00:00Z', cpuNanoSeconds: 10_000_000_000, cpuUsageNanoCores: 1_000_000_000,
        memWorkingSetBytes: 8 * 1024 ** 3, fsUsedBytes: 25 * 1024 ** 3, fsCapacityBytes: 100 * 1024 ** 3,
        interfaces: [
          { name: 'eno1', rxBytes: 1_000_000, txBytes: 500_000 },
          { name: 'flannel.1', rxBytes: 200_000, txBytes: 100_000 },
        ],
        gpus: [{ product: 'Test GPU', memory: '16384Mi', driver: '580.1' }],
      },
    },
    pods: {
      'app-a/web-0': { node: 'node-a', cpuTime: '2026-01-01T00:00:00Z', cpuNanoSeconds: 1_000_000_000, cpuUsageNanoCores: 200_000_000, memWorkingSetBytes: 256 * 1024 ** 2, rxBytes: 100_000, txBytes: 50_000 },
    },
  }, { lab });
  assert.equal(s1.t, 1);
  assert.equal(s1.simulated, false);
  assert.equal(s1.dev.n1.cpu, 25);
  assert.equal(s1.dev.n1.mem, 50);
  assert.equal(s1.dev.n1.disk, 25);
  assert.equal(s1.dev.n1.gpu, true);
  assert.equal(s1.dev.n1.temp, null);
  assert.equal(s1.totals.watts, null);
  assert.equal(s1.pods['app-a/web-0'].cpu_m, 200);
  assert.equal(s1.pods['app-a/web-0'].mem_mi, 256);

  // 15 seconds later: +30s of CPU across 4 cores = 50% CPU; +187.5MB eno1 rx = 0.1 Gb/s; +37.5MB flannel = 0.02 Gb/s
  const s2 = adapter.push({
    t: 1015,
    intervalSeconds: 15,
    nodes: {
      'node-a': {
        ip: '192.0.2.1', ready: true, cores: 4, memBytes: 16 * 1024 ** 3,
        cpuTime: '2026-01-01T00:00:15Z', cpuNanoSeconds: 40_000_000_000, cpuUsageNanoCores: 2_000_000_000,
        memWorkingSetBytes: 8 * 1024 ** 3, fsUsedBytes: 25 * 1024 ** 3, fsCapacityBytes: 100 * 1024 ** 3,
        interfaces: [
          { name: 'eno1', rxBytes: 1_000_000 + 187_500_000, txBytes: 500_000 },
          { name: 'flannel.1', rxBytes: 200_000 + 37_500_000, txBytes: 100_000 },
        ],
        gpus: [{ product: 'Test GPU', memory: '16384Mi', driver: '580.1' }],
      },
    },
    pods: {
      'app-a/web-0': { node: 'node-a', cpuTime: '2026-01-01T00:00:15Z', cpuNanoSeconds: 4_000_000_000, cpuUsageNanoCores: 200_000_000, memWorkingSetBytes: 256 * 1024 ** 2, rxBytes: 100_000 + 187_500, txBytes: 50_000 },
    },
  }, { lab });
  assert.equal(s2.t, 16);
  assert.equal(s2.dev.n1.cpu, 50);
  assert.equal(s2.dev.n1.rx, 0.1);
  assert.equal(s2.totals.ew, 0.02);
  assert.equal(s2.dev.n1.h.cpu.length, 16);
  assert.equal(s2.dev.sw1.kind, 'switch');
  assert.equal(s2.dev.sw1.ports['1'].peer, 'n1');
  assert.ok(s2.dev.sw1.ports['1'].util > 0.03);
  assert.equal(s2.pods['app-a/web-0'].cpu_m, 200);
  assert.equal(s2.pods['app-a/web-0'].rx_kbps, 100);
});
