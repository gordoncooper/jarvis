# Changelog

## 0.1.0 (2026-12-04)

First version packaged for an app to integrate.

### Library

- `mountAtlas(element, options)` mounts Atlas into an element the host owns and returns a controller: altitude,
  lens, mode, layers and presets, color, selection and camera, X-ray, labels, effects, panels, pause and
  replay, data (`loadCluster`, `setLab`, `pushMetrics`, `setSource`), `describe(id)`, `state`, `ready`,
  `resize()`, `destroy()`.
- Events: `built`, `select`, `hover`, `altitude`, `lens`, `data`, `metrics`, `error`.
- Options: `source`, `keys` (`focus` by default), `hash` (off by default), `view`, `chrome` (`full` or
  `bare`), `dataDialog`, `storage` and `storageKey`, `assetsBase`, `pixelRatio`, `debug`.
- Embeddable: everything is scoped to the element (markup, CSS under `.atlas`, size classes from the element's
  width, a ResizeObserver, listeners and timers that die with it). `destroy()` frees the GPU context and leaves
  the element as it was, ready for a new Atlas.
- `dist/lib`: `atlas.js` (ESM, three.js r160 bundled), `atlas.css`, `atlas.d.ts`, the drop-in models, the lab
  layout's JSON Schema. `dist/app`: the standalone page on the same code.
- Lab layout contract `jarvis.lab/1`: `validateLab`, `assertLab`, JSON Schema. A layout that does not validate
  is refused with every problem listed; a live source reports it and carries on without the Hardware altitude.
- `DUMP_COMMAND` also reads GRPC, TLS, TCP and UDP routes, which the analysis already understood.
- The sample uses made-up addresses (192.168.50.x) and examples use reserved names (`cluster.example`).
- `models/`: the scripts that build the three 3D models, pinned requirements, rebuild instructions and
  `verify.py`, which checks a rebuild against the shipped models.
- Dev tooling: esbuild 0.28 and a `package-lock.json` (`npm ci`).
- Docs: README, INTEGRATION, DATA (contracts, read-only RBAC, ids, reference backend), DESIGN.
- Tests: unit tests (`npm test`) and a browser check of Atlas inside a host page (`npm run check:embed`).

### The world

- One world at three altitudes (Hardware, Floor, Network) with smooth flights between any two, in any order.
- X-ray on selection at every altitude.
- Network paths colored by risk; public addresses red. Add-on layers split (Flux sources, alert providers, ACME
  issuers) and admission webhooks as their own layer. Presets None, Risks (default), Openings, Inside,
  Platform, All, and group toggles.
- One grid ground under every altitude (no landscape, nothing on walls or ceiling); a soft pale teal pool under
  the shelf at Hardware; the ground sinks below the hanging cables.
- Racers integrate their phase (no jumps) and run calmer.
- Even glow on thin parts at any distance (multisampled bloom source, per-part cap).
- Camera: the pivot stays put while turning, settles after zoom or pan, stays inside the world and eases back
  instead of snapping; zoom out backs away from the pivot; the picture sits a little above center.

### Removed

- The old app shell (`main.js`, `app.css`, `ui/`), its hand-off notes and one-off porting scripts.
- The Placement lens and the "pods on nodes" switch (the Floor covers both); per-lens camera moves.
