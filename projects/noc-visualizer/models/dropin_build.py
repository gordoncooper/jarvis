"""Shared helpers for building dropin/1 models (same look as minipc-1l).

Needs: trimesh, shapely, mapbox-earcut, manifold3d, pillow, pygltflib
"""
import numpy as np
import trimesh
from trimesh.visual.material import PBRMaterial
from trimesh.visual import TextureVisuals
from shapely.geometry import box as sbox
from PIL import Image
from pygltflib import GLTF2, Accessor, BufferView, FLOAT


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
    nrm = np.dstack([-dx * 2.4, dy * 2.4, np.ones_like(h)])
    nrm /= np.linalg.norm(nrm, axis=2, keepdims=True)
    return Image.fromarray(((nrm * 0.5 + 0.5) * 255).round().astype(np.uint8), "RGB")


GRIP = grip_normal_map()
GRIP_TILE = 0.014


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


def family_materials():
    """The shared material set of the family (identical values to minipc-1l v1.5)."""
    return {
        "chassis": mat("chassis_graphite", (0.045, 0.047, 0.052), 0.32, 0.5),
        "panel": mat("panel_painted_grip", (0.018, 0.018, 0.02), 0.35, 0.58, normal=GRIP),
        "void": mat("port_void", (0.0, 0.0, 0.0), 0.0, 1.0),
        "insert": mat("port_insert", (0.16, 0.16, 0.17), 0.3, 0.5),
        "chrome": mat("port_black_chrome", (0.46, 0.46, 0.48), 1.0, 0.05),
        "rubber": mat("rubber_foot", (0.02, 0.02, 0.02), 0.0, 0.95),
        "bar_lens": mat("light_bar_lens", (0.08, 0.06, 0.05), 0.0, 0.35, (0, 0, 0)),
        "bar_core": mat("light_bar_core", (0.035, 0.027, 0.022), 0.0, 0.5, (0, 0, 0)),
    }


def led_materials(key, lens_color, die_color):
    """Translucent epoxy lens (flush) + die that is darker than the lens when off."""
    return {
        f"{key}_lens": mat(f"led_{key}_lens", lens_color, 0.0, 0.25, (0, 0, 0), alpha=0.6),
        f"{key}_die": mat(f"led_{key}_die", die_color, 0.0, 0.5, (0, 0, 0)),
    }


# -------------------------------------------------------------- primitives --
class Builder:
    def __init__(self, materials):
        self.M = materials
        self.static = {}
        self.cuts = {}

    def paint(self, mesh, key):
        mesh.visual = TextureVisuals(material=self.M[key])
        return mesh

    def box(self, size, center, key):
        m = trimesh.creation.box(extents=size)
        m.apply_translation(center)
        return self.paint(m, key)

    def rbox(self, w, h, d, r, cy, key):
        poly = sbox(-w / 2, -d / 2, w / 2, d / 2).buffer(-r).buffer(r, quad_segs=8)
        m = trimesh.creation.extrude_polygon(poly, h)
        m.apply_transform(trimesh.transformations.rotation_matrix(-np.pi / 2, [1, 0, 0]))
        m.apply_translation([0, cy - h / 2, 0])
        return self.paint(m, key)

    def cyl_z(self, r, length, center, key, sections=28):
        m = trimesh.creation.cylinder(radius=r, height=length, sections=sections)
        m.apply_translation(center)
        return self.paint(m, key)

    def cyl_y(self, r, length, center, key, sections=28):
        m = trimesh.creation.cylinder(radius=r, height=length, sections=sections)
        m.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))
        m.apply_translation(center)
        return self.paint(m, key)

    def add(self, mesh, key):
        self.static.setdefault(key, []).append(mesh)

    def cutter(self, surface, mesh):
        self.cuts.setdefault(surface, []).append(mesh)

    def vent(self, surface, size, center, floor_offset):
        """A real slot cut into a surface, with a black floor so it reads as a hole."""
        c = trimesh.creation.box(extents=size)
        c.apply_translation(center)
        self.cutter(surface, c)
        fs = [0.0001 if abs(o) > 1e-12 else v * 0.98 for v, o in zip(size, floor_offset)]
        self.add(self.box(fs, np.add(center, floor_offset), "void"), "void")

    def cut(self, mesh, surface):
        cs = self.cuts.get(surface)
        return trimesh.boolean.difference([mesh] + cs, engine="manifold") if cs else mesh

    def port(self, shell, void, center, face_z, outward, insert=None, insert_key="insert"):
        x, y = center
        self.add(self.box((*shell, 0.0006), (x, y, face_z + outward * 0.0001), "chrome"), "chrome")
        self.add(self.box((*void, 0.0007), (x, y, face_z + outward * 0.0002), "void"), "void")
        if insert:
            (iw, ih), dy = insert
            self.add(self.box((iw, ih, 0.00075), (x, y + dy, face_z + outward * 0.0002), insert_key), insert_key)

    def round_port(self, r_shell, r_void, center, face_z, outward, pin=None):
        x, y = center
        self.add(self.cyl_z(r_shell, 0.0006, (x, y, face_z + outward * 0.0001), "chrome", 32), "chrome")
        self.add(self.cyl_z(r_void, 0.0007, (x, y, face_z + outward * 0.0002), "void", 32), "void")
        if pin:
            self.add(self.cyl_z(pin, 0.0010, (x, y, face_z + outward * 0.0003), "insert", 16), "insert")

    # ------------------------------------------------------------ shading --
    def shade(self, mesh, key):
        return self.paint(trimesh.graph.smooth_shade(mesh, angle=np.radians(35)), key)

    def box_mapped(self, mesh, key):
        """Per-face box projection so thin edges get undistorted texture."""
        mesh = mesh.copy()
        mesh.unmerge_vertices()
        fn = mesh.face_normals
        ax = np.abs(fn).argmax(axis=1)
        sg = np.sign(fn[np.arange(len(fn)), ax])
        v = mesh.vertices[mesh.faces]
        uv = np.zeros((len(fn), 3, 2))
        for f in range(len(fn)):
            p = v[f]
            if ax[f] == 1:
                uv[f] = np.column_stack([p[:, 0], -p[:, 2]])
            elif ax[f] == 2:
                uv[f] = np.column_stack([p[:, 0] * sg[f], -p[:, 1]])
            else:
                uv[f] = np.column_stack([-p[:, 2] * sg[f], -p[:, 1]])
        out = trimesh.Trimesh(vertices=v.reshape(-1, 3), faces=np.arange(len(fn) * 3).reshape(-1, 3), process=False)
        out.visual = TextureVisuals(uv=uv.reshape(-1, 2) / GRIP_TILE, material=self.M[key])
        return out


def facing(normal):
    """Rotation taking local +Z onto the given normal."""
    z = np.array([0.0, 0.0, 1.0]); n = np.array(normal, float); n /= np.linalg.norm(n)
    if np.allclose(n, z):
        return np.eye(4)
    if np.allclose(n, -z):
        return trimesh.transformations.rotation_matrix(np.pi, [0, 1, 0])
    return trimesh.transformations.rotation_matrix(np.arccos(np.clip(z @ n, -1, 1)), np.cross(z, n))


def post_process(path, panel_mesh="body_panel", void_material="port_void"):
    """Add analytic tangents to the box-mapped panel and remove specular from port voids."""
    g = GLTF2().load_binary(path)
    blob = bytearray(g.binary_blob())
    for mesh in g.meshes:
        if mesh.name != panel_mesh:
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
        T[top] = [1, 0, 0]; B[top] = [0, 0, -1]
        T[fz, 0] = sg[fz]; B[fz] = [0, -1, 0]
        T[sx, 2] = -sg[sx]; B[sx] = [0, -1, 0]
        w = np.sign(np.einsum("ij,ij->i", np.cross(n, T), B)); w[w == 0] = 1
        tan = np.column_stack([T, w]).astype(np.float32)
        while len(blob) % 4:
            blob.append(0)
        start = len(blob)
        blob.extend(tan.tobytes())
        g.bufferViews.append(BufferView(buffer=0, byteOffset=start, byteLength=tan.nbytes, target=34962))
        g.accessors.append(Accessor(bufferView=len(g.bufferViews) - 1, componentType=FLOAT, count=len(tan), type="VEC4"))
        prim.attributes.TANGENT = len(g.accessors) - 1
    for m in g.materials:
        if m.name == void_material:
            m.extensions = {**(m.extensions or {}), "KHR_materials_specular": {"specularFactor": 0.0}}
    g.extensionsUsed = sorted(set((g.extensionsUsed or []) + ["KHR_materials_specular"]))
    while len(blob) % 4:
        blob.append(0)
    g.buffers[0].byteLength = len(blob)
    g.set_binary_blob(bytes(blob))
    g.save_binary(path)


LED_LAYERS = lambda p: {f"{p}_die": {"intensity": 1.0, "glow": 1.0},
                        f"{p}_lens": {"intensity": 0.35, "glow": 0.12}}

# the family's light-bar ramp (same as minipc-1l cpu_load)
BAR_RAMP = {
    "note": "t = (value - min) / (max - min). Color: piecewise-linear between stops. "
            "intensity = lerp(intensity[0], intensity[1], t). "
            "glow = base + gain * t^power + surge.gain * max(0, (t - surge.from) / (1 - surge.from))^2",
    "stops": [[0.0, [0.45, 0.85, 0.02]], [0.3, [1.0, 0.55, 0.0]], [0.55, [1.0, 0.22, 0.0]],
              [0.7, [1.0, 0.06, 0.0]], [0.8, [1.0, 0.0, 0.0]], [1.0, [1.0, 0.0, 0.0]]],
    "intensity": [0.55, 1.0],
    "glow": {"base": 0.2, "gain": 1.2, "power": 2.2, "surge": {"from": 0.85, "gain": 3.6}},
}
GREEN = [0.04, 0.82, 0.1]
AMBER = [1.0, 0.22, 0.0]


# ------------------------------------------------------------------ RJ45 --
# One shared Ethernet jack for every object in the family.
# Front view (outward = +1) or rear view (outward = -1); dimensions in meters, center = shield center.
#   shield (black chrome)   16.0 x 14.0 mm, 0.5 mm frame, 0.25 mm proud of the panel
#   housing (dark plastic)  15.0 x 13.0 mm, flush with the panel, 9 mm deep
#   opening                 11.7 x 7.0 mm + latch notch 6.0 x 2.5 mm on top, 8.8 mm deep, black floor
#   contacts                8 gold fingers on the bottom inside wall, 1.02 mm pitch
#   LEDs                    link (left) and activity (right) in the top corners, flush translucent lens + die
RJ45 = dict(shield=(0.0160, 0.0140), housing=(0.0150, 0.0130), depth=0.009,
            opening=(0.0117, 0.0070), opening_dy=-0.0020, notch=(0.0060, 0.0025),
            led=(0.0024, 0.0014), led_dx=0.0052, led_dy=0.0043)


def rj45_materials():
    return {
        "jack": mat("rj45_housing", (0.018, 0.018, 0.02), 0.0, 0.7),
        "gold": mat("rj45_contact_gold", (0.8, 0.6, 0.27), 1.0, 0.45),
        **led_materials("jlink", (0.04, 0.18, 0.05), (0.012, 0.05, 0.016)),
        **led_materials("jact", (0.3, 0.13, 0.02), (0.11, 0.05, 0.008)),
    }


def rj45(center, face_z, outward, link_name, act_name):
    """Return (statics [(mesh, key)], cutters [mesh], parts {part: [(mesh_name, mesh, key)]}, plug_point).
    `cutters` must be subtracted from the panel the jack sits in and from the body behind it."""
    S = RJ45
    x, y = center
    d = -outward                                   # direction into the object
    def at(dz):                                    # z for a point dz meters into the object
        return face_z + d * dz
    def bx(size, cx, cy, cz):
        m = trimesh.creation.box(extents=size); m.apply_translation((cx, cy, cz)); return m
    def paint(m, key, M):
        m.visual = TextureVisuals(material=M[key]); return m
    M = {**family_materials(), **rj45_materials()}

    hw, hh = S["housing"]; ow, oh = S["opening"]; nw, nh = S["notch"]; dep = S["depth"]
    oy = y + S["opening_dy"]                       # opening center
    ny = oy + oh / 2 + nh / 2                      # notch center (on top of the opening)
    lw, lh = S["led"]
    lys = y + S["led_dy"]
    led_xs = (x - outward * S["led_dx"], x + outward * S["led_dx"])   # link on the viewer's left

    # pocket in the panel/body that the housing fills
    cutters = [bx((hw + 0.0002, hh + 0.0002, dep * 2), x, y, face_z)]

    # housing: block minus the opening (with notch) minus the two LED pockets
    housing = bx((hw, hh, dep), x, y, at(dep / 2))
    holes = [bx((ow, oh, dep * 2), x, oy, face_z), bx((nw, nh + 0.0002, dep * 2), x, ny - 0.0001, face_z)]
    holes += [bx((lw + 0.0001, lh + 0.0001, 0.0016), lx, lys, face_z) for lx in led_xs]
    housing = trimesh.boolean.difference([housing] + holes, engine="manifold")
    statics = [(paint(housing, "jack", M), "jack")]

    # non-reflective black liner on the opening walls (one piece, so the notch stays open into the opening)
    t = 0.00015
    ld = dep - 0.0004
    lz = at(0.0003 + ld / 2)
    outer = trimesh.boolean.union([bx((ow, oh, ld), x, oy, lz), bx((nw, nh, ld), x, ny, lz)], engine="manifold")
    inner = trimesh.boolean.union([bx((ow - 2 * t, oh - 2 * t, ld * 2), x, oy, lz),
                                   bx((nw - 2 * t, nh + oh / 2, ld * 2), x, ny - oh / 4 - t, lz)], engine="manifold")
    liner = trimesh.boolean.difference([outer, inner], engine="manifold")
    statics.append((paint(liner, "void", M), "void"))

    # black floor at the back of the opening
    statics.append((paint(bx((ow + 0.0004, oh + nh + 0.0004, 0.0001), x, oy + nh / 2, at(dep - 0.0002)), "void", M), "void"))

    # gold contacts: 8 fingers lying on the bottom wall, sloping up towards the back
    for i in range(8):
        cx = x + (i - 3.5) * 0.00102
        f = bx((0.00045, 0.00025, 0.0045), 0, 0, 0)
        f.apply_transform(trimesh.transformations.rotation_matrix(-d * 0.18, [1, 0, 0]))
        f.apply_translation((cx, oy - oh / 2 + 0.0009, at(dep - 0.0035)))
        statics.append((paint(f, "gold", M), "gold"))

    # shield frame, slightly proud
    frame = trimesh.boolean.difference([bx((*S["shield"], 0.0005), x, y, face_z - d * 0.00025),
                                        bx((hw, hh, 0.002), x, y, face_z)], engine="manifold")
    statics.append((paint(frame, "chrome", M), "chrome"))

    # LEDs: flush translucent lens, die inside
    parts = {}
    for name, lx, kind in ((link_name, led_xs[0], "jlink"), (act_name, led_xs[1], "jact")):
        lens = paint(bx((lw, lh, 0.0008), lx, lys, at(0.0004)), f"{kind}_lens", M)
        die = paint(bx((0.0006, 0.0005, 0.00015), lx, lys, at(0.00045)), f"{kind}_die", M)
        parts[name] = [(f"{name}_lens", lens, f"{kind}_lens"), (f"{name}_die", die, f"{kind}_die")]

    plug = [x, oy, face_z - d * 0.001]             # where a cable plug goes (opening center, just outside)
    return statics, cutters, parts, plug


RJ45_LINK_STATES = {"off": {"emissive": [0, 0, 0], "glow": 0},
                    "on": {"emissive": GREEN, "intensity": 1.0, "glow": 1.2}}
RJ45_ACT_STATES = {"off": {"emissive": [0, 0, 0], "glow": 0},
                   "on": {"emissive": AMBER, "intensity": 1.0, "glow": 1.3},
                   "traffic": {"emissive": AMBER, "intensity": 1.0, "glow": 1.3, "blinkHz": 9}}
