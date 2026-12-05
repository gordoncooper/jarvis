"""Shared base for the family's desktop switches (switch-8p and switch-8x2g5).

Everything that physically matches between the two switches is defined here, once, so the two models
line up exactly: chassis size, the eight front RJ45 jacks, power LED position, DC input, lock slot,
side vents, feet, wall-mount keyholes, the top throughput light bar, and the anchors for all of them.
Each switch's own build script adds only what makes it different.
"""
import os
import numpy as np
import trimesh
from dropin_build import Builder, facing, post_process, rj45, BAR_RAMP

# ------------------------------------------------------------- dimensions --
W, D = 0.160, 0.108
FOOT_H, BODY_TOP, LID_T = 0.003, 0.0245, 0.0010
LID_TOP = BODY_TOP + LID_T
TOP = LID_TOP + 0.0002
FZ, RZ = D / 2, -D / 2
YC = (FOOT_H + BODY_TOP) / 2
PANEL_H = BODY_TOP - FOOT_H - 0.003
FF, RF = FZ + 0.0014, RZ - 0.0014                     # front / rear panel faces

PORT_Y = YC
PORT_X = [-0.0470 + i * 0.0162 for i in range(8)]     # front, left to right = ports 1..8
PWR = (-0.0690, YC + 0.0035)                          # power indicator center (front)
DC = (0.060, YC)                                      # DC input (rear)
LOCK_X = 0.073
KEYHOLES = [(-0.045, -0.015), (0.045, -0.015)]
FEET = [(fx, fz) for fx in (-0.066, 0.066) for fz in (-0.042, 0.042)]
SIDE_VENT_Z = [-0.034 + i * 0.0075 for i in range(10)]
BAR = dict(x=0.0, z=-0.0445, length=0.130)            # top throughput bar, near the rear of the lid

UP, DOWN, FWD, BACK, LEFT, RIGHT = (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1), (-1, 0, 0), (1, 0, 0)


def build_base(M):
    """Chassis, panels, front jacks, DC, lock, side vents, keyholes, feet and the top bar.
    Returns (builder, solids dict, parts dict, plug points)."""
    b = Builder(M)
    solids = {
        "body": b.rbox(W, BODY_TOP - FOOT_H, D, 0.005, (BODY_TOP + FOOT_H) / 2, "chassis"),
        "lid": b.rbox(W - 0.006, LID_T, D - 0.006, 0.004, BODY_TOP + LID_T / 2, "panel"),
        "front": b.box((W - 0.005, PANEL_H, 0.0014), (0, YC, FZ + 0.0007), "panel"),
        "rear": b.box((W - 0.005, PANEL_H, 0.0014), (0, YC, RZ - 0.0007), "panel"),
    }
    parts, plugs = {}, []

    # front RJ45 jacks (the family's shared jack)
    for i, x in enumerate(PORT_X, 1):
        st, cuts, jparts, plug = rj45((x, PORT_Y), FF, +1, f"port_{i}_link", f"port_{i}_act")
        for mesh, key in st:
            b.add(mesh, key)
        for c in cuts:
            b.cutter("front", c)
            b.cutter("body", c.copy())
        parts.update(jparts)
        plugs.append(plug)

    # rear: DC input and lock slot
    b.round_port(0.0036, 0.0032, DC, RF, -1, pin=0.0008)
    b.add(b.box((0.0018, 0.0035, 0.0006), (LOCK_X, YC, RF - 0.0001), "void"), "void")

    # side vents
    for sx in (-1, 1):
        for z in SIDE_VENT_Z:
            b.vent("body", (0.003, 0.010, 0.0026), (sx * W / 2, YC, z), (-sx * (0.0015 - 0.00005), 0, 0))

    # wall-mount keyholes and feet
    for kx, kz in KEYHOLES:
        b.cutter("body", trimesh.boolean.union([
            trimesh.creation.cylinder(radius=0.0035, height=0.004, sections=32)
            .apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0])).apply_translation((kx, FOOT_H, kz)),
            trimesh.creation.box(extents=(0.0035, 0.004, 0.008)).apply_translation((kx, FOOT_H, kz - 0.004)),
        ], engine="manifold"))
        b.add(b.box((0.0068, 0.0001, 0.0118), (kx, FOOT_H + 0.00195, kz - 0.002), "void"), "void")
    for fx, fz in FEET:
        b.add(b.cyl_y(0.006, FOOT_H, (fx, FOOT_H / 2, fz), "rubber", 24), "rubber")

    # throughput light bar set flush into the lid, facing up
    L = BAR["length"]
    b.cutter("lid", trimesh.creation.box(extents=(L + 0.0002, 0.0016, 0.00135)).apply_translation((BAR["x"], LID_TOP, BAR["z"])))
    parts["accent_bar"] = [
        ("accent_bar_lens", b.box((L, 0.0006, 0.00115), (BAR["x"], LID_TOP - 0.0003, BAR["z"]), "bar_lens"), "bar_lens"),
        ("accent_bar_core", b.box((L - 0.002, 0.0002, 0.00035), (BAR["x"], LID_TOP - 0.00045, BAR["z"]), "bar_core"), "bar_core"),
    ]
    return b, solids, parts, plugs


def assemble(b, solids, parts, root):
    b.add(b.shade(b.cut(solids["body"], "body"), "chassis"), "chassis")
    for name in ("lid", "front", "rear"):
        b.add(b.paint(b.cut(solids[name], name), "panel"), "panel")
    scene = trimesh.Scene()
    scene.graph.update(frame_from=scene.graph.base_frame, frame_to=root, matrix=np.eye(4))
    for key, meshes in b.static.items():
        merged = trimesh.util.concatenate(meshes)
        merged = b.box_mapped(merged, key) if key == "panel" else b.shade(merged, key)
        scene.add_geometry(merged, node_name=f"body_{key}", geom_name=f"body_{key}", parent_node_name=root)
    for part, meshes in parts.items():
        scene.graph.update(frame_from=root, frame_to=part, matrix=np.eye(4))
        for name, mesh, key in meshes:
            scene.add_geometry(b.shade(mesh, key), node_name=name, geom_name=name, parent_node_name=part)
    return scene


def common_anchors(plugs):
    FO, RO, SX = FF + 0.001, RF - 0.001, W / 2 + 0.001
    a = {
        "top":          ([0.0, TOP, 0.0], UP, "stack a unit or place an object on top"),
        "bottom":       ([0.0, 0.0, 0.0], DOWN, "seat on a surface (same as the origin)"),
        "left":         ([-SX, YC, 0.0], LEFT, "left side center, over the intake vents"),
        "right":        ([SX, YC, 0.0], RIGHT, "right side center, over the intake vents"),
        "top_label":    ([0.0, TOP, 0.03], UP, "flat front half of the lid, for a sticker or tag"),
        "light_bar":    ([BAR["x"], TOP, BAR["z"]], UP, "center of the throughput light bar on the lid"),
        "power_in":     ([DC[0], DC[1], RO], BACK, "DC power cable"),
        "power_led":    ([PWR[0], PWR[1], FO], FWD, "power indicator: tooltip or callout"),
        "wall_mount_1": ([KEYHOLES[0][0], 0.0, KEYHOLES[0][1]], DOWN, "keyhole for a wall screw"),
        "wall_mount_2": ([KEYHOLES[1][0], 0.0, KEYHOLES[1][1]], DOWN, "keyhole for a wall screw"),
    }
    for i, plug in enumerate(plugs, 1):
        a[f"port_{i}"] = (plug, FWD, f"RJ45 port {i} (front): center of the opening")
    return a


def export(scene, anchors, root, out_dir):
    for name, (pos, nrm, _) in anchors.items():
        scene.graph.update(frame_from=root, frame_to=f"anchor_{name}",
                           matrix=trimesh.transformations.translation_matrix(pos) @ facing(nrm))
    path = os.path.join(out_dir, "model.glb")
    with open(path, "wb") as f:
        f.write(trimesh.exchange.gltf.export_glb(scene, include_normals=True))
    bounds = scene.bounds
    size = (bounds[1] - bounds[0]).round(4).tolist()
    center = ((bounds[0] + bounds[1]) / 2).round(4).tolist()
    tris = int(sum(len(g.faces) for g in scene.geometry.values()))
    post_process(path)
    return size, center, tris, os.path.getsize(path)


def manifest_anchors(anchors):
    return {name: {"node": f"anchor_{name}", "position": [round(float(v), 5) for v in pos], "normal": list(nrm), "use": use}
            for name, (pos, nrm, use) in anchors.items()}


THROUGHPUT_PART = {
    "node": "accent_bar", "role": "gauge", "label": "Throughput", "unit": "%",
    "min": 0, "max": 100, "default": 0, "defaultState": "off",
    "note": "light bar set into the lid near the rear; same position on every switch in the family",
    "layers": {"accent_bar_core": {"intensity": 1.0, "glow": 1.0}, "accent_bar_lens": {"intensity": 0.4, "glow": 0.18}},
    "ramp": BAR_RAMP,
}
