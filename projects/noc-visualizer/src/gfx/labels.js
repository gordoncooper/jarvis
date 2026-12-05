// gfx/labels.js: HTML labels over the canvas. Placed by priority; one that would overlap a higher one,
// or a panel, is hidden (the selected and hovered ones always show).
import * as THREE from 'three';

export function createLabels(el, camera, canvas) {
  let LB = [];
  const v = new THREE.Vector3();
  return {
    /** at() → Vector3 | null; show() → bool; prio: 0 highest … 6; ax/ay: CSS translate anchor ('-50%', '-100%'). */
    add(id, html, { cls = '', at, show = () => true, prio = 5, ax = '-50%', ay = '-100%' }) {
      const b = document.createElement('button'); b.type = 'button'; b.className = 'lb ' + cls; b.innerHTML = html; b.dataset.id = id; b.style.display = 'none'; el.append(b);
      const l = { id, el: b, at, show, prio, ax, ay, w: 0, h: 0 }; LB.push(l); return l;
    },
    clear(filter) { LB = LB.filter((l) => { if (!filter || filter(l)) { l.el.remove(); return false; } return true; }); },
    get list() { return LB; },
    resetSizes() { LB.forEach((l) => (l.w = 0)); },
    /** blockers: [{x,y,w,h}] in canvas pixels (panels floating over the stage). */
    place({ sel, hover, dim, blockers = [] }) {
      const W = canvas.clientWidth, H = canvas.clientHeight, cand = [], placed = blockers.slice();
      for (const l of LB) {
        const pinned = l.id === sel || l.id === hover;
        if (!(pinned || l.show())) { if (l.el.style.display !== 'none') l.el.style.display = 'none'; continue; }
        const p = l.at(); if (!p) { l.el.style.display = 'none'; continue; }
        v.copy(p).project(camera);
        if (v.z > 1 || Math.abs(v.x) > 1.15 || Math.abs(v.y) > 1.15) { l.el.style.display = 'none'; continue; }
        cand.push({ l, x: (v.x + 1) / 2 * W, y: (1 - v.y) / 2 * H, z: v.z, p: pinned ? -1 : l.prio });
      }
      cand.sort((a, b) => a.p - b.p || a.z - b.z);
      for (const c of cand) {
        const l = c.l, e = l.el;
        if (e.style.display === 'none') e.style.display = '';
        e.classList.toggle('sel', l.id === sel); e.classList.toggle('dim', !!dim && !dim.has(l.id));
        if (!l.w) { l.w = e.offsetWidth; l.h = e.offsetHeight; }
        const hit = (b) => placed.some((q) => b.x < q.x + q.w - 1 && q.x < b.x + b.w - 1 && b.y < q.y + q.h - 1 && q.y < b.y + b.h - 1);
        let bx, dy = 0;
        for (const t of c.p <= 1 ? [0, 1, 2] : [0]) { dy = t * (l.h + 4); bx = { x: c.x + parseFloat(l.ax) / 100 * l.w, y: c.y + parseFloat(l.ay) / 100 * l.h + dy, w: l.w, h: l.h }; if (c.p < 0 || !hit(bx)) break; }
        if (c.p >= 0 && (hit(bx) || bx.x < -4 || bx.x + bx.w > W + 4)) { e.style.display = 'none'; continue; }
        placed.push(bx);
        e.style.transform = `translate(${c.x.toFixed(1)}px,${(c.y + dy).toFixed(1)}px) translate(${l.ax},${l.ay})`;
      }
    },
  };
}
