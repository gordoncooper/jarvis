// The Network's layers: every name used anywhere exists, the presets make sense, the colors follow risk.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { EK, LENS, PRESET, START_LAYERS, BAD } from '../src/world/net.js';

const layers = Object.keys(EK);

test('presets, lenses and the starting layers only name real layers', () => {
  for (const [id, p] of Object.entries(PRESET)) for (const k of p.ks) assert.ok(EK[k], `preset ${id}: ${k}`);
  for (const l of LENS) for (const k of l.edges || []) assert.ok(EK[k], `lens ${l.id}: ${k}`);
  assert.deepEqual(Object.keys(START_LAYERS).sort(), layers.slice().sort());
});

test('Atlas starts on the Risks preset; None and All are what they say', () => {
  assert.deepEqual(layers.filter((k) => START_LAYERS[k]).sort(), PRESET.risk.ks.slice().sort());
  assert.deepEqual(PRESET.none.ks, []);
  assert.deepEqual(PRESET.all.ks.sort(), layers.slice().sort());
});

test('colors follow risk: public addresses red, contained paths cool, broken its own red', () => {
  const rgb = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
  const warm = (h) => { const [r, , b] = rgb(h); return r > 200 && r > b; };
  const [r, g, b] = rgb(EK.net.c);
  assert.ok(r > 230 && g < 90 && b < 110, 'public addresses are red');
  for (const k of PRESET.risk.ks.filter((k) => k !== 'host')) assert.ok(warm(EK[k].c), `${k} is warm`);
  for (const k of ['back', 'reach', 'dnsq', 'ctl', 'mesh', 'phys']) assert.ok(!warm(EK[k].c), `${k} is cool`);
  assert.equal(new Set(Object.values(EK).map((e) => e.c)).size, layers.length, 'no two layers share a color');
  assert.ok(!Object.values(EK).some((e) => e.c === BAD));
});
