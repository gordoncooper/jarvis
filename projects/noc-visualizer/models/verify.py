"""Compare freshly built models with the ones Atlas ships (src/drop-ins), and optionally install them.

    python verify.py              compare: exits 1 when a model or manifest really differs
    python verify.py --install    copy the built model.glb and manifest.json into src/drop-ins

A rebuild is not byte-identical everywhere: PNG textures compress differently with different zlib builds
(Pillow wheels use zlib-ng), so this compares what matters. Every geometry, material and node buffer must
match byte for byte, textures must match pixel for pixel, and manifests must match except "bytes" (the
file size, which follows the PNG encoding).
"""
import io
import json
import shutil
import struct
import sys
from pathlib import Path

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
SHIPPED = HERE.parent / 'src' / 'drop-ins'
BUILT = {'minipc-1l': HERE / 'minipc', 'switch-8p': HERE / 'switch', 'switch-8x2g5': HERE / 'switch25'}


def glb(path):
    b = path.read_bytes()
    n = struct.unpack_from('<I', b, 12)[0]
    doc = json.loads(b[20:20 + n])
    rest = b[20 + n:]
    blob = rest[8:8 + struct.unpack_from('<I', rest, 0)[0]]
    views = [blob[v.get('byteOffset', 0):v.get('byteOffset', 0) + v['byteLength']] for v in doc.get('bufferViews', [])]
    return doc, views


def without_layout(doc):
    """The glTF document without byte offsets and lengths, which shift when a texture's size changes."""
    d = json.loads(json.dumps(doc))
    for v in d.get('bufferViews', []):
        v.pop('byteOffset', None)
        v.pop('byteLength', None)
    for b in d.get('buffers', []):
        b.pop('byteLength', None)
    return d


def compare(name):
    problems = []
    a_doc, a_views = glb(BUILT[name] / 'model.glb')
    b_doc, b_views = glb(SHIPPED / name / 'model.glb')
    if without_layout(a_doc) != without_layout(b_doc):
        problems.append('glTF document (nodes, meshes, materials, accessors) differs')
    images = {im['bufferView'] for im in a_doc.get('images', [])}
    for i, (x, y) in enumerate(zip(a_views, b_views)):
        if i in images:
            px, py = (np.asarray(Image.open(io.BytesIO(v))) for v in (x, y))
            if px.shape != py.shape or not np.array_equal(px, py):
                problems.append(f'texture in buffer view {i} differs in its pixels')
        elif x != y:
            problems.append(f'buffer view {i} differs')
    if len(a_views) != len(b_views):
        problems.append('number of buffer views differs')
    ma = json.loads((BUILT[name] / 'manifest.json').read_text())
    mb = json.loads((SHIPPED / name / 'manifest.json').read_text())
    for m in (ma, mb):
        m.get('stats', {}).pop('bytes', None)
    if ma != mb:
        problems.append('manifest differs (beyond "bytes")')
    return problems


def main():
    missing = [n for n, d in BUILT.items() if not (d / 'model.glb').exists()]
    if missing:
        sys.exit(f'not built yet: {", ".join(missing)} (see README.md)')
    if '--install' in sys.argv:
        for name, d in BUILT.items():
            for f in ('model.glb', 'manifest.json'):
                shutil.copyfile(d / f, SHIPPED / name / f)
            print(f'installed {name}')
        return
    bad = 0
    for name in BUILT:
        problems = compare(name)
        print(f'{name:14s} ' + ('same as shipped' if not problems else 'DIFFERS: ' + '; '.join(problems)))
        bad += bool(problems)
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
