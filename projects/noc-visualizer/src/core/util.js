// core/util.js: small helpers shared by the world and the interface (no DOM): escaping, numbers, the
// status words and the utilization ramp.
export const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
/** Escape, and allow line breaks after . / : so long hostnames wrap. */
export const wb = (v) => esc(v).replace(/([./:])/g, '$1<wbr>');
export const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

/* status words */
export const STATUS_TEXT = { ok: 'OK', warn: 'WARN', bad: 'CRITICAL', down: 'DOWN', locate: 'LOCATING' };

/* utilization ramp: green → amber → orange → red */
const RAMP = [[0, [61, 220, 132]], [0.5, [255, 194, 51]], [0.75, [255, 138, 31]], [1, [255, 77, 94]]];
export function rampRGB(x) {
  x = clamp(x, 0, 1);
  for (let i = 1; i < RAMP.length; i++) if (x <= RAMP[i][0]) {
    const [a, ca] = RAMP[i - 1], [b, cb] = RAMP[i], t = (x - a) / (b - a);
    return ca.map((v, k) => Math.round(v + (cb[k] - v) * t));
  }
  return RAMP.at(-1)[1];
}
export const rampCSS = (x) => `rgb(${rampRGB(x).join(',')})`;
export const rampGradient = () => `linear-gradient(90deg,${[0, 0.5, 0.75, 1].map(rampCSS).join(',')})`;
