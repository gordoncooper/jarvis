# Hand-off: NOC visualizer (Jarvis Atlas 0.1.0)

This folder is a hand-off between agent sessions. It holds the NOC visualizer, a 3D view of the lab's hardware
and its k3s network, built so a later Jarvis app can mount it. It is not part of core: nothing here is wired
into Flux, CI or the `jarvis` CLI. It lives on the `projects` branch only.

## Where it stands

- **Done and approved by the owner (2026-12-04):** the visualizer itself, and a cleanup pass that made it a
  library (`mountAtlas(element, options)` → controller + events + `destroy()`). Keep its look and behavior
  as they are, the Network view included, unless the owner asks for changes.
- **Runs on sample data only.** No backend exists yet; the sample is a seven-node lab with simulated
  telemetry, and its addresses are made up.
- **Checks pass:** 15 unit tests, 15 checks with Atlas mounted in a host page, and the full flow check with no
  page errors.
- **What changed in 0.1.0:** [CHANGELOG.md](CHANGELOG.md).

## Pick it up

```
cd projects/noc-visualizer
npm ci && npm run build && npm test
npm run serve                        # then, in another shell:
npm run check:embed && npm run check # needs Python 3 + Playwright + Chrome (CHROME=/path)
```

Read in this order: [README.md](README.md) (what it is, layout, commands),
[docs/INTEGRATION.md](docs/INTEGRATION.md) (how an app mounts it), [docs/DATA.md](docs/DATA.md) (the three
inputs, read-only RBAC, ids, the backend contract), [docs/DESIGN.md](docs/DESIGN.md) (why it looks and
behaves as it does). Types: `src/atlas.d.ts`.

The owner can also open a live preview: the claude.ai artifact "Jarvis Atlas" (private to the owner) runs this
same build, with the source mirrored under `source/`. This branch is the source of truth from here on.

## The owner's rules for this work

- **Discovery is k3s-universal.** Anything that needs Jarvis-specific discovery is called out to the owner
  before it is built. Today the only Jarvis-specific reads are optional (DATA.md, "Jarvis-specific reads").
- **Never read Secrets.** Read-only access only (the ClusterRole in DATA.md).
- **It becomes a feature or add-on of core, not a hosted app,** and stays out of the charter until the owner
  starts it.
- **Snappy and light to load, but high quality.** The owner likes ports and LEDs, heatmaps over line charts,
  the command palette, keyboard shortcuts and smooth wheel zoom.
- **The 3D models are original designs:** no brand names or logos. Their source scripts are in `models/`,
  with rebuild instructions ([models/README.md](models/README.md)); they came from the owner's "Home AI Lab
  drop-in kit" (a claude.ai artifact).
- **American spelling.** When the owner must do something, spell out what, where, when and why.
- Once code moves into core, core's rules apply in full: [agents/coding-agents.md](../../agents/coding-agents.md)
  (no identity in core, tests check behavior, net lines in the PR, one batch per session, the owner merges).

## Next steps (the owner decides the order)

1. **Where it lives in core.** An opt-in feature (`core/feature/<name>/`) or an add-on (`addons/`), and its
   name. The owner said "feature or add-on of core"; ask which before moving files.
2. **A read-only backend** that serves `GET /cluster`, `GET /lab` and the `GET /metrics` event stream
   (DATA.md §4), with its own ServiceAccount and the ClusterRole from DATA.md. Then the page is
   `mountAtlas(el, { source: '<its URL>' })`.
3. **Telemetry.** Node CPU, memory, temperature, network and power, and switch ports, in the shape DATA.md §3
   gives. Where it comes from (node_exporter, kube-state-metrics, SNMP) is open; whether the lab's switches
   are managed (SNMP) is unknown: ask the owner.
4. **The lab layout per env** (`jarvis.lab/1`). It is the one input Kubernetes cannot supply: which box is
   which and what is cabled where. It belongs with each env's settings in the instance repo and needs a way to
   reach the backend. This is Jarvis-specific, so call it out to the owner before building it.
5. **Cluster refresh.** `httpSource` reads the cluster once per start; add a watch or a poll.
6. **Scale.** Past roughly 30 nodes the Floor should draw nodes as a simpler instanced box.

## Notes

- `dist/`, `pub/`, `shots/` and `node_modules/` are build output and stay out of git (`.gitignore`).
- `npm run build:artifact` writes `pub/`, the standalone page for a claude.ai artifact (models as base64 only).
- This folder is outside core's CI. If it ever goes into a pull request, core's checks and the secret scan
  will read it.
