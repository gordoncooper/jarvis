"""Builds the switch-8p drop-in: model.glb + manifest.json (its version is in the manifest below)

An original 8-port desktop gigabit switch in the minipc-1l family style. Shares its base with switch-8x2g5
(switch_common.py): identical size, front jack positions, power LED position, DC input, feet, keyholes and
the top throughput bar, so both switches line up exactly.
What is different here: plain lid, round power LED, gigabit jack LEDs (green link, amber activity),
vertical rear vent slots.
"""
import json
import os
import sys
import trimesh
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
from dropin_build import family_materials, led_materials, rj45_materials, LED_LAYERS, GREEN, AMBER
import switch_common as sc

M = family_materials()
M.update(rj45_materials())                              # green link / amber activity lenses
M.update(led_materials("pwr", (0.04, 0.18, 0.05), (0.012, 0.05, 0.016)))
b, solids, parts, plugs = sc.build_base(M)

# round power LED (flush translucent lens, die inside), at the family's power-indicator position
b.cutter("front", trimesh.creation.cylinder(radius=0.0011, height=0.0016, sections=32).apply_translation((*sc.PWR, sc.FF)))
parts["power_led"] = [
    ("power_led_lens", b.cyl_z(0.00105, 0.0008, (*sc.PWR, sc.FF - 0.0004), "pwr_lens", 32), "pwr_lens"),
    ("power_led_die", b.cyl_z(0.00035, 0.00015, (*sc.PWR, sc.FF - 0.00045), "pwr_die", 16), "pwr_die"),
]

# rear: a block of vertical vent slots (left of the DC input as seen from behind)
VENT_X = [-0.066 + i * 0.0055 for i in range(10)]
for x in VENT_X:
    b.vent("rear", (0.0030, 0.0110, 0.0020), (x, sc.YC, sc.RF), (0, 0, 0.0010 - 0.00005))

ROOT = "switch_8p"
scene = sc.assemble(b, solids, parts, ROOT)
anchors = sc.common_anchors(plugs)
anchors["vent_rear"] = ([sum(VENT_X) / len(VENT_X), sc.YC, sc.RF - 0.001], sc.BACK, "rear vent slots")
size, center, tris, nbytes = sc.export(scene, anchors, ROOT, HERE)

link = {"off": {"emissive": [0, 0, 0], "glow": 0},
        "100m": {"emissive": AMBER, "intensity": 1.0, "glow": 1.3},
        "1g": {"emissive": GREEN, "intensity": 1.0, "glow": 1.2},
        "fault": {"emissive": [1.0, 0.02, 0.0], "intensity": 1.0, "glow": 1.6, "blinkHz": 2}}
act = {"off": {"emissive": [0, 0, 0], "glow": 0},
       "on": {"emissive": AMBER, "intensity": 1.0, "glow": 1.3},
       "traffic": {"emissive": AMBER, "intensity": 1.0, "glow": 1.3, "blinkHz": 9}}
mparts = {"power_led": {"node": "power_led", "role": "light", "default": "off", "layers": LED_LAYERS("power_led"),
                        "states": {"off": {"emissive": [0, 0, 0], "glow": 0},
                                   "on": {"emissive": GREEN, "intensity": 1.0, "glow": 1.1},
                                   "fault": {"emissive": [1.0, 0.02, 0.0], "intensity": 1.0, "glow": 1.8, "blinkHz": 2},
                                   "locate": {"emissive": [0.08, 0.32, 1.0], "intensity": 1.0, "glow": 1.7, "blinkHz": 1.5}}},
          "throughput": sc.THROUGHPUT_PART}
for i in range(1, 9):
    mparts[f"port_{i}_link"] = {"node": f"port_{i}_link", "role": "light", "default": "off",
                                "note": f"left LED in jack {i}: link (green 1G, amber 100M)",
                                "layers": LED_LAYERS(f"port_{i}_link"), "states": link,
                                "aliases": {"on": "1g", "link_100m": "100m"}}
    mparts[f"port_{i}_act"] = {"node": f"port_{i}_act", "role": "light", "default": "off",
                               "note": f"right LED in jack {i}: activity (amber, blinks with traffic)",
                               "layers": LED_LAYERS(f"port_{i}_act"), "states": act}
ports = lambda l, a: {**{f"port_{i}_link": l for i in range(1, 9)}, **{f"port_{i}_act": a for i in range(1, 9)}}
manifest = {
    "schema": "dropin/1", "id": "switch-8p", "name": "8-port Gigabit Switch", "version": "2.1.0",
    "description": "Original 8-port desktop gigabit switch in the minipc-1l family style. Eight front RJ45 jacks with "
                   "green link and amber activity LEDs, a round power LED, a throughput light bar set into the lid, "
                   "a plain lid and vertical rear vents. Same base as switch-8x2g5, so every matching feature lines up.",
    "model": "model.glb", "units": "m", "up": "+Y", "front": "+Z", "origin": "bottom-center",
    "family": {"base": "switch_common", "alignsWith": ["switch-8x2g5"]},
    "size": size, "collider": {"type": "box", "size": size, "center": center},
    "stats": {"triangles": tris, "bytes": nbytes},
    "lighting": {"note": "emissive/intensity give the LED's own color (keep ≤ 1); glow is the halo strength for dropin-glow.js"},
    "fade": {"shadowCasters": ["body_chassis"], "note": "While opacity < 1 only these meshes cast shadows."},
    "anchors": sc.manifest_anchors(anchors),
    "parts": mparts,
    "health": {
        "note": "setHealth(name) overlays these on whatever states are set; setHealth('ok') restores them. lights: per-part state overrides. allOff: every light and gauge shows off. dim: body color multiplier.",
        "fault": {"lights": {"power_led": "fault"}},
        "locate": {"lights": {"power_led": "locate"}},
        "down": {"allOff": True, "dim": 0.45},
    },
    "presets": {
        "off": {"power_led": "off", "throughput": "off", **ports("off", "off")},
        "on": {"power_led": "on", "throughput": "on", **ports("off", "off")},
        "all_linked": {"power_led": "on", "throughput": "on", **ports("1g", "off")},
        "busy": {"power_led": "on", "throughput": "on", **ports("1g", "traffic")},
    },
}
with open(os.path.join(HERE, "manifest.json"), "w") as f:
    json.dump(manifest, f, indent=2)
print(json.dumps({"id": "switch-8p", "size": size, "tris": tris, "bytes": nbytes, "anchors": len(anchors), "parts": len(mparts)}))
