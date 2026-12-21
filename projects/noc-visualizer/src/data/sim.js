// data/sim.js: simulated telemetry for the example lab, one sample per second.
//
// The shape is the contract a real source fills (node_exporter, kube-state-metrics, SNMP or the node side
// for unmanaged switches, the inference server's own metrics); docs/DATA.md describes it in full:
//   { t, simulated, dev: { <device key>: DeviceMetrics }, alerts: { <device key>: [{ sev, t }] },
//     totals: { watts, cpu, ew }, uplink: { util } }
//   node:   { kind:'node', cpu, mem, temp, rx, tx, w, gpu?, h:{ cpu, temp, net, w } }   (%, %, °C, Gb/s, Gb/s, W)
//   switch: { kind:'switch', tput, w, ports:{ <n>: { link, util, peer } }, h:{ tput, w } }
// h holds the last HISTORY seconds, oldest first, for sparklines and the timeline's replay.
import { isNodeModel, isSwitchModel } from './lab.js';

export const HISTORY = 300;

class Ring {
  constructor(n = HISTORY) { this.a = new Float32Array(n); this.n = n; this.len = 0; this.i = 0; }
  push(v) { this.a[this.i] = v; this.i = (this.i + 1) % this.n; this.len = Math.min(this.len + 1, this.n); }
  last() { return this.len ? this.a[(this.i - 1 + this.n) % this.n] : 0; }
  slice(m = this.n) { const k = Math.min(m, this.len), o = new Float32Array(k); for (let j = 0; j < k; j++) o[j] = this.a[(this.i - k + j + this.n) % this.n]; return o; }
}
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

/** layout: jarvis.lab/1. down(key) → true for a node the cluster reports NotReady. */
export function createSim(layout, { seed = 0x5eed1ab, down = () => false } = {}) {
  let s0 = seed;
  const rnd = () => { s0 |= 0; s0 = (s0 + 0x6d2b79f5) | 0; let t = Math.imul(s0 ^ (s0 >>> 15), 1 | s0); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  const gauss = () => Math.sqrt(-2 * Math.log(rnd() + 1e-9)) * Math.cos(6.2832 * rnd());
  const nodes = layout.devices.filter((d) => isNodeModel(d.model)).map((d, i) => ({
    key: d.key, i, gpu: !!d.extras?.some((x) => x.kind === 'egpu'),
    s: { cpu: 20 + rnd() * 20, mu: 30, job: 0, mem: 40, memBase: rnd() * 12, temp: 45 },
    h: { cpu: new Ring(), mem: new Ring(), temp: new Ring(), rx: new Ring(), tx: new Ring(), w: new Ring() },
  }));
  const switches = layout.devices.filter((d) => isSwitchModel(d.model)).map((d) => ({ key: d.key, cap: d.capacityGbps || 8, h: { tput: new Ring(), w: new Ring() } }));
  const portsOf = (key) => layout.links.filter((l) => l.a[0] === key || l.b?.[0] === key);
  const up = new Ring(), hold = {};
  let t = 0;

  function step() {
    t++;
    let ew = 0, watts = 0, cpuSum = 0;
    for (const n of nodes) {
      const s = n.s;
      if (down(n.key)) {
        s.cpu = 0; s.temp += 0.05 * (26 - s.temp);
        for (const k of ['cpu', 'mem', 'rx', 'tx', 'w']) n.h[k].push(0);
        n.h.temp.push(s.temp); continue;
      }
      if (--s.job <= 0) {
        const heavy = rnd() < (n.gpu ? 0.5 : 0.32);
        s.mu = heavy ? 68 + rnd() * 31 : 8 + rnd() * 34; s.job = 15 + rnd() * (heavy ? 90 : 160);
      }
      s.cpu = clamp(s.cpu + 0.16 * (s.mu - s.cpu) + gauss() * 3.4, 1, 100);
      s.mem = clamp(s.mem + 0.03 * (28 + s.memBase + s.cpu * 0.42 - s.mem) + gauss() * 0.35, 8, 99);
      s.temp = clamp(s.temp + 0.07 * (35 + s.cpu * 0.5 - s.temp) + gauss() * 0.25, 30, 100);
      const rx = clamp(2.5 * (0.03 + 0.74 * s.cpu / 100) * (0.85 + 0.3 * rnd()), 0.002, 2.37);
      const tx = clamp(rx * (0.38 + 0.22 * Math.sin(t / 37 + n.i)), 0.002, 2.37);
      const w = 8.5 + s.cpu * 0.47 + (n.gpu ? 18 + s.cpu * 1.1 : 0) + gauss() * 0.35;
      n.h.cpu.push(s.cpu); n.h.mem.push(s.mem); n.h.temp.push(s.temp); n.h.rx.push(rx); n.h.tx.push(tx); n.h.w.push(w);
      ew += rx + tx; watts += w; cpuSum += s.cpu;
    }
    const u = clamp(0.05 + ew * 0.045 + (rnd() < 0.02 ? 0.4 : 0) * rnd(), 0, 0.97);
    up.push(u * 100);
    for (const sw of switches) {
      const tp = sw.key === 'sw25' ? clamp(ew / sw.cap * 100, 0, 100) : clamp(u * 22 + 2, 0, 100);
      sw.h.tput.push(tp); sw.h.w.push(3 + tp * 0.06); watts += sw.h.w.last();
    }
    return { ew, watts, cpu: cpuSum / Math.max(1, nodes.length) };
  }

  // One rule per condition, with a hold time, like an alerting rule's `for:`.
  function rule(key, id, cond, forS, sev, text, out) {
    const k = key + id;
    hold[k] = cond ? (hold[k] || 0) + 1 : 0;
    if (hold[k] >= forS) (out[key] ??= []).push({ sev, t: text() });
  }

  function sample(tot) {
    const dev = {}, alerts = {};
    for (const n of nodes) {
      const s = n.s, rx = n.h.rx.last(), tx = n.h.tx.last(), net = n.h.rx.slice(), txs = n.h.tx.slice();
      for (let i = 0; i < net.length; i++) net[i] += txs[i];
      dev[n.key] = { kind: 'node', cpu: n.h.cpu.last(), mem: n.h.mem.last(), temp: s.temp, rx, tx, w: n.h.w.last(), gpu: n.gpu,
        h: { cpu: n.h.cpu.slice(), temp: n.h.temp.slice(), net, w: n.h.w.slice() } };
      rule(n.key, 'cpu', s.cpu > 90, 20, 'warn', () => `CPU saturated: ${Math.round(s.cpu)}% for ${hold[n.key + 'cpu']}s`, alerts);
      rule(n.key, 'temp', s.temp > 83.5, 12, 'bad', () => `Thermal throttling risk: ${s.temp.toFixed(1)} °C`, alerts);
      rule(n.key, 'mem', s.mem > 85, 15, 'warn', () => `Memory pressure: ${Math.round(s.mem)}% used`, alerts);
    }
    for (const sw of switches) {
      const ports = {};
      for (const l of portsOf(sw.key)) {
        const mine = l.a[0] === sw.key ? l.a[1] : l.b[1], other = l.a[0] === sw.key ? l.b?.[0] : l.a[0], p = +mine.split('_')[1];
        const nd = dev[other];
        const util = nd ? (nd.rx + nd.tx) / 5 : up.last() / 100;
        ports[p] = { link: other && nd?.cpu === 0 && down(other) ? 'off' : l.speed, util, peer: other || l.peer };
      }
      dev[sw.key] = { kind: 'switch', tput: sw.h.tput.last(), w: sw.h.w.last(), ports, h: { tput: sw.h.tput.slice(), w: sw.h.w.slice() } };
    }
    rule('sw1g', 'up', up.last() > 85, 5, 'warn', () => `Uplink near capacity: ${Math.round(up.last())}% of 1 Gb/s`, alerts);
    return { t, simulated: true, dev, alerts, totals: tot, uplink: { util: up.last() / 100 } };
  }

  // Backfill a few minutes so sparklines open full.
  for (let k = 0; k < HISTORY - 1; k++) step();
  return { tick() { return sample(step()); } };
}
