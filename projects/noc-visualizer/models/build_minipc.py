"""Builds the minipc-1l drop-in: model.glb + manifest.json (its version is in the manifest below)

Conventions (drop-in contract v1): meters, +Y up, front faces +Z,
origin at the bottom-center of the footprint.
Needs: trimesh, shapely, mapbox-earcut, pillow, pygltflib
"""
import json
import os
import numpy as np
import trimesh
from trimesh.visual.material import PBRMaterial
from trimesh.visual import TextureVisuals
from shapely.geometry import box as sbox
from PIL import Image
from pygltflib import GLTF2, Accessor, BufferView, FLOAT
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from dropin_build import rj45, rj45_materials   # the family's shared Ethernet jack

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "minipc")   # writes model.glb + manifest.json here
os.makedirs(OUT, exist_ok=True)

W, D = 0.180, 0.182          # footprint
FOOT_H = 0.004
BODY_TOP = 0.038
LID_T = 0.0012
TOP = BODY_TOP + LID_T + 0.0002
FZ = D / 2                   # front face z of chassis
RZ = -D / 2                  # rear face z of chassis
PWR = (-0.071, 0.0215)       # power button center (x, y)


# ---------------------------------------------------------------- textures --
def grip_normal_map(n=256, seed=11):
    """Tileable stipple height field (molded grip texture) baked to a tangent-space normal map."""
    rng = np.random.default_rng(seed)
    fy = np.fft.fftfreq(n)[:, None]
    fx = np.fft.fftfreq(n)[None, :]
    f2 = fx ** 2 + fy ** 2
    imp = np.zeros((n, n))
    k = int(n * n * 0.014)
    ij = rng.integers(0, n, (k, 2))
    imp[ij[:, 0], ij[:, 1]] = rng.uniform(0.55, 1.0, k)
    bumps = np.real(np.fft.ifft2(np.fft.fft2(imp) * np.exp(-2 * np.pi ** 2 * 2.0 ** 2 * f2)))
    grain = np.real(np.fft.ifft2(np.fft.fft2(rng.standard_normal((n, n))) * np.exp(-2 * np.pi ** 2 * 0.9 ** 2 * f2)))
    h = bumps / bumps.max() + 0.06 * grain / np.abs(grain).max()
    dx = (np.roll(h, -1, 1) - np.roll(h, 1, 1)) * 0.5
    dy = (np.roll(h, -1, 0) - np.roll(h, 1, 0)) * 0.5
    strength = 2.4
    nrm = np.dstack([-dx * strength, dy * strength, np.ones_like(h)])
    nrm /= np.linalg.norm(nrm, axis=2, keepdims=True)
    return Image.fromarray(((nrm * 0.5 + 0.5) * 255).round().astype(np.uint8), "RGB")


GRIP = grip_normal_map()
GRIP_TILE = 0.014   # meters per texture tile (bumps ~0.5 mm)


# --------------------------------------------------------------- materials --
def mat(name, color, metal=0.0, rough=0.6, emissive=None, alpha=1.0, normal=None):
    kw = {}
    if alpha < 1.0:
        kw["alphaMode"] = "BLEND"
    if normal is not None:
        kw["normalTexture"] = normal
    m = PBRMaterial(name=name, baseColorFactor=list(color) + [alpha],
                    metallicFactor=metal, roughnessFactor=rough, **kw)
    if emissive is not None:
        m.emissiveFactor = list(emissive)
    return m


M = {
    "chassis": mat("chassis_graphite", (0.045, 0.047, 0.052), 0.32, 0.5),
    # one finish for the top, front and rear panels: dark painted metal with stipple
    "panel": mat("panel_painted_grip", (0.018, 0.018, 0.02), 0.35, 0.58, normal=GRIP),
    "void": mat("port_void", (0.0, 0.0, 0.0), 0.0, 1.0),            # specular removed in post-process
    "usb_blue": mat("usb3_tongue_blue", (0.01, 0.075, 0.33), 0.0, 0.55),
    "insert": mat("port_insert", (0.16, 0.16, 0.17), 0.3, 0.5),
    "chrome": mat("port_black_chrome", (0.46, 0.46, 0.48), 1.0, 0.05),
    "vent": mat("vent_slot", (0.006, 0.006, 0.007), 0.0, 0.9),
    "button": mat("button_face", (0.07, 0.074, 0.08), 0.15, 0.45),
    "rubber": mat("rubber_foot", (0.02, 0.02, 0.02), 0.0, 0.95),
    "ring": mat("power_ring_frosted", (0.55, 0.57, 0.6), 0.0, 0.5, alpha=0.32),
    # LEDs: an opaque tinted epoxy lens plus a tiny die that is the actual light source.
    # Emission starts at zero (all LEDs default off); dropin.js drives it from the manifest.
    "pwr_lens": mat("led_power_lens", (0.2, 0.03, 0.03), 0.0, 0.25, (0, 0, 0), alpha=0.6),
    "pwr_die": mat("led_power_die", (0.07, 0.01, 0.01), 0.0, 0.5, (0, 0, 0)),
    "sta_lens": mat("led_status_lens", (0.3, 0.13, 0.02), 0.0, 0.25, (0, 0, 0), alpha=0.6),
    "sta_die": mat("led_status_die", (0.11, 0.05, 0.008), 0.0, 0.5, (0, 0, 0)),
    "bar_lens": mat("cpu_bar_lens", (0.08, 0.06, 0.05), 0.0, 0.35, (0, 0, 0)),
    "bar_core": mat("cpu_bar_core", (0.035, 0.027, 0.022), 0.0, 0.5, (0, 0, 0)),
    "lnk_lens": mat("led_link_lens", (0.04, 0.16, 0.05), 0.0, 0.3, (0, 0, 0)),
    "lnk_die": mat("led_link_die", (0.014, 0.055, 0.018), 0.0, 0.5, (0, 0, 0)),
    "act_lens": mat("led_activity_lens", (0.3, 0.13, 0.02), 0.0, 0.3, (0, 0, 0)),
    "act_die": mat("led_activity_die", (0.11, 0.05, 0.008), 0.0, 0.5, (0, 0, 0)),
    **rj45_materials(),
}


def paint(mesh, key):
    mesh.visual = TextureVisuals(material=M[key])
    return mesh


# -------------------------------------------------------------- primitives --
def box(size, center, key):
    m = trimesh.creation.box(extents=size)
    m.apply_translation(center)
    return paint(m, key)


def rbox(w, h, d, r, cy, key, cz=0.0):
    """Rounded-rectangle footprint (XZ), extruded along Y."""
    poly = sbox(-w / 2, -d / 2, w / 2, d / 2).buffer(-r).buffer(r, quad_segs=8)
    m = trimesh.creation.extrude_polygon(poly, h)
    m.apply_transform(trimesh.transformations.rotation_matrix(-np.pi / 2, [1, 0, 0]))
    m.apply_translation([0, cy - h / 2, cz])
    return paint(m, key)


def cyl_z(r, length, center, key, sections=28):
    m = trimesh.creation.cylinder(radius=r, height=length, sections=sections)
    m.apply_translation(center)
    return paint(m, key)


def cyl_y(r, length, center, key, sections=28):
    m = trimesh.creation.cylinder(radius=r, height=length, sections=sections)
    m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))
    m.apply_translation(center)
    return paint(m, key)


def ring_z(r_in, r_out, length, center, key):
    m = trimesh.creation.annulus(r_min=r_in, r_max=r_out, height=length, sections=48)
    m.apply_translation(center)
    return paint(m, key)


static = {}
CUT = {"front": [], "rear": [], "body": [], "lid": []}


def add(mesh, key):
    static.setdefault(key, []).append(mesh)


def vent(surface, size, center, floor_offset):
    """Cut a real slot into a surface and put a black floor at the bottom so it reads as a hole.
    size = cutter extents, center = cutter center, floor_offset = (dx, dy, dz) from center to floor."""
    c = trimesh.creation.box(extents=size)
    c.apply_translation(center)
    CUT[surface].append(c)
    fs = [v if abs(o) < 1e-12 else 0.0001 for v, o in zip(size, floor_offset)]
    fs = [f * 0.98 if abs(o) < 1e-12 else f for f, o in zip(fs, floor_offset)]
    add(box(fs, np.add(center, floor_offset), "void"), "void")


def cut(mesh, surface):
    if not CUT[surface]:
        return mesh
    return trimesh.boolean.difference([mesh] + CUT[surface], engine="manifold")


def port(shell_size, void_size, center, face_z, outward, insert=None, insert_key="insert"):
    """Thin chrome bezel + dark void (+ optional tongue). outward = +1 front, -1 rear."""
    x, y = center
    add(box((*shell_size, 0.0006), (x, y, face_z + outward * 0.0001), "chrome"), "chrome")
    add(box((*void_size, 0.0007), (x, y, face_z + outward * 0.0002), "void"), "void")
    if insert:
        (iw, ih), dy = insert
        add(box((iw, ih, 0.00075), (x, y + dy, face_z + outward * 0.0002), insert_key), insert_key)


def round_port(r_shell, r_void, center, face_z, outward, pin=None):
    x, y = center
    add(cyl_z(r_shell, 0.0006, (x, y, face_z + outward * 0.0001), "chrome", 32), "chrome")
    add(cyl_z(r_void, 0.0007, (x, y, face_z + outward * 0.0002), "void", 32), "void")
    if pin:
        add(cyl_z(pin, 0.0010, (x, y, face_z + outward * 0.0003), "insert", 16), "insert")


# ---------------------------------------------------------------- chassis --
BODY = rbox(W, BODY_TOP - FOOT_H, D, 0.008, (BODY_TOP + FOOT_H) / 2, "chassis")
LID = rbox(W - 0.008, LID_T, D - 0.008, 0.006, BODY_TOP + LID_T / 2, "panel")
LID_TOP = BODY_TOP + LID_T
vent("lid", (W - 0.03, 0.0008, 0.0012), (0, LID_TOP, D / 2 - 0.022), (0, -0.0004 + 0.00005, 0))   # seam groove

# ------------------------------------------------------------ front (+Z) --
BZ = FZ + 0.0008
FRONT = box((W - 0.006, 0.030, 0.0016), (0, 0.021, BZ), "panel")
FF = BZ + 0.0008  # front face of the panel
port((0.0081, 0.0024), (0.0075, 0.0018), (-0.044, 0.0215), FF, +1)                       # USB-C
for x in (-0.028, -0.0125):                                                               # USB-A x2
    port((0.0126, 0.0052), (0.0120, 0.0046), (x, 0.0215), FF, +1, ((0.0108, 0.0016), 0.0009), "usb_blue")
round_port(0.0019, 0.0016, (0.002, 0.0215), FF, +1)                                       # 3.5 mm jack
for row in range(5):                                                                      # vent field
    y = 0.0125 + row * 0.0041
    off = 0.0045 if row % 2 else 0.0
    for i in range(7):
        x = 0.016 + off + i * 0.0095
        if x > 0.083:
            continue
        vent("front", (0.0068, 0.0013, 0.0024), (x, y, FF), (0, 0, -0.0012 + 0.00005))
CUT["front"].append(trimesh.creation.box(extents=(0.0022, 0.0022, 0.0016)).apply_translation((-0.058, 0.0215, FF)))
# frosted ring around the power button (thin, slightly opaque white plastic)
add(ring_z(0.0048, 0.0052, 0.0013, (PWR[0], PWR[1], FF + 0.00065), "ring"), "ring")

# ------------------------------------------------------------- rear (-Z) --
REAR = box((W - 0.006, 0.030, 0.0016), (0, 0.021, RZ - 0.0008), "panel")
RF = RZ - 0.0016  # rear face
round_port(0.0036, 0.0032, (0.077, 0.0215), RF, -1, pin=0.0008)                           # DC in
port((0.0146, 0.0052), (0.0140, 0.0046), (0.057, 0.0215), RF, -1)                         # HDMI
port((0.0162, 0.0052), (0.0156, 0.0046), (0.036, 0.0215), RF, -1)                         # DisplayPort
for y in (0.0160, 0.0265):                                                                # USB-A x2
    port((0.0126, 0.0052), (0.0120, 0.0046), (0.015, y), RF, -1, ((0.0108, 0.0016), 0.0009), "usb_blue")
ETH_X, ETH_Y = -0.008, 0.0200                                                             # RJ45
JACK_STATICS, JACK_CUTS, JACK_PARTS, ETH_PLUG = rj45((ETH_X, ETH_Y), RF, -1, "eth_led_link", "eth_led_activity")
for mesh, key in JACK_STATICS:
    add(mesh, key)
CUT["rear"] += JACK_CUTS
CUT["body"] += [c.copy() for c in JACK_CUTS]
add(box((0.0035, 0.0018, 0.0006), (-0.024, 0.0215, RF - 0.0001), "void"), "void")        # lock slot
for row in range(6):                                                                      # exhaust grid
    for col in range(9):
        x = -0.034 - col * 0.0058
        y = 0.0105 + row * 0.0040
        if x < -0.084:
            continue
        vent("rear", (0.0040, 0.0024, 0.0024), (x, y, RF), (0, 0, 0.0012 - 0.00005))

# ------------------------------------------------------------ side vents --
for sx in (-1, 1):
    for i in range(14):
        z = -0.050 + i * 0.0072
        vent("body", (0.003, 0.016, 0.0028), (sx * W / 2, 0.021, z), (-sx * (0.0015 - 0.00005), 0, 0))

# ------------------------------------------------------------------ feet --
for fx in (-0.068, 0.068):
    for fz in (-0.068, 0.068):
        add(cyl_y(0.0075, FOOT_H, (fx, FOOT_H / 2, fz), "rubber", 24), "rubber")

# ----------------------------------------------------- interactive parts --
# A part is a node; lights are groups of a lens mesh and a die mesh.
PARTS = {
    "power_button": [("power_button", paint(trimesh.boolean.difference([
        cyl_z(0.0046, 0.0012, (PWR[0], PWR[1], FF + 0.0006), "button", 48),
        trimesh.creation.cylinder(radius=0.0009, height=0.0008, sections=32).apply_translation((PWR[0], PWR[1], FF + 0.0012)),
    ], engine="manifold"), "button"), "button")],
    # flush with the button face; the die sits inside the translucent lens
    "power_led": [
        ("power_led_lens", cyl_z(0.00088, 0.0004, (PWR[0], PWR[1], FF + 0.0010), "pwr_lens", 32), "pwr_lens"),
        ("power_led_die", cyl_z(0.00035, 0.00012, (PWR[0], PWR[1], FF + 0.00095), "pwr_die", 16), "pwr_die"),
    ],
    # flush with the front panel; the die sits inside the translucent lens
    "status_led": [
        ("status_led_lens", box((0.00218, 0.00218, 0.0008), (-0.058, 0.0215, FF - 0.0004), "sta_lens"), "sta_lens"),
        ("status_led_die", box((0.0007, 0.0007, 0.00015), (-0.058, 0.0215, FF - 0.00045), "sta_die"), "sta_die"),
    ],
    "accent_bar": [
        ("accent_bar_lens", box((0.150, 0.0011, 0.0006), (0.0, 0.0078, FF + 0.0002), "bar_lens"), "bar_lens"),
        ("accent_bar_core", box((0.148, 0.00035, 0.0002), (0.0, 0.0078, FF + 0.0006), "bar_core"), "bar_core"),
    ],
}


PARTS.update(JACK_PARTS)

# ------------------------------------------------------------- assemble --
def shade(mesh, key):
    """Hard edges on flats, smooth across rounded corners and cylinders."""
    return paint(trimesh.graph.smooth_shade(mesh, angle=np.radians(35)), key)


def box_mapped(mesh, key):
    """Per-face box projection so thin edges get undistorted texture too (no stretching)."""
    mesh = mesh.copy()
    mesh.unmerge_vertices()
    fn = mesh.face_normals
    ax = np.abs(fn).argmax(axis=1)
    sg = np.sign(fn[np.arange(len(fn)), ax])
    v = mesh.vertices.reshape(-1, 3, 3) if False else mesh.vertices[mesh.faces]   # (F,3,3)
    uv = np.zeros((len(fn), 3, 2))
    for f in range(len(fn)):
        p = v[f]
        if ax[f] == 1:                     # top / bottom: u = x, v = -z
            uv[f] = np.column_stack([p[:, 0], -p[:, 2]])
        elif ax[f] == 2:                   # front (+z): u = x ; rear (-z): u = -x ; v = -y
            uv[f] = np.column_stack([p[:, 0] * sg[f], -p[:, 1]])
        else:                              # sides: +x: u = -z ; -x: u = z ; v = -y
            uv[f] = np.column_stack([-p[:, 2] * sg[f], -p[:, 1]])
    out = trimesh.Trimesh(vertices=v.reshape(-1, 3), faces=np.arange(len(fn) * 3).reshape(-1, 3), process=False)
    out.visual = TextureVisuals(uv=uv.reshape(-1, 2) / GRIP_TILE, material=M[key])
    return out


add(shade(cut(BODY, "body"), "chassis"), "chassis")
for mesh, surface in ((LID, "lid"), (FRONT, "front"), (REAR, "rear")):
    add(paint(cut(mesh, surface), "panel"), "panel")

ROOT = "minipc_1l"
scene = trimesh.Scene()
scene.graph.update(frame_from=scene.graph.base_frame, frame_to=ROOT, matrix=np.eye(4))
for key, meshes in static.items():
    merged = trimesh.util.concatenate(meshes)
    merged = box_mapped(merged, key) if key == "panel" else shade(merged, key)
    scene.add_geometry(merged, node_name=f"body_{key}", geom_name=f"body_{key}", parent_node_name=ROOT)

PARENT = {"power_led": "power_button"}   # the LED rides along when the button is pressed
for part, meshes in PARTS.items():
    if len(meshes) == 1:
        name, mesh, key = meshes[0]
        scene.add_geometry(shade(mesh, key), node_name=name, geom_name=name, parent_node_name=ROOT)
        continue
    scene.graph.update(frame_from=PARENT.get(part, ROOT), frame_to=part, matrix=np.eye(4))
    for name, mesh, key in meshes:
        scene.add_geometry(shade(mesh, key), node_name=name, geom_name=name, parent_node_name=part)

# ---------------------------------------------------------------- anchors --
# name: (position in meters, outward normal, use). Each becomes an empty node "anchor_<name>"
# whose local +Z points along the normal, and is also written to the manifest, where its
# position/normal can be edited later without rebuilding the model.
UP, DOWN, FWD, BACK, LEFT, RIGHT = (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1), (-1, 0, 0), (1, 0, 0)
FO = FF + 0.001          # just proud of the front face
RO = RF - 0.001          # just proud of the rear face
SX = W / 2 + 0.001       # just proud of a side
ANCHORS = {
    # whole-object placement
    "top":          ([0.0, TOP, 0.0], UP, "stack another unit or place an object on top"),
    "bottom":       ([0.0, 0.0, 0.0], DOWN, "seat on a surface (same as the origin)"),
    "front":        ([0.0, 0.021, FO], FWD, "front face center: camera focus, labels"),
    "left":         ([-SX, 0.021, 0.0], LEFT, "left side center"),
    "right":        ([SX, 0.021, 0.0], RIGHT, "right side center"),
    "top_label":    ([0.045, TOP, -0.055], UP, "flat spot on the lid for a sticker or tag"),
    # rear ports (cable endpoints)
    "eth0":         (ETH_PLUG, BACK, "RJ45 network cable: center of the port opening"),
    "power_in":     ([0.077, 0.0215, RO], BACK, "DC power cable"),
    "hdmi":         ([0.057, 0.0215, RO], BACK, "HDMI cable"),
    "displayport":  ([0.036, 0.0215, RO], BACK, "DisplayPort cable"),
    "usb_rear_1":   ([0.015, 0.0160, RO], BACK, "rear USB-A, lower"),
    "usb_rear_2":   ([0.015, 0.0265, RO], BACK, "rear USB-A, upper"),
    # front ports and controls
    "usb_c":        ([-0.044, 0.0215, FO], FWD, "front USB-C"),
    "usb_front_1":  ([-0.028, 0.0215, FO], FWD, "front USB-A, left"),
    "usb_front_2":  ([-0.0125, 0.0215, FO], FWD, "front USB-A, right"),
    "audio":        ([0.002, 0.0215, FO], FWD, "3.5 mm audio jack"),
    "power_button": ([PWR[0], PWR[1], FF + 0.0022], FWD, "power button face: pointer target, tooltip"),
    "status_led":   ([-0.058, 0.0215, FO], FWD, "status LED: tooltip or callout"),
    "cpu_bar":      ([0.0, 0.0078, FO], FWD, "center of the CPU-load light bar"),
    # airflow (particle effects, heat haze)
    "intake_front": ([0.05, 0.021, FO], FWD, "front intake vents"),
    "intake_left":  ([-SX, 0.021, -0.003], LEFT, "left intake vents"),
    "intake_right": ([SX, 0.021, -0.003], RIGHT, "right intake vents"),
    "exhaust":      ([-0.059, 0.0205, RO], BACK, "rear exhaust grille"),
}


def facing(normal):
    """Rotation taking local +Z onto the given normal."""
    z = np.array([0.0, 0.0, 1.0]); n = np.array(normal, float); n /= np.linalg.norm(n)
    if np.allclose(n, z):
        return np.eye(4)
    if np.allclose(n, -z):
        return trimesh.transformations.rotation_matrix(np.pi, [0, 1, 0])
    axis = np.cross(z, n)
    return trimesh.transformations.rotation_matrix(np.arccos(np.clip(z @ n, -1, 1)), axis)


for name, (pos, nrm, _) in ANCHORS.items():
    T4 = trimesh.transformations.translation_matrix(pos) @ facing(nrm)
    scene.graph.update(frame_from=ROOT, frame_to=f"anchor_{name}", matrix=T4)

glb = trimesh.exchange.gltf.export_glb(scene, include_normals=True)
with open(f"{OUT}/model.glb", "wb") as f:
    f.write(glb)
bounds = scene.bounds
size = (bounds[1] - bounds[0]).round(4).tolist()
center = ((bounds[0] + bounds[1]) / 2).round(4).tolist()
tris = int(sum(len(g.faces) for g in scene.geometry.values()))

# ------------------------------- post-process: tangents for the box-mapped panel --
g = GLTF2().load_binary(f"{OUT}/model.glb")
blob = bytearray(g.binary_blob())
for mesh in g.meshes:
    if mesh.name != "body_panel":
        continue
    prim = mesh.primitives[0]
    acc = g.accessors[prim.attributes.NORMAL]
    bv = g.bufferViews[acc.bufferView]
    off = (bv.byteOffset or 0) + (acc.byteOffset or 0)
    n = np.frombuffer(bytes(blob[off:off + acc.count * 12]), dtype=np.float32).reshape(-1, 3)
    ax = np.abs(n).argmax(axis=1)
    sg = np.sign(n[np.arange(len(n)), ax])
    T = np.zeros((len(n), 3)); B = np.zeros((len(n), 3))
    top = ax == 1; fz = ax == 2; sx = ax == 0
    T[top] = [1, 0, 0];               B[top] = [0, 0, -1]
    T[fz, 0] = sg[fz];                B[fz] = [0, -1, 0]
    T[sx, 2] = -sg[sx];               B[sx] = [0, -1, 0]
    wsign = np.sign(np.einsum("ij,ij->i", np.cross(n, T), B))
    wsign[wsign == 0] = 1
    tan = np.column_stack([T, wsign]).astype(np.float32)
    while len(blob) % 4:
        blob.append(0)
    start = len(blob)
    blob.extend(tan.tobytes())
    g.bufferViews.append(BufferView(buffer=0, byteOffset=start, byteLength=tan.nbytes, target=34962))
    g.accessors.append(Accessor(bufferView=len(g.bufferViews) - 1, componentType=FLOAT, count=len(tan), type="VEC4"))
    prim.attributes.TANGENT = len(g.accessors) - 1
for m in g.materials:
    if m.name == "port_void":
        m.extensions = {**(m.extensions or {}), "KHR_materials_specular": {"specularFactor": 0.0}}
g.extensionsUsed = sorted(set((g.extensionsUsed or []) + ["KHR_materials_specular"]))
while len(blob) % 4:
    blob.append(0)
g.buffers[0].byteLength = len(blob)
g.set_binary_blob(bytes(blob))
g.save_binary(f"{OUT}/model.glb")
nbytes = os.path.getsize(f"{OUT}/model.glb")

# --------------------------------------------------------------- manifest --
AMBER = [1.0, 0.22, 0.0]
LED_LAYERS = lambda p: {f"{p}_die": {"intensity": 1.0, "glow": 1.0},
                        f"{p}_lens": {"intensity": 0.35, "glow": 0.12}}

manifest = {
    "schema": "dropin/1",
    "id": "minipc-1l",
    "name": "Mini PC 1L",
    "description": "Original 1-liter small-form-factor PC. Charcoal painted-metal panels with a stipple finish and recessed vent slots, black-chrome port rims, blue USB 3 tongues, "
                   "a power button with a frosted ring and a red center LED, an amber status LED, a CPU-load light bar, "
                   "and rear RJ45 link and activity LEDs.",
    "version": "1.7.0",
    "model": "model.glb",
    "units": "m",
    "up": "+Y",
    "front": "+Z",
    "origin": "bottom-center",
    "size": size,
    "collider": {"type": "box", "size": size, "center": center},
    "stats": {"triangles": tris, "bytes": nbytes},
    "lighting": {
        "note": "emissive/intensity give the LED's own color (keep at or below 1 so tone mapping does not wash it out); "
                "glow is the halo strength for a selective bloom pass such as dropin-glow.js",
    },
    "anchors": {name: {"node": f"anchor_{name}", "position": [round(float(v), 5) for v in pos],
                       "normal": list(nrm), "use": use}
                for name, (pos, nrm, use) in ANCHORS.items()},
    "parts": {
        "power_button": {"node": "power_button", "role": "button", "event": "press"},
        "power_led": {
            "node": "power_led", "role": "light", "default": "off",
            "note": "tiny red LED in the center of the power button",
            "layers": LED_LAYERS("power_led"),
            "states": {"off": {"emissive": [0, 0, 0], "glow": 0},
                       "on": {"emissive": [0.6, 0.01, 0.0], "intensity": 1.0, "glow": 0.9},
                       "sleep": {"emissive": [0.6, 0.01, 0.0], "intensity": 1.0, "glow": 0.9, "pulseHz": 0.4}}},
        "status_led": {
            "node": "status_led", "role": "light", "default": "off",
            "layers": LED_LAYERS("status_led"),
            "states": {"off": {"emissive": [0, 0, 0], "glow": 0},
                       "on": {"emissive": AMBER, "intensity": 1.0, "glow": 1.6},
                       "busy": {"emissive": AMBER, "intensity": 1.0, "glow": 1.6, "blinkHz": 6},
                       "fault": {"emissive": [1.0, 0.02, 0.0], "intensity": 1.0, "glow": 1.9, "blinkHz": 2},
                       "locate": {"emissive": [0.08, 0.32, 1.0], "intensity": 1.0, "glow": 1.8, "blinkHz": 1.5}}},
        "cpu_load": {
            "node": "accent_bar", "role": "gauge", "label": "CPU load", "unit": "%",
            "min": 10, "max": 100, "default": 10, "defaultState": "off",
            "layers": {"accent_bar_core": {"intensity": 1.0, "glow": 1.0},
                       "accent_bar_lens": {"intensity": 0.4, "glow": 0.18}},
            "ramp": {
                "note": "t = (value - min) / (max - min). Color: piecewise-linear between stops. "
                        "intensity = lerp(intensity[0], intensity[1], t). "
                        "glow = base + gain * t^power + surge.gain * max(0, (t - surge.from) / (1 - surge.from))^2",
                "stops": [[0.0, [0.45, 0.85, 0.02]],
                          [0.3, [1.0, 0.55, 0.0]],
                          [0.55, [1.0, 0.22, 0.0]],
                          [0.7, [1.0, 0.06, 0.0]],
                          [0.8, [1.0, 0.0, 0.0]],
                          [1.0, [1.0, 0.0, 0.0]]],
                "intensity": [0.55, 1.0],
                "glow": {"base": 0.2, "gain": 1.2, "power": 2.2, "surge": {"from": 0.85, "gain": 3.6}}}},
        "eth_led_link": {
            "node": "eth_led_link", "role": "light", "default": "off",
            "layers": LED_LAYERS("eth_led_link"),
            "states": {"off": {"emissive": [0, 0, 0], "glow": 0},
                       "on": {"emissive": [0.04, 0.82, 0.1], "intensity": 1.0, "glow": 1.3}}},
        "eth_led_activity": {
            "node": "eth_led_activity", "role": "light", "default": "off",
            "layers": LED_LAYERS("eth_led_activity"),
            "states": {"off": {"emissive": [0, 0, 0], "glow": 0},
                       "traffic": {"emissive": AMBER, "intensity": 1.0, "glow": 1.4, "blinkHz": 9}}},
    },
    "fade": {"shadowCasters": ["body_chassis"],
             "note": "While opacity < 1 only these meshes cast shadows, so the light crosses a single closed shell and shadow density tracks opacity."},
    "presets": {
        "off": {"power_led": "off", "status_led": "off", "cpu_load": "off", "eth_led_link": "off", "eth_led_activity": "off"},
        "on": {"power_led": "on", "status_led": "off", "cpu_load": "on", "eth_led_link": "on", "eth_led_activity": "off"},
        "busy": {"power_led": "on", "status_led": "busy", "cpu_load": "on", "eth_led_link": "on", "eth_led_activity": "traffic"},
        "sleep": {"power_led": "sleep", "status_led": "off", "cpu_load": "off", "eth_led_link": "on", "eth_led_activity": "off"},
    },
    "health": {
        "note": "setHealth(name) overlays these on whatever states are set; setHealth('ok') restores them. lights: per-part state overrides. allOff: every light and gauge shows off. dim: body color multiplier.",
        "fault": {"lights": {"status_led": "fault"}},
        "locate": {"lights": {"status_led": "locate"}},
        "down": {"allOff": True, "dim": 0.45},
    },
}
with open(f"{OUT}/manifest.json", "w") as f:
    json.dump(manifest, f, indent=2)
print(json.dumps({"size": size, "tris": tris, "bytes": nbytes}))
