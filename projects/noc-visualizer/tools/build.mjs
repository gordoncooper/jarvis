// tools/build.mjs: src/ → dist/. Needs esbuild, gltfpack and three@0.160.0 in node_modules (npm ci).
//
//   node tools/build.mjs              dist/lib/  the library an app imports: atlas.js (ESM, three.js bundled
//                                                and tree-shaken, code-split), atlas.css, atlas.d.ts, drop-ins/,
//                                                schema/
//                                     dist/app/  the standalone page (index.html), the same code
//   node tools/build.mjs --artifact   pub/       the standalone page for a claude.ai artifact: no .glb served
//                                                there, so the models ship as base64 JSON only
//
// Models are meshopt-compressed with gltfpack (lossless geometry; node names and materials kept, so the
// manifests still bind).
import { build } from 'esbuild';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const root = path.resolve(path.dirname(new URL(import.meta.url).pathname), '..');
const src = path.join(root, 'src'), mods = path.join(root, 'node_modules');
const artifact = process.argv.includes('--artifact'), jarvisApp = process.argv.includes('--jarvis-app');
const common = { bundle: true, splitting: true, format: 'esm', target: 'es2022', minify: true, legalComments: 'none', metafile: true, nodePaths: [mods], logLevel: 'warning', chunkNames: 'chunks/[name]-[hash]' };
const report = [];

/** The drop-in models: manifest + compressed model (and its base64 copy, for hosts that serve no .glb). */
function models(to, { glb = true, b64 = true, raw = false } = {}) {
  const gltfpack = path.join(mods, '.bin', 'gltfpack');
  const catalog = [];
  for (const id of fs.readdirSync(path.join(src, 'drop-ins')).sort()) {
    const from = path.join(src, 'drop-ins', id);
    if (!fs.statSync(from).isDirectory()) continue;
    const dir = path.join(to, 'drop-ins', id), packed = path.join(dir, 'model.glb');
    fs.mkdirSync(dir, { recursive: true });
    const manifest = JSON.parse(fs.readFileSync(path.join(from, 'manifest.json'), 'utf8'));
    fs.copyFileSync(path.join(from, 'manifest.json'), path.join(dir, 'manifest.json'));
    const ports = manifest.atlas?.ports || Object.keys(manifest.anchors || {}).filter((k) => /^(eth\d+|sfp\d+|port_\d+)$/.test(k));
    catalog.push({
      id: manifest.id || id,
      name: manifest.name || id,
      kind: manifest.atlas?.kind || (/^switch/.test(id) ? 'switch' : 'node'),
      ports,
      ...(manifest.atlas?.maxPortSpeed ? { maxPortSpeed: manifest.atlas.maxPortSpeed } : {}),
    });
    execFileSync(gltfpack, ['-i', path.join(from, 'model.glb'), '-o', packed, '-cc', '-kn', '-km', '-ke', '-noq'], { stdio: 'pipe' });
    if (b64) {
      const toB64 = (b) => JSON.stringify({ format: 'glb', encoding: 'base64', bytes: b.length, data: b.toString('base64') });
      fs.writeFileSync(path.join(dir, 'model.glb.b64.json'), toB64(fs.readFileSync(packed)));
      // where the WebAssembly decoder is blocked, assets.js falls back to the uncompressed model
      if (raw) fs.writeFileSync(path.join(dir, 'model.raw.glb.b64.json'), toB64(fs.readFileSync(path.join(from, 'model.glb'))));
    }
    if (!glb) fs.rmSync(packed);
  }
  fs.writeFileSync(path.join(to, 'drop-ins', 'catalog.json'), JSON.stringify({ schema: 'dropin-catalog/1', models: catalog }, null, 2) + '\n');
}

/** The standalone page: index.html with the import map swapped for module preloads. */
async function app(out) {
  const r = await build({ ...common, entryPoints: [path.join(src, 'standalone.js')], outdir: out });
  await build({ entryPoints: [path.join(src, 'shell', 'atlas.css')], outfile: path.join(out, 'atlas.css'), bundle: true, loader: { '.woff2': 'file' }, assetNames: 'fonts/[name]', minify: true, logLevel: 'warning' });
  const boot = Object.entries(r.metafile.outputs).find(([f]) => f.endsWith('/standalone.js'))[1];
  const pre = boot.imports.filter((i) => i.kind === 'import-statement').map((i) => `<link rel="modulepreload" href="${path.relative(out, path.join(root, i.path))}">`).join('\n');
  const html = fs.readFileSync(path.join(src, 'index.html'), 'utf8')
    .replace(/<!--importmap-->[\s\S]*?<!--\/importmap-->\n?/, pre + '\n')
    .replace('href="shell/atlas.css"', 'href="atlas.css"');
  fs.writeFileSync(path.join(out, 'index.html'), html);
  return r;
}

if (jarvisApp) {
  const out = path.join(root, 'dist', 'jarvis-app'), web = path.join(out, 'web'), mod = path.join(out, 'mod');
  fs.rmSync(out, { recursive: true, force: true });
  report.push(await app(web));
  // Hosted jarvis-apps/atlas defaults to live /api (while ?source=sample remains available)
  const idx = path.join(web, 'index.html');
  fs.writeFileSync(idx, fs.readFileSync(idx, 'utf8').replace('<div id="atlas"></div>', '<div id="atlas" data-default-source="/api"></div>'));
  models(mod, { glb: true, b64: false, raw: false });
  execFileSync('tar', ['-czf', path.join(out, 'app.tar.gz'), '-C', web, '.']);
  execFileSync('tar', ['-czf', path.join(out, 'models.tar.gz'), '-C', path.join(mod, 'drop-ins'), '.']);
  for (const name of ['app.tar.gz', 'models.tar.gz']) {
    const b = fs.statSync(path.join(out, name)).size;
    console.log(`dist/jarvis-app/${name}`.padEnd(48), (b / 1024).toFixed(1) + ' KB');
  }
} else if (artifact) {
  const out = path.join(root, 'pub');
  fs.rmSync(out, { recursive: true, force: true });
  report.push(await app(out));
  models(out, { glb: false, raw: true });
} else {
  const dist = path.join(root, 'dist'), lib = path.join(dist, 'lib');
  fs.rmSync(dist, { recursive: true, force: true });
  // the library
  report.push(await build({ ...common, entryPoints: { atlas: path.join(src, 'index.js') }, outdir: lib, sourcemap: true }));
  await build({ entryPoints: [path.join(src, 'shell', 'atlas.css')], outfile: path.join(lib, 'atlas.css'), bundle: true, loader: { '.woff2': 'file' }, assetNames: 'fonts/[name]', minify: true, logLevel: 'warning' });
  fs.copyFileSync(path.join(src, 'atlas.d.ts'), path.join(lib, 'atlas.d.ts'));
  fs.cpSync(path.join(root, 'schema'), path.join(lib, 'schema'), { recursive: true });
  models(lib, { raw: true });
  // the standalone page, sharing the models
  const appDir = path.join(dist, 'app');
  report.push(await app(appDir));
  fs.cpSync(path.join(lib, 'drop-ins'), path.join(appDir, 'drop-ins'), { recursive: true });
}

for (const r of report) for (const [f, o] of Object.entries(r.metafile.outputs)) if (!f.endsWith('.map')) console.log(path.relative(root, f).padEnd(48), (o.bytes / 1024).toFixed(1) + ' KB');
