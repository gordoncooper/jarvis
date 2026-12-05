"""Atlas as an app would use it: mounted in a div of a host page, driven through the API, destroyed, remounted.

  python3 -m http.server 8766        (in the project folder, after npm run build)
  python3 tools/embed-check.py [--out shots]

Exits 1 when a check fails or the page logs an error.
"""
import asyncio, os, pathlib, sys
from playwright.async_api import async_playwright

args = sys.argv[1:]
base = next((a for a in args if a.startswith('http')), 'http://localhost:8766')
out = pathlib.Path(args[args.index('--out') + 1] if '--out' in args else 'shots'); out.mkdir(exist_ok=True)
GL = ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist']
fails = []


def check(ok, what):
    print(('ok    ' if ok else 'FAIL  ') + what)
    if not ok: fails.append(what)


async def main():
    errs = []
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path=os.environ.get('CHROME', '/usr/bin/google-chrome'), args=GL)
        pg = await b.new_page(viewport={'width': 1440, 'height': 900})
        pg.on('pageerror', lambda e: errs.append('page: ' + str(e)))
        pg.on('console', lambda m: errs.append(m.text) if m.type == 'error' and 'ERR_TUNNEL' not in m.text else None)
        await pg.goto(base + '/tools/fixtures/embed.html')
        await pg.wait_for_function('window.AtlasLib', timeout=30000)
        hostBefore = await pg.evaluate("getComputedStyle(document.getElementById('hostBtn')).cssText || ['color','background-color','border-top-color','padding-left','font-size'].map(k => getComputedStyle(document.getElementById('hostBtn'))[k]).join()")

        # 1. mount with the sample, in a div, keys only while the pointer is over it
        await pg.evaluate('''() => {
          const el = document.getElementById('host'); window.log = [];
          window.A = AtlasLib.mountAtlas(el, { assetsBase: '/dist/lib/drop-ins/', pixelRatio: 1, view: { altitude: 'floor' } });
          for (const ev of ['built', 'select', 'altitude', 'lens', 'data', 'error']) A.on(ev, (d) => log.push([ev, JSON.parse(JSON.stringify(d && d.message ? { message: d.message } : d ?? null))]));
          return A.ready; }''')
        st = await pg.evaluate('A.state')
        check(st['built'] and st['hasLab'] and st['altitude'] == 'floor', f"mounts and builds, starting on the Floor ({st['altitude']})")
        check(await pg.evaluate("document.getElementById('host').classList.contains('atlas') && !!document.querySelector('#host canvas')"), 'draws into the host element')
        hostAfter = await pg.evaluate("getComputedStyle(document.getElementById('hostBtn')).cssText || ['color','background-color','border-top-color','padding-left','font-size'].map(k => getComputedStyle(document.getElementById('hostBtn'))[k]).join()")
        check(hostBefore == hostAfter, "the host's own .row button looks the same (CSS is scoped)")
        await pg.wait_for_timeout(1500)
        await pg.screenshot(path=str(out / 'e1-embedded-floor.png'))

        # 2. driven through the API, heard through events
        await pg.evaluate("A.setAltitude('network')"); await pg.wait_for_timeout(5000)
        await pg.evaluate("A.setPreset('all'); A.select('node:node-3', { fly: true })"); await pg.wait_for_timeout(3000)
        log = await pg.evaluate('log')
        alts = [d['altitude'] for e, d in log if e == 'altitude']
        sel = [d for e, d in log if e == 'select' and d['id'] == 'node:node-3']
        check('network' in alts, f'altitude events ({alts})')
        check(bool(sel) and sel[-1]['info']['kind'] == 'Node', f"select event with info ({sel[-1]['info'] if sel else None})")
        st = await pg.evaluate('A.state')
        check(st['altitude'] == 'network' and st['selection'] == 'node:node-3' and all(st['layers'].values()), 'state reflects altitude, selection and the All preset')
        await pg.screenshot(path=str(out / 'e2-embedded-network.png'))
        # the ids a picked path carries: seg:<key> (a shared stretch), edge:<key>, or phys|<key> (a cable)
        paths = await pg.evaluate('''() => { const L = A.internals.world.arcs.list.slice(0, 40), ids = L.map(a => a.edges.length > 1 ? 'seg:' + a.key : a.edges[0] ? 'edge:' + a.edges[0] : a.key);
          return [ids.length, ids.map(id => A.describe(id)).filter(d => d.kind === 'Path' && d.name && d.name !== d.id).length]; }''')
        check(paths[0] > 0 and paths[0] == paths[1], f'describe() names every path ({paths[1]} of {paths[0]})')

        # 3. keys act only while the pointer is over Atlas (keys: 'focus')
        await pg.mouse.move(100, 400); await pg.keyboard.press('ArrowDown'); await pg.wait_for_timeout(600)
        check((await pg.evaluate('A.state.altitude')) == 'network', 'keys ignored while the pointer is over the host app')
        await pg.mouse.move(900, 500); await pg.keyboard.press('ArrowDown'); await pg.wait_for_timeout(600)
        check((await pg.evaluate('A.state.altitude')) == 'floor', 'keys act while the pointer is over Atlas')

        # 4. destroy leaves nothing behind
        await pg.evaluate('A.destroy()'); await pg.wait_for_timeout(1500)
        gone = await pg.evaluate("({ html: document.getElementById('host').innerHTML, cls: document.getElementById('host').className, canvases: document.querySelectorAll('canvas').length, mark: !!document.getElementById('host').__atlas })")
        check(gone['html'] == '' and gone['cls'] == '' and gone['canvases'] == 0 and not gone['mark'], f'destroy clears the element ({gone})')
        await pg.keyboard.press('ArrowUp'); await pg.wait_for_timeout(300)

        # 5. bare world, data fed by the host: a stock k3s cluster, no lab; a bad layout is refused with reasons
        r = await pg.evaluate('''async () => {
          const items = (await (await fetch('/tools/fixtures/k3s-default.json')).json()).items;
          window.A = AtlasLib.mountAtlas(document.getElementById('host'), { source: null, chrome: 'bare', assetsBase: '/dist/lib/drop-ins/', pixelRatio: 1, storage: false });
          A.loadCluster(items, { name: 'stock k3s' });
          await A.ready;
          let refused = null;
          try { A.setLab({ schema: 'jarvis.lab/1', devices: [{ key: 'n1', model: 'nuc' }], links: [] }); } catch (e) { refused = e.errors; }
          return { st: A.state, refused, panels: [...document.querySelectorAll('#host .panel, #host .top, #host .tl')].filter(e => e.getClientRects().length).length };
        }''')
        check(r['st']['built'] and not r['st']['hasLab'] and r['st']['altitude'] == 'floor' and r['st']['source']['name'] == 'stock k3s', 'bare mount builds from data the host loaded (no lab: starts on the Floor)')
        check(r['panels'] == 0, "chrome 'bare' shows no panels")
        check(bool(r['refused']) and any('model' in e for e in r['refused']), f"setLab refuses a bad layout and says why ({r['refused']})")
        await pg.wait_for_timeout(1500)
        await pg.screenshot(path=str(out / 'e3-bare-own-cluster.png'))

        # 6. remount again: one canvas, no errors
        await pg.evaluate("A.destroy(); window.A = AtlasLib.mountAtlas(document.getElementById('host'), { assetsBase: '/dist/lib/drop-ins/', pixelRatio: 1 }); A.ready")
        check((await pg.evaluate("document.querySelectorAll('canvas.cv').length")) == 1, 'remounting leaves one WebGL canvas')
        await pg.evaluate('A.destroy()')
        await pg.wait_for_timeout(500)
        check(not errs, f'no page errors ({errs[:4]})')
        await b.close()
    print('failures:', len(fails))
    sys.exit(1 if fails else 0)

asyncio.run(main())
