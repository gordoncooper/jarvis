"""Builds the switch-8x2g5 drop-in: model.glb + manifest.json (its version is in the manifest below)

An original 8-port 2.5G desktop switch in the minipc-1l family style. Shares its base with switch-8p
(switch_common.py): identical size, front jack positions, power indicator position, DC input, feet, keyholes
and the top throughput bar, so both switches line up exactly.
What is different here: ribbed lid, horizontal light-pipe power indicator, speed + activity jack LEDs
(speed: green 2.5G, amber 1G, dim amber 100M; activity: green), rear exhaust grille.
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
M.update(rj45_materials())
M.update(led_materials("jact", (0.04, 0.18, 0.05), (0.012, 0.05, 0.016)))   # activity LEDs are green on this model
M.update(led_materials("pwr", (0.04, 0.18, 0.05), (0.012, 0.05, 0.016)))
b, solids, parts, plugs = sc.build_base(M)

# ribbed lid: seven shallow grooves across the middle, in front of the throughput bar
RIB_Z = [-0.002 - i * 0.0062 for i in range(7)]
for z in RIB_Z:
    b.vent("lid", (sc.W - 0.026, 0.0008, 0.0016), (0, sc.LID_TOP, z), (0, -0.0004 + 0.00005, 0))

# horizontal light-pipe power indicator at the family's power-indicator position
b.cutter("front", trimesh.creation.box(extents=(0.0060, 0.0016, 0.0016)).apply_translation((*sc.PWR, sc.FF)))
parts["power_led"] = [
    ("power_led_lens", b.box((0.0058, 0.0014, 0.0008), (*sc.PWR, sc.FF - 0.0004), "pwr_lens"), "pwr_lens"),
    ("power_led_die", b.box((0.0030, 0.0005, 0.00015), (*sc.PWR, sc.FF - 0.00045), "pwr_die"), "pwr_die"),
]

# rear exhaust grille: two staggered rows of short slots
for row, y in enumerate((sc.YC + 0.0035, sc.YC - 0.0035)):
    for i in range(14):
        x = -0.068 + i * 0.0083 + (0.0041 if row else 0)
        if x > 0.048:
            continue
        b.vent("rear", (0.0060, 0.0024, 0.0020), (x, y, sc.RF), (0, 0, 0.0010 - 0.00005))

ROOT = "switch_8x2g5"
scene = sc.assemble(b, solids, parts, ROOT)
anchors = sc.common_anchors(plugs)
anchors["exhaust"] = ([-0.012, sc.YC, sc.RF - 0.001], sc.BACK, "rear exhaust grille")
size, center, tris, nbytes = sc.export(scene, anchors, ROOT, HERE)

speed = {"off": {"emissive": [0, 0, 0], "glow": 0},
         "2.5g": {"emissive": GREEN, "intensity": 1.0, "glow": 1.2},
         "1g": {"emissive": AMBER, "intensity": 1.0, "glow": 1.3},
         "100m": {"emissive": AMBER, "intensity": 0.55, "glow": 0.5},
         "fault": {"emissive": [1.0, 0.02, 0.0], "intensity": 1.0, "glow": 1.6, "blinkHz": 2}}
act = {"off": {"emissive": [0, 0, 0], "glow": 0},
       "on": {"emissive": GREEN, "intensity": 1.0, "glow": 1.2},
       "traffic": {"emissive": GREEN, "intensity": 1.0, "glow": 1.2, "blinkHz": 9}}
mparts = {"power_led": {"node": "power_led", "role": "light", "default": "off", "layers": LED_LAYERS("power_led"),
                        "states": {"off": {"emissive": [0, 0, 0], "glow": 0},
                                   "on": {"emissive": GREEN, "intensity": 1.0, "glow": 1.1},
                                   "fault": {"emissive": [1.0, 0.02, 0.0], "intensity": 1.0, "glow": 1.8, "blinkHz": 2},
                                   "locate": {"emissive": [0.08, 0.32, 1.0], "intensity": 1.0, "glow": 1.7, "blinkHz": 1.5}}},
          "throughput": sc.THROUGHPUT_PART}
for i in range(1, 9):
    mparts[f"port_{i}_link"] = {"node": f"port_{i}_link", "role": "light", "default": "off",
                                "note": f"left LED in jack {i}: link speed (green 2.5G, amber 1G, dim amber 100M)",
                                "layers": LED_LAYERS(f"port_{i}_link"), "states": speed,
                                "aliases": {"on": "2.5g"}}
    mparts[f"port_{i}_act"] = {"node": f"port_{i}_act", "role": "light", "default": "off",
                               "note": f"right LED in jack {i}: activity (green, blinks with traffic)",
                               "layers": LED_LAYERS(f"port_{i}_act"), "states": act}
ports = lambda l, a: {**{f"port_{i}_link": l for i in range(1, 9)}, **{f"port_{i}_act": a for i in range(1, 9)}}
manifest = {
    "schema": "dropin/1", "id": "switch-8x2g5", "name": "8-port 2.5G Switch", "version": "1.2.0",
    "description": "Original 8-port 2.5G desktop switch in the minipc-1l family style. Eight front RJ45 jacks with a "
                   "speed LED and an activity LED in each, a light-pipe power indicator, a ribbed lid with a throughput "
                   "light bar, and a rear exhaust grille. Same base as switch-8p, so every matching feature lines up.",
    "model": "model.glb", "units": "m", "up": "+Y", "front": "+Z", "origin": "bottom-center",
    "family": {"base": "switch_common", "alignsWith": ["switch-8p"]},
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
        "all_linked": {"power_led": "on", "throughput": "on", **ports("2.5g", "on")},
        "busy": {"power_led": "on", "throughput": "on", **ports("2.5g", "traffic")},
        "mixed": {"power_led": "on", "throughput": "on", **ports("2.5g", "traffic"),
                  "port_3_link": "1g", "port_6_link": "100m", "port_6_act": "on",
                  "port_8_link": "off", "port_8_act": "off"},
    },
}
with open(os.path.join(HERE, "manifest.json"), "w") as f:
    json.dump(manifest, f, indent=2)
print(json.dumps({"id": "switch-8x2g5", "size": size, "tris": tris, "bytes": nbytes, "anchors": len(anchors), "parts": len(mparts)}))
