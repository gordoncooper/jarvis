// shell/widgets.js: the interface's small HTML pieces: list rows, the inspector card, its tiles and
// sparklines, copy buttons.
import { esc, wb, clamp, STATUS_TEXT } from '../core/util.js';

/** A clickable list row: data-go carries the id to select. */
export const row = (id, t, sub, m, sev) =>
  `<button class="row" type="button" data-go="${esc(id)}">${sev ? `<span class="sev ${sev}"></span>` : ''}<span class="t">${esc(t)}${sub ? `<small>${esc(sub)}</small>` : ''}</span>${m ? `<span class="m">${esc(m)}</span>` : ''}</button>`;

/**
 * The inspector card for a selection.
 * card = { kind, title, status:{s,t}, made, actions:[{act,t,pressed}], tiles:[{k,v,u,spark,max,color}],
 *          rows:[[k,v]], sections:[{h,html}], cmd }
 */
export function cardHTML(c) {
  const st = c.status ? `<span class="st ${c.status.s}">${esc(c.status.t ?? STATUS_TEXT[c.status.s] ?? c.status.s)}</span>` : '';
  return `<div class="card-k"><span>${esc(c.kind || '')}</span><button class="x" type="button" data-act="close" aria-label="Clear selection">×</button></div>
  <div class="ih"><h2>${wb(c.title)}</h2>${st}</div>
  ${c.made ? `<p class="made">${esc(c.made)}</p>` : ''}
  ${c.actions?.length ? `<div class="acts">${c.actions.map((a) => `<button class="btn sm" type="button" data-act="${esc(a.act)}"${a.pressed != null ? ` aria-pressed="${a.pressed}"` : ''}>${esc(a.t)}</button>`).join('')}</div>` : ''}
  ${c.tiles?.length ? `<div class="tiles">${tilesHTML(c.tiles)}</div>` : ''}
  ${c.rows?.length ? `<dl class="kv">${c.rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('')}</dl>` : ''}
  ${(c.sections || []).map((s) => `<h3 class="sh">${esc(s.h)}</h3>${s.html}`).join('')}
  ${c.cmd ? `<div class="cmd"><code>${esc(c.cmd)}</code><button class="btn sm" type="button" data-act="copy">Copy</button></div>` : ''}`;
}

/** The inside of a card's .tiles block (also used to refresh numbers without rebuilding the card). */
export const tilesHTML = (tiles) => tiles.map((t, i) => `<div class="tile${t.wide ? ' wide' : ''}"><small>${esc(t.k)}${t.sub ? `<span>${esc(t.sub)}</span>` : ''}</small><b class="num">${esc(t.v)}<em>${esc(t.u || '')}</em></b>${t.spark ? `<canvas data-spark="${i}"></canvas>` : ''}</div>`).join('');

/** Draw the sparklines of a card that cardHTML put in `root`. */
export function drawSparks(root, c) {
  root.querySelectorAll('canvas[data-spark]').forEach((cv) => {
    const t = c.tiles[+cv.dataset.spark], s = t.spark;
    const W = cv.clientWidth, H = cv.clientHeight, pr = Math.min(devicePixelRatio || 1, 2);
    if (!W || !s?.length) return;
    cv.width = W * pr; cv.height = H * pr;
    const g = cv.getContext('2d'); g.scale(pr, pr);
    const max = t.max ?? Math.max(1e-6, ...s), n = s.length;
    const px = (i) => (i / Math.max(1, n - 1)) * W, py = (v) => H - 1 - (clamp(v / max, 0, 1)) * (H - 3);
    g.beginPath(); g.moveTo(0, H);
    for (let i = 0; i < n; i++) g.lineTo(px(i), py(s[i]));
    g.lineTo(W, H); g.closePath();
    const col = t.color || '#4fd8ff';                     // any CSS color
    g.fillStyle = col; g.globalAlpha = 0.16; g.fill(); g.globalAlpha = 1;
    g.beginPath(); for (let i = 0; i < n; i++) i ? g.lineTo(px(i), py(s[i])) : g.moveTo(0, py(s[0]));
    g.strokeStyle = col; g.lineWidth = 1.3; g.stroke();
  });
}

export function copyText(btn, text) {
  navigator.clipboard.writeText(text).then(() => (btn.textContent = 'Copied'), () => (btn.textContent = 'Copy failed'));
}
