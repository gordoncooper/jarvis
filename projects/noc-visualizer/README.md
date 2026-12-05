# Jarvis Atlas

The home AI lab and its k3s network as **one 3D world at three altitudes**, packaged as a library an app
mounts into one of its own elements.

| Altitude | What it shows | Needs |
|---|---|---|
| **Hardware** | the real boxes on the shelf, cabled as they are; LEDs, metric bars and status frames from live telemetry | the lab layout + telemetry |
| **Floor** | the same boxes lying in a row; the pods each node runs stand on it; load glows underneath; cables pulse with traffic | the cluster (+ layout, telemetry) |
| **Network** | pods rise to their namespaces; Services, routes, policies and every path in and out, by lens and layer, colored by risk | the cluster |

Nothing is swapped between altitudes: the machines lie down and stand up, pods fly from their node to their
namespace and back, and the selection stays selected and in view. A timeline along the bottom replays the last
five minutes of telemetry across the whole world. Discovery is k3s-universal; the only input Kubernetes cannot
supply is the lab layout (`jarvis.lab/1`), and without it the Hardware altitude is simply off.

Version 0.1.0 · runs on the built-in sample (seven nodes, simulated telemetry) until a Jarvis backend exists.

## Use it in an app

```js
import { mountAtlas } from '@jarvis/atlas';
import '@jarvis/atlas/atlas.css';

const atlas = mountAtlas(document.querySelector('#atlas'), {
  source: 'https://cluster.example/api/atlas',   // 'sample' (default), a URL, a source object, or null
  assetsBase: '/static/atlas/drop-ins/',    // where dist/lib/drop-ins/ is served
});
atlas.on('select', ({ id, info }) => console.log(id, info));
await atlas.ready;
atlas.setAltitude('network');
atlas.destroy();                            // frees the element, the GPU context and every listener
```

- **[docs/INTEGRATION.md](docs/INTEGRATION.md)**: what to ship, sizing the element, styles and fonts,
  options, the controller, events, feeding data, `chrome: 'bare'`, keyboard, frameworks, teardown.
- **[docs/DATA.md](docs/DATA.md)**: the three inputs (Kubernetes objects, the lab layout, telemetry), the
  read-only RBAC, what the analysis finds, ids, and the reference backend contract.
- **[docs/DESIGN.md](docs/DESIGN.md)**: why it is one world, how it looks, and how it is used.
- `src/atlas.d.ts`: the API's types. `schema/jarvis.lab.v1.schema.json`: the lab layout's schema.

## Run, build, test

```
npm ci                      # esbuild, gltfpack, three@0.160.0 (dev only; three.js is bundled into the build)
npm run build               # → dist/lib (the library) and dist/app (the standalone page)
npm test                    # unit tests: data, lab layout, layers (node:test, no browser)

npm run serve               # serves this folder on :8766; leave it running, then in another shell:
npm run check:embed         # Atlas inside a host page, driven through the API, destroyed and remounted
npm run check               # every flow of the standalone page, with screenshots in shots/
npm run smoke               # a quick look at the three altitudes
```

The browser checks need Python 3 with Playwright and Chrome (`CHROME=/path/to/chrome` to point at one); they
render with SwiftShader, so they show how things look, not how fast they run. Each exits 1 on a failed check
or a page error.

- **Standalone page**: `dist/app/index.html` (served, not opened as a file). URL parameters: `?source=<url>`
  for a live backend, `?pr=1` to pin the render scale, `?debug` for `window.__atlas`. It keeps the altitude
  and lens in the hash (`#network-exposure`).
- **Development without a build**: `npm run dev` serves `src/` as plain ES modules on :8000, with three.js
  from a CDN through the import map in `src/index.html`.
- **claude.ai artifact**: `npm run build:artifact` writes `pub/`, the standalone page with the models as base64
  only (that host serves no `.glb`).

## Layout

```
src/
  index.js            public API: mountAtlas() and the controller, sources, the lab validator
  atlas.d.ts          its types
  standalone.js       the standalone page's boot (index.html)
  shell/              the panels around the world: shell.js (wiring, keys, hash, history), markup.js,
                      atlas.css (scoped under .atlas), timeline.js, widgets.js
  world/atlas.js      the one world: altitudes, choreography, lenses, color, picking, labels, camera
  world/layout.js     where everything sits (pure)
  world/net.js        what the Network altitude means: layers, presets, lenses, descriptions
  world/key.js        the shapes key for Help
  gfx/                stage (renderer, bloom, camera, loop), things (instanced objects), arcs (GPU paths),
                      hardware (the drop-in boxes), scenery (ground, pool, racers, the outside), labels
  core/               store, orbit rig, bloom, model loading, small helpers
  data/               analysis (pure), sources, lab layout contract, sample cluster and layout, simulated telemetry
  drop-ins/           the three built models and their runtime (from the Home AI Lab drop-in kit)
models/               the models' source: Python scripts that rebuild them, with instructions (models/README.md)
schema/               jarvis.lab/1 as JSON Schema
test/                 unit tests
tools/                build.mjs, check.py, embed-check.py, smoke.py, fixtures/ (embed host page, a stock k3s dump)
```

```
 source ──► store ──────────────► world (world/atlas.js) ──► stage ──► one canvas
 sample      cluster analysis       layout (pure)              renderer, bloom, orbit,
 http        lab layout + join      things   (instanced)       view offset, loop
 your own    telemetry, playhead    arcs     (GPU ribbons)
             selection, status      hardware, scenery, labels
                   ▲                       │
                   └──── events ───────────┘
 shell: panels, inspector, timeline, search, keys, hash, history, help, data dialog   (chrome 'bare' hides it)
 index.js: mountAtlas() → controller + events for the host app
```

Sizes, gzipped: Atlas 96 KB, three.js 188 KB, CSS 6 KB. Each model is about 220 KB after meshopt compression.

## Known limits

- The replay covers telemetry only; cluster objects show as last read.
- The Floor row wraps every eight nodes and every node clones the mini-PC model. Past roughly 30 nodes it
  should switch to a simpler instanced box.
- Labels hide when they would overlap; zoom in or select something to see its label.
- The lab layout supports the three drop-in models (`minipc-1l`, `switch-8x2g5`, `switch-8p`) and the
  `shelf-on-edge` arrangement. Other hardware needs a new drop-in model first.
- `httpSource` reads the cluster once per start; there is no watch yet (DATA.md §4).
