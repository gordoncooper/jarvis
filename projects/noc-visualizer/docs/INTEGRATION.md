# Integrating Atlas into an app

Atlas is a library: one call mounts it into an element the app owns, a controller drives it, events tell the
app what the user did, and `destroy()` takes it down again without leaving anything behind. Types are in
`dist/lib/atlas.d.ts`; the data it reads is in [DATA.md](DATA.md).

```js
import { mountAtlas } from '@jarvis/atlas';
import '@jarvis/atlas/atlas.css';

const atlas = mountAtlas(document.querySelector('#atlas'), {
  source: 'https://cluster.example/api/atlas',   // or 'sample', a source object, or null to feed it yourself
  assetsBase: '/static/atlas/drop-ins/',    // where dist/lib/drop-ins/ is served
});
atlas.on('select', ({ id, info }) => showDetails(info));
await atlas.ready;
atlas.setAltitude('network');
atlas.select('node:node-3', { fly: true });
// later, when the view goes away
atlas.destroy();
```

## 1. What to ship

`npm run build` writes `dist/lib/`:

| File | What it is |
|---|---|
| `atlas.js` + `chunks/` | ES module, three.js r160 bundled in (tree-shaken, minified, with a source map). Chunks load relative to `atlas.js`, so keep them together |
| `atlas.css` | every style Atlas needs, all scoped under `.atlas` |
| `atlas.d.ts` | the API's types |
| `drop-ins/<model>/` | the 3D models: `manifest.json`, `model.glb` (meshopt-compressed), `model.glb.b64.json` (for hosts that serve no `.glb`), `model.raw.glb.b64.json` (uncompressed, used where WebAssembly is blocked) |
| `schema/jarvis.lab.v1.schema.json` | the lab layout's JSON Schema |

The package is private. An app can depend on it as a workspace or `file:` dependency (`"@jarvis/atlas":
"file:../atlas"`, after `npm run build`) and import it by name, or copy `dist/lib/` into its static files and
import `atlas.js` by URL.

three.js is bundled rather than a peer dependency: Atlas relies on r160 behavior (its shaders, OrbitControls,
the bloom pass), and bundling keeps it pinned. An app that also uses three.js gets its own copy; they do not
interact.

## 2. The element

Atlas fills the element you give it and follows its size (a `ResizeObserver`), so give the element a size:

```css
#atlas { height: 100%; }           /* or a fixed height, a grid cell, position:fixed; inset:0 … */
```

`mountAtlas` adds the `atlas` class to the element, which makes it `position: relative` and clips it (unless
your own CSS positions it). Its panels and the timeline lay out by the element's width, not the window's:
`w-lg` (≤ 1380 px), `w-md` (≤ 1100 px), `w-sm` (≤ 760 px). If the app moves its own panels over Atlas without
resizing the element, call `atlas.resize()`.

One Atlas per element (a second `mountAtlas` on the same element throws until the first is destroyed).
Several on one page work, each with its own WebGL context; browsers cap the number of contexts, so keep it to
a few.

## 3. Styles and fonts

Include `atlas.css` once. Every rule sits under `.atlas`; nothing reaches the host page, and the host page's
own classes (`.panel`, `.row`, `.btn` …) do not reach in (the embed check holds both).

Atlas's text uses Chakra Petch (titles and figures), IBM Plex Sans (text) and IBM Plex Mono (data), and falls
back to system fonts without them. Load them in the host page:

```html
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Chakra+Petch:wght@500;600&family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500;600&display=swap">
```

or self-host them, or point Atlas at the app's own fonts by overriding its variables on the element:

```css
#atlas.atlas { --display: "Inter", sans-serif; --body: "Inter", sans-serif; --mono: "JetBrains Mono", monospace; }
```

The panel colors are variables too (`--void`, `--panel`, `--panel2`, `--rule`, `--text`, `--dim`, `--ok`,
`--warn`, `--crit`, `--info`, …). The 3D world's colors carry meaning (risk, health) and are not themable.

## 4. The models

The drop-in models load from `./drop-ins/` next to the page unless `assetsBase` says otherwise. Serve
`dist/lib/drop-ins/` as static files and pass its URL (absolute, or relative to the page). The setting is
per page: every Atlas on the page uses the same models, loaded once.

Requirements: WebGL 2. WebAssembly is optional (the meshopt decoder; without it the uncompressed copy is
used). No other network access: Atlas talks only to its data source.

Without WebGL, `mountAtlas` writes a short explanation into the element and throws; catch it if the app has
its own fallback.

## 5. Options

| Option | Default | What it does |
|---|---|---|
| `source` | `'sample'` | where data comes from: `'sample'` (the built-in seven-node example), a backend base URL (`httpSource`, see DATA.md §4), a source object `{ start(store), stop() }`, or `null` (the app feeds data through the controller) |
| `keys` | `'focus'` | keyboard shortcuts: `'focus'` (while the pointer is over Atlas or focus is inside it), `'global'`, `'none'` |
| `hash` | `false` | mirror the altitude and lens in `location.hash` (`#network-exposure`, `#floor-cpu`) and start from it. Leave it off when the app owns routing |
| `view` | none | where to start: `{ altitude: 'hardware' \| 'floor' \| 'network', lens, mode }` |
| `chrome` | `'full'` | `'full'`: Atlas's own header, panels, altitude switch, camera tools and timeline. `'bare'`: only the world, for an app that draws its own panels |
| `dataDialog` | `true` | let the user load a `kubectl` dump from a file (it stays in the tab). Turn off when the app controls the data |
| `storage` | `'local'` | where preferences live (today: X-ray on or off): `'local'` (localStorage, prefixed), `false` (memory only), or `{ get(key), set(key, value) }` |
| `storageKey` | `'jarvis.atlas.'` | the localStorage prefix |
| `assetsBase` | `./drop-ins/` | where the models are served |
| `pixelRatio` | `0` | a fixed render scale, or `0` for the device's (capped, and lowered automatically if frames run slow) |
| `debug` | `false` | `window.__atlas = { store, stage, W }` for the console and tests |

## 6. The controller

`mountAtlas` returns it at once; `atlas.ready` resolves when the world is first built (data and models in) and
rejects if the source cannot start. With `source: null` it resolves after the first `loadCluster()`.

| Group | Calls |
|---|---|
| Where Atlas looks | `setAltitude(a)` (`'hardware'`, `'floor'`, `'network'` or 0–2), `setLens(id)` (goes up to Network if needed), `setMode('cpu' \| 'temp' \| 'net' \| 'power')`, `resetView()` |
| Network layers | `setLayers({ lb: true, net: false })`, `setPreset('none' \| 'risk' \| 'openings' \| 'inside' \| 'platform' \| 'all')`, `setColorBy('kind' \| 'health' \| 'policy' \| 'maker')` |
| Selection | `select(id \| null, { fly })`, `flyTo(id)`, `locate(id)` (blink a machine blue; again to stop), `back()`, `forward()`, `describe(id)` → `{ id, kind, name, namespace?, model? }` |
| Display | `setXray(on)`, `setLabels(on)`, `setEffects(on)` (bloom and glow), `setPanels(show)` (Atlas's own panels) |
| Time | `setPaused(p)`, `replay(t)` (telemetry time `t`; `null` for live) |
| Data | `loadCluster(items, { name })`, `setLab(layout \| null)`, `pushMetrics(sample)`, `setSource(source)` |
| Life | `on(event, fn)` → unsubscribe, `resize()`, `openSearch()`, `openHelp()`, `destroy()` |
| Read | `state` (altitude, lens, mode, colorBy, layers, xray, labels, selection, paused, replaying, built, hasLab, source), `version`, `root` |

`internals` exposes the store, stage and world for tooling; it is not a stable API.

Lenses (`LENSES`): `combined`, `exposure`, `reach`, `egress`, `dns`, `control`, `health`, and `jarvis` (only
when the cluster looks like Jarvis). Layers, grouped as the panel groups them:

| Group | Layers |
|---|---|
| Into the cluster | `in` from outside, `lb` LoadBalancer ports, `np` NodePorts, `host` host network and hostPorts, `web` routes to Services, `back` Service to its pods |
| Inside | `reach` allowed by NetworkPolicy, `dnsq` DNS lookups |
| Out of the cluster | `open` no egress policy, `net` public addresses, `lan` private ranges, `pull` image pulls, `fwd` DNS forwards, `src` Flux sources, `alert` alert providers, `acme` ACME issuers |
| Platform | `ctl` control plane, `hook` admission webhooks, `mesh` pod network between nodes, `phys` lab cabling |

The default is the **Risks** preset (`in`, `lb`, `np`, `host`, `open`, `net`, `lan`): the warm colors.

## 7. Events

`atlas.on(name, fn)` returns a function that unsubscribes. A listener that throws is logged and does not stop
the others.

| Event | Detail |
|---|---|
| `built` | `{ altitude, hasLab }`, after every (re)build of the world |
| `select` | `{ id, from, info }`; `id` is `null` when the selection clears |
| `hover` | `{ id, info }` |
| `altitude` | `{ altitude }` |
| `lens` | `{ lens }` |
| `data` | `{ what: 'cluster' \| 'lab', source }` |
| `metrics` | `{ t }`, once per telemetry sample |
| `error` | an `Error`: a source that failed, a lab layout that did not validate |

## 8. Feeding data

Three ways, which can be mixed:

1. **A URL**: `source: 'https://…/api/atlas'` reads `GET /cluster`, `GET /lab` and the `GET /metrics` event
   stream (DATA.md §4). This is the intended path once a Jarvis backend exists.
2. **A source object**: anything with `start(store)` and `stop()`; `start` calls `store.setCluster`,
   `store.setLab` and `store.setMetrics` (DATA.md). Use it to adapt another transport (WebSocket, a Jarvis
   API client) without touching Atlas.
3. **The controller**: `source: null`, then `loadCluster(items)`, `setLab(layout)` and `pushMetrics(sample)`
   whenever the app has them.

`loadCluster` throws when the objects hold no Nodes or Pods; `setLab` throws, listing every problem, when the
layout does not validate (check it first with `validateLab`). A new cluster or layout rebuilds the world in
place.

## 9. With chrome 'bare'

The world alone: no header, panels, altitude switch, camera tools or timeline. Hover labels and the tooltip
stay. The app builds its own controls from the controller and events, for example:

```js
const atlas = mountAtlas(el, { chrome: 'bare', source: null, dataDialog: false, keys: 'none' });
atlas.on('select', ({ info }) => panel.show(info));
atlas.on('altitude', ({ altitude }) => tabs.set(altitude));
atlas.loadCluster(items, { name: 'my-env' });
```

## 10. Keyboard

With `keys: 'focus'` the shortcuts act only while the pointer is over Atlas or focus is inside it, and never
while the user types in a field. They are listed in Atlas's own help (`?`): ↑/↓ altitude, 1–9 lens or color
mode, `/` or Ctrl/⌘ K search, `f` fly to the selection, `r` reset, `x` X-ray, `i` locate, `e` effects,
`l` labels, `\` panels, Space pause, `,` `.` step the replay, Esc clear, Backspace or Alt ← back.

## 11. Frameworks

Mount in the framework's "after the element exists" hook and destroy in its cleanup. React:

```jsx
function AtlasView({ items }) {
  const el = useRef(null), atlas = useRef(null);
  useEffect(() => {
    atlas.current = mountAtlas(el.current, { source: null, keys: 'focus' });
    return () => atlas.current.destroy();
  }, []);
  useEffect(() => { if (items) atlas.current.loadCluster(items); }, [items]);
  return <div ref={el} style={{ height: '100%' }} />;
}
```

React's StrictMode mounts, destroys and mounts again in development; that works, because `destroy()` frees the
element.

## 12. Teardown

`destroy()` stops the data source and the frame loop, removes every listener and timer Atlas added (on the
element, the window and the document), frees the GPU context and its buffers, removes Atlas's markup and
classes from the element, and drops the event listeners. The element is then as it was and can hold a new
Atlas.

## 13. Checking an integration

`tools/embed-check.py` loads `tools/fixtures/embed.html`, a host page with its own layout and its own `.panel`
and `.row` classes, and checks CSS isolation both ways, the events, focus-scoped keys, bare chrome, feeding data
through the controller, a refused layout, `describe()`, and destroy and remount (one canvas, no leaks). Run it
after any change to the shell or the API (see the README).
