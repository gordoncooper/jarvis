// standalone.js: Atlas as a page of its own (index.html). Everything an app would pass as options comes
// from the URL here:
//   ?source=<url>   a Jarvis backend (docs/DATA.md); without it, the sample lab
//   ?pr=<n>         a fixed render scale (tests)
//   ?debug          window.__atlas for the console and tests
//   #floor-cpu      the altitude and its mode or lens (kept in step as you move)
import { mountAtlas } from './index.js';

const q = new URLSearchParams(location.search), el = document.getElementById('atlas');
mountAtlas(el, {
  source: q.get('source') || el.dataset.defaultSource || 'sample',
  keys: 'global',
  hash: true,
  pixelRatio: +(q.get('pr') || 0),
  debug: q.has('debug'),
});
