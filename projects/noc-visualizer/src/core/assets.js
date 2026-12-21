// core/assets.js: drop-in models, loaded once and shared by every Atlas on the page.
//
//   const base = await dropIn('minipc-1');    // cached; the base is never added to a scene
//   const node = base.clone();                // independent LEDs/health, shared geometry
//
// Where the server serves model.glb it is loaded directly; where it can't (claude.ai artifacts
// serve no .glb and block data:/blob: fetches) the model.glb.b64.json copy beside it is used.
// Built models are meshopt-compressed (EXT_meshopt_compression), so the loader carries the decoder.
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { MeshoptDecoder } from 'three/addons/libs/meshopt_decoder.module.js';
import { loadDropIn, loadDropInFromBuffer } from '../drop-ins/dropin.js';
import { registerCatalog } from '../data/lab.js';

const loader = new GLTFLoader();
loader.setMeshoptDecoder(MeshoptDecoder);
// The decoder is WebAssembly. Where a host's policy blocks it, go straight to the uncompressed copy.
const meshoptOK = MeshoptDecoder.ready.then(() => true, () => false);
const cache = new Map();
let root = new URL('./drop-ins/', document.baseURI);

/** Where the drop-in folders live (default ./drop-ins/ next to the page). */
export function setDropInRoot(url) { root = new URL(url, document.baseURI); }

let hidden = 0, savedCIB = null;   // GLTFLoader decodes textures through blob: fetches when createImageBitmap exists
const hideCIB = () => { if (hidden++ === 0) { savedCIB = window.createImageBitmap; window.createImageBitmap = undefined; } };
const restoreCIB = () => { if (--hidden === 0) window.createImageBitmap = savedCIB; };

async function fromB64(url, manifest) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`dropin: no ${url.pathname} (HTTP ${r.status})`);
  const packed = await r.json(), bin = atob(packed.data), bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  hideCIB();
  try { return await loadDropInFromBuffer(manifest, bytes.buffer, { loader }); } finally { restoreCIB(); }
}

async function load(id) {
  const base = new URL(id + '/', root), url = new URL('manifest.json', base);
  const manifest = await (await fetch(url)).json();
  const glb = new URL(manifest.model ?? 'model.glb', base);
  const raw = new URL('model.raw.glb.b64.json', base);
  if (!(await meshoptOK)) return fromB64(raw, manifest);
  try {
    const r = await fetch(glb, { method: 'HEAD' });
    if (r.ok && !(r.headers.get('content-type') ?? '').includes('html')) return await loadDropIn(url.href, { loader });
    return await fromB64(new URL('model.glb.b64.json', base), manifest);
  } catch (e) {
    try { return await fromB64(raw, manifest); } catch { throw e; }
  }
}

let catalogPromise = null;
/** Load optional drop-ins/catalog.json so custom drop-in models auto-register before layout validation. */
export function loadCatalog() {
  if (!catalogPromise) {
    catalogPromise = fetch(new URL('catalog.json', root))
      .then((r) => (r.ok ? r.json() : null))
      .then((c) => { if (c) registerCatalog(c); return c; })
      .catch(() => null);
  }
  return catalogPromise;
}

/** The shared base instance of any drop-in model (e.g. 'minipc-1', 'switch-8x2g5', 'switch-8p'). Clone it. */
export function dropIn(id) {
  if (!cache.has(id)) cache.set(id, load(id).catch((e) => { cache.delete(id); throw e; }));
  return cache.get(id);
}
