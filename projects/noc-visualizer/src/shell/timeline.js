// shell/timeline.js: the last five minutes of every machine as one heat strip, and a playhead.
//
// One row per device, one column per second, colored by the metric the world shows (CPU, temperature,
// network, power). Drag across it and the whole world replays that moment: LEDs, heat pads, bars,
// labels and the inspector all read the telemetry at the playhead (store.at). Double-click, or Live,
// returns to now.
import { rampRGB, esc, clamp } from '../core/util.js';

const fmt = (s) => { s = Math.max(0, Math.round(s)); return `−${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`; };

/** rows() → [{ id, key, name }]; value(m, i, mode) → 0..1 for device metrics m at history index i. */
export function createTimeline(el, store, { rows, value, describe, mode, onSelect }) {
  el.innerHTML = `<div class="tlh"><b>Last 5 minutes</b><small class="tlm"></small><small class="tls"></small></div>
  <div class="plot"><div class="names"></div><div class="cvw"><canvas></canvas><div class="head live"></div><div class="hov" hidden></div></div>
  <div class="ax"><span>−5:00</span><span>−4:00</span><span>−3:00</span><span>−2:00</span><span>−1:00</span><span>now</span></div></div>
  <div class="side"><button class="btn sm" type="button" data-tl="live" aria-pressed="true" title="Back to now (End)">Live</button><div class="steps"><button class="btn sm" type="button" data-tl="back" title="Step back 5 s (,)" aria-label="Step back 5 seconds">‹ 5s</button><button class="btn sm" type="button" data-tl="fwd" title="Step forward 5 s (.)" aria-label="Step forward 5 seconds">5s ›</button></div></div>`;
  const cv = el.querySelector('canvas'), cvw = el.querySelector('.cvw'), head = el.querySelector('.head'), hov = el.querySelector('.hov'), names = el.querySelector('.names');
  const off = document.createElement('canvas');
  let R = [], n = 0, dirty = true;

  const hist = () => { const m = store.metrics; if (!m) return 0; const d = Object.values(m.dev)[0]; return d ? (d.h.cpu || d.h.tput).length : 0; };
  function draw() {
    const m = store.metrics;
    R = rows();
    const md = mode();
    el.querySelector('.tlm').textContent = m ? `${describe(md)} · one row per machine` : 'No telemetry for this cluster';
    names.innerHTML = R.map((r) => `<button type="button" data-id="${esc(r.id)}" aria-current="${store.sel === r.id}" title="${esc(r.name)}">${esc(r.name)}</button>`).join('');
    const W = cvw.clientWidth, H = cvw.clientHeight, pr = Math.min(devicePixelRatio || 1, 2);
    if (!W || !H) return;
    cv.width = Math.round(W * pr); cv.height = Math.round(H * pr);
    const g = cv.getContext('2d');
    g.fillStyle = '#0b1018'; g.fillRect(0, 0, cv.width, cv.height);
    n = hist();
    if (!m || !n || !R.length) { head.hidden = true; return; }
    off.width = n; off.height = R.length;
    const ox = off.getContext('2d'), img = ox.createImageData(n, R.length);
    R.forEach((r, j) => {
      const d = m.dev[r.key];
      for (let i = 0; i < n; i++) {
        const o = (j * n + i) * 4, x = d ? value(d, i, md) : null;
        if (x == null) { img.data[o] = 20; img.data[o + 1] = 26; img.data[o + 2] = 36; img.data[o + 3] = 255; continue; }
        const [a, b, c] = rampRGB(x), k = 0.35 + 0.65 * clamp(x * 1.6, 0, 1);       // quiet seconds stay dark
        img.data[o] = a * k; img.data[o + 1] = b * k; img.data[o + 2] = c * k; img.data[o + 3] = 255;
      }
    });
    ox.putImageData(img, 0, 0);
    g.imageSmoothingEnabled = false;
    const rh = cv.height / R.length, gap = Math.max(1, Math.round(pr * 1.5));
    names.style.visibility = H / R.length >= 8.5 ? '' : 'hidden';
    names.style.fontSize = Math.min(10, H / R.length - 1) + 'px';
    R.forEach((r, j) => g.drawImage(off, 0, j, n, 1, 0, Math.round(j * rh), cv.width, Math.max(1, Math.round(rh) - gap)));
    placeHead();
    dirty = false;
  }
  function placeHead() {
    const m = store.metrics; head.hidden = !m || !n;
    if (head.hidden) { el.querySelector('.tls').textContent = 'Nothing to replay yet'; return; }
    const live = store.playT == null, i = live ? n - 1 : clamp(n - 1 - (m.t - store.playT), 0, n - 1);
    head.style.left = (i / Math.max(1, n - 1)) * cvw.clientWidth + 'px';
    head.classList.toggle('live', live);
    head.dataset.t = live ? '' : fmt(m.t - store.playT);
    el.querySelector('[data-tl=live]').setAttribute('aria-pressed', String(live));
    el.querySelector('[data-tl=fwd]').disabled = live;
    el.querySelector('.tls').textContent = live ? 'Drag across it to replay' : `Replaying ${fmt(m.t - store.playT)} · the world shows that moment`;
  }
  const colAt = (e) => { const r = cvw.getBoundingClientRect(); return clamp(Math.round(((e.clientX - r.left) / r.width) * (n - 1)), 0, n - 1); };
  const rowAt = (e) => { const r = cvw.getBoundingClientRect(); return clamp(Math.floor(((e.clientY - r.top) / r.height) * R.length), 0, R.length - 1); };
  const seek = (e) => { const m = store.metrics; if (!m || !n) return; const i = colAt(e); store.setPlay(i >= n - 1 ? null : m.t - (n - 1 - i)); };
  let drag = false;
  cvw.addEventListener('pointerdown', (e) => { drag = true; cvw.setPointerCapture(e.pointerId); seek(e); });
  cvw.addEventListener('pointermove', (e) => {
    if (drag) seek(e);
    const m = store.metrics; if (!m || !n || !R.length) return;
    const i = colAt(e), r = R[rowAt(e)], d = m.dev[r.key], x = d ? value(d, i, mode(), true) : null;
    hov.hidden = false; hov.style.left = (i / Math.max(1, n - 1)) * cvw.clientWidth + 'px';
    hov.textContent = `${fmt(n - 1 - i)} · ${r.name}${x != null ? ' · ' + x : ''}`;
  });
  cvw.addEventListener('pointerup', () => { drag = false; });
  cvw.addEventListener('pointerleave', () => { hov.hidden = true; });
  cvw.addEventListener('dblclick', () => store.setPlay(null));
  el.addEventListener('click', (e) => {
    const b = e.target.closest('[data-tl]');
    if (b?.dataset.tl === 'live') store.setPlay(null);
    if (b?.dataset.tl === 'back') step(-5);
    if (b?.dataset.tl === 'fwd') step(5);
    const nm = e.target.closest('.names [data-id]'); if (nm) onSelect(nm.dataset.id);
  });
  function step(s) { const m = store.metrics; if (!m) return; store.setPlay((store.playT ?? m.t) + s); }
  new ResizeObserver(() => { dirty = true; draw(); }).observe(cvw);
  store.on('metrics', draw);
  store.on('playhead', placeHead);
  store.on('select', () => names.querySelectorAll('[data-id]').forEach((b) => b.setAttribute('aria-current', String(b.dataset.id === store.sel))));
  return { draw, step, get dirty() { return dirty; } };
}
