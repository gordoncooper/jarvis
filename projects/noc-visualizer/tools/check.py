"""Headless check of the built app: the three altitudes, transitions, selection across them, lenses,
replay, search, isolate, another cluster, a phone.

  python3 tools/check.py [URL] [--out shots]
URL defaults to http://localhost:8766/dist/app/index.html (serve the project folder first:  python3 -m http.server 8766).
Renders with SwiftShader, so it shows how things look, not how fast they run. Exits 1 on any page error.
"""
import asyncio, sys, pathlib, os, json
from playwright.async_api import async_playwright

args = sys.argv[1:]
url = next((a for a in args if a.startswith('http')), 'http://localhost:8766/dist/app/index.html')
out = pathlib.Path(args[args.index('--out') + 1] if '--out' in args else 'shots'); out.mkdir(exist_ok=True)
GL = ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist']
SEP = '&' if '?' in url else '?'


async def main():
    errs = []
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path=os.environ.get('CHROME', '/usr/bin/google-chrome'), args=GL)
        pg = await b.new_page(viewport={'width': 1440, 'height': 900})
        pg.on('pageerror', lambda e: errs.append('page: ' + str(e) + ' @ ' + (getattr(e, 'stack', '') or '')[:600]))
        pg.on('console', lambda m: errs.append(m.type + ': ' + m.text) if m.type == 'error' and 'Failed to load resource' not in m.text else None)
        shot = lambda n: pg.screenshot(path=str(out / n))
        wait = pg.wait_for_timeout
        t0 = asyncio.get_event_loop().time()
        await pg.goto(url + SEP + 'pr=1&debug')
        await pg.wait_for_function('window.__atlas && __atlas.W.built && __atlas.W.hasLab', timeout=90000)
        print('built after %.1fs' % (asyncio.get_event_loop().time() - t0))
        await wait(3000); await shot('01-floor.png')
        print('kpis:', (await pg.inner_text('#kpis')).replace('\n', ' '))
        # a node from the list: inspector opens, the picture pans to make room
        await pg.click('#leftBody .dev[data-go="node:node-2"]'); await wait(2500)
        print('selected:', (await pg.inner_text('#rightBody .ih')).replace('\n', ' '))
        await shot('02-floor-node.png')
        # down to the shelf: the same node stays selected, its status frame only
        await pg.keyboard.press('ArrowDown'); await wait(4500); await shot('03-hardware-node.png')
        print('hash:', await pg.evaluate('location.hash'), '| sel:', await pg.evaluate('__atlas.store.sel'))
        await pg.keyboard.press('2'); await wait(1500); await shot('04-hardware-temp.png')
        await pg.keyboard.press('Escape'); await pg.keyboard.press('1')
        # up two altitudes in one go
        await pg.keyboard.press('ArrowUp'); await wait(400); await pg.keyboard.press('ArrowUp'); await wait(700); await shot('05-rising.png')
        await wait(5000); await shot('06-network.png')
        print('lenses:', ' | '.join((await pg.inner_text('#leftBody .lenses')).split('\n')))
        for k in '2345678':
            await pg.keyboard.press(k); await wait(900)
        await pg.keyboard.press('2'); await wait(3000); await shot('07-exposure.png')
        print('arcs in exposure:', await pg.evaluate('__atlas.W.arcs.list.length'), '| through the switches:', await pg.evaluate('__atlas.W.arcs.list.filter(a => a.k === "in" && a.ids[0] === "lab:router").length'))
        # search a pod, isolate it, then down to its node on the Floor
        await pg.keyboard.press('/'); await pg.keyboard.type('ollama-0'); await wait(300)
        print('search:', ' | '.join((await pg.inner_text('#palList')).split('\n')[:4]))
        await pg.keyboard.press('Enter'); await wait(2500)
        await pg.keyboard.press('x'); await wait(1200); await shot('08-pod-isolated.png')
        print('pod card:', (await pg.inner_text('#rightBody .ih')).replace('\n', ' '), '| actions:', (await pg.inner_text('#rightBody .acts')).replace('\n', ' · '))
        await pg.click('#rightBody [data-act=alt1]'); await wait(4000); await shot('09-pod-on-floor.png')
        print('alt after "down to its node":', await pg.evaluate('__atlas.W.st.alt'))
        await pg.keyboard.press('x'); await pg.keyboard.press('Escape'); await wait(500)
        # replay: drag on the timeline, the world shows that moment
        box = await pg.locator('#tl .cvw').bounding_box()
        await pg.mouse.move(box['x'] + box['width'] * 0.3, box['y'] + box['height'] / 2); await pg.mouse.down()
        await pg.mouse.move(box['x'] + box['width'] * 0.45, box['y'] + box['height'] / 2, steps=5); await pg.mouse.up(); await wait(1500)
        print('replay:', await pg.inner_text('#live'), '| playT:', await pg.evaluate('__atlas.store.playT'), '| t:', await pg.evaluate('__atlas.store.metrics.t'))
        await shot('10-replay.png')
        await pg.keyboard.press('End'); await wait(500)
        print('after End:', await pg.inner_text('#live'))
        # findings, combined layers and colors
        await pg.keyboard.press('ArrowUp'); await wait(3500); await pg.keyboard.press('1'); await wait(800)
        for sel in ['[data-preset="all"]', '[data-color="policy"]']:
            await pg.click('#leftBody ' + sel); await wait(1200)
        await pg.click('#fndPill'); await wait(1500); await shot('11-everything-policy.png')
        await pg.click('#leftBody [data-preset="risk"]'); await pg.click('#leftBody [data-color="kind"]'); await wait(500)
        # click a cable in the scene
        cab = await pg.evaluate('''() => { const W = __atlas.W, c = __atlas.stage.camera, r = __atlas.stage.canvas.getBoundingClientRect();
          for (const a of W.arcs.list) { const p = W.arcs.point(a, 0.5).project(c); const x = (p.x + 1) / 2 * r.width, y = (1 - p.y) / 2 * r.height; if (x > 420 && x < 1000 && y > 120 && y < 760) return [x, y, a.key]; } return null; }''')
        if cab:
            await pg.mouse.click(cab[0], cab[1]); await wait(1500)
            print('clicked cable:', cab[2], '→', (await pg.inner_text('#rightBody .card-k')).replace('\n', ' '))
            await shot('12-cable.png')
        # zoom with the wheel
        await pg.mouse.move(700, 450)
        for _ in range(3):
            await pg.mouse.wheel(0, -240); await wait(60)
        await wait(1200); await shot('13-zoom.png')
        await pg.keyboard.press('?'); await wait(600); await shot('13b-help.png'); await pg.keyboard.press('Escape')
        await pg.keyboard.press('/'); await wait(400); await shot('13c-palette.png'); await pg.keyboard.press('Escape')
        # another cluster: no lab layout, so no Hardware; generic machines on the Floor
        dump = (pathlib.Path(__file__).parent / 'fixtures' / 'k3s-default.json').read_text()
        await pg.click('#srcBtn'); await pg.fill('#paste', dump); await pg.click('#loadBtn')
        await pg.wait_for_function('__atlas.W.built && !__atlas.W.hasLab', timeout=60000); await wait(3000)
        print('loaded:', await pg.inner_text('#loadMsg'), '| hardware disabled:', await pg.evaluate('document.querySelector("#alti [data-alt=\\"0\\"]").disabled'), '| alt:', await pg.evaluate('__atlas.W.st.alt'))
        await shot('14-own-cluster.png')
        await pg.keyboard.press('ArrowDown'); await wait(3000); await shot('15-own-floor.png')
        await pg.click('#srcBtn'); await pg.click('#backBtn'); await pg.wait_for_function('__atlas.W.built && __atlas.W.hasLab', timeout=60000); await wait(500); await pg.keyboard.press('Escape')
        await pg.keyboard.press('ArrowDown'); await wait(4500)
        print('back on sample:', await pg.evaluate('location.hash'))
        await shot('16-back-hardware.png')
        perf = await pg.evaluate('({calls: __atlas.stage.renderer.info.render.calls, tris: __atlas.stage.renderer.info.render.triangles, geos: __atlas.stage.renderer.info.memory.geometries, tex: __atlas.stage.renderer.info.memory.textures})')
        print('renderer:', perf)
        await pg.close()
        # a phone
        ph = await b.new_page(viewport={'width': 390, 'height': 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
        ph.on('pageerror', lambda e: errs.append('phone: ' + str(e)))
        await ph.goto(url + SEP + 'pr=1&debug#network-combined')
        await ph.wait_for_function('window.__atlas && __atlas.W.built && __atlas.W.hasLab', timeout=90000); await ph.wait_for_timeout(5000)
        await ph.screenshot(path=str(out / '17-phone.png'))
        await b.close()
    print('errors:', len(errs))
    for e in errs[:20]: print('  ', e[:400])
    sys.exit(1 if errs else 0)

asyncio.run(main())
