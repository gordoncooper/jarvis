# The 3D models: source and rebuild

Atlas draws three original 3D models: the mini PC (`minipc-1`), the 2.5G switch (`switch-8x2g5`) and the
gigabit switch (`switch-8p`). Their built files live in `src/drop-ins/<model>/` (`model.glb` + `manifest.json`).
This folder is their source: the Python scripts that generate both files for each model.

Everything is generated in code: geometry, materials, the LED and gauge parts with their states, presets,
health overlays, anchors, the manifest, and the one texture (a stipple normal map computed from a fixed random
seed in `grip_normal_map()`). There are no other input files: no images, fonts or meshes.

They are original designs. Do not add brand names or logos, and do not model a branded product as a replica.

| File | Builds |
|---|---|
| `dropin_build.py` | shared helpers: materials, LEDs, the Ethernet jack, the normal map, glTF post-processing |
| `switch_common.py` | the base both switches share: size, jack positions, power LED, DC input, feet, keyholes, light bar |
| `build_minipc.py` | `minipc-1` → `minipc/` |
| `switch/build_switch.py` | `switch-8p` → `switch/` |
| `switch25/build_switch25.py` | `switch-8x2g5` → `switch25/` |
| `verify.py` | compares what you built with what Atlas ships, and installs it |
| `requirements.txt` | the Python packages, at versions that reproduce the shipped models |

## Rebuild

From this folder, with Python 3.10 or newer (3.13 verified):

```
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python build_minipc.py
(cd switch && python build_switch.py)
(cd switch25 && python build_switch25.py)
python verify.py            # "same as shipped" for all three when nothing was meant to change
```

The outputs (`minipc/`, `switch/model.glb`, `switch/manifest.json`, `switch25/…`) are ignored by git.

A rebuild is not byte-identical to the shipped files: Pillow compresses the texture's PNG differently
depending on its zlib build, which shifts the file size by a few KB. `verify.py` therefore checks what
matters. Every geometry, material and node buffer must match byte for byte, the texture must match pixel for
pixel, and the manifest must match except `stats.bytes` (the file size). It exits 1 on any other difference.

## Change a model

1. Edit the script. Parts, LED states, presets, health overlays and anchors are defined there; never
   hand-edit a manifest.
2. Bump that model's `version` in its manifest block in the script.
3. Rebuild and run `python verify.py`: it should report the change you meant, and nothing else.
4. `python verify.py --install` copies the new `model.glb` and `manifest.json` into `src/drop-ins/`.
5. From the project folder: `npm run build` (gltfpack compresses the models for `dist/`), `npm test` and the
   browser checks (`npm run check`, `npm run check:embed`).

Keep the two switches aligned: same size, port positions, light bar and shared anchors (all in
`switch_common.py`), so either can stand in for the other in a lab layout.

## Conventions

- Meters, +Y up, the front faces +Z, the origin at the bottom center of the footprint.
- Emissive colors stay at or below 1 (ACES tone mapping washes out brighter reds); how strongly a part
  glows is `glow` in the manifest, used by the bloom pass.
- In the lab, devices stand on edge (`rotation.z = -π/2`); `src/gfx/hardware.js` places them.

These scripts came from the Home AI Lab drop-in kit 1.0.0 (a claude.ai artifact owned by the project's
owner). The only change here is American spelling in the text they write, which is why the manifests in
`src/drop-ins/` read "color" and "center".

## Adding a new model (e.g. `minipc-2`)

1. Create a folder `src/drop-ins/<model-id>/` containing `model.glb` and `manifest.json` (`schema: "dropin/1"`).
2. Include an `atlas` block in `manifest.json`: `{"kind": "node" | "switch", "ports": ["eth0"], "maxPortSpeed": "2.5g"}` (omit `maxPortSpeed` on nodes).
3. Run `npm run build` (or `node tools/build.mjs --jarvis-app`). The build compresses the model, emits `drop-ins/catalog.json`, and Atlas automatically validates, spaces, and labels the new model with no code changes.
