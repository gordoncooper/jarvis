"""Quick look: boot, the three altitudes, a selection. python3 tools/smoke.py [URL] [--out shots]"""
import asyncio, sys, pathlib, os
from playwright.async_api import async_playwright
args = sys.argv[1:]
url = next((a for a in args if a.startswith('http')), 'http://localhost:8766/dist/app/index.html')
out = pathlib.Path(args[args.index('--out') + 1] if '--out' in args else 'shots'); out.mkdir(exist_ok=True)
GL = ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist']
async def main():
    errs = []
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path=os.environ.get('CHROME', '/usr/bin/google-chrome'), args=GL)
        pg = await b.new_page(viewport={'width': 1440, 'height': 900})
        pg.on('pageerror', lambda e: errs.append('page: ' + str(e)))
        pg.on('console', lambda m: errs.append(m.type + ': ' + m.text) if m.type in ('error', 'warning') else None)
        t0 = asyncio.get_event_loop().time()
        await pg.goto(url + '?pr=1&debug')
        await pg.wait_for_function('window.__atlas && __atlas.W.built && __atlas.W.hasLab', timeout=90000)
        print('built after %.1fs' % (asyncio.get_event_loop().time() - t0))
        await pg.wait_for_timeout(4000)
        await pg.screenshot(path=str(out / 'a1-floor.png'))
        await pg.keyboard.press('ArrowDown'); await pg.wait_for_timeout(5000)
        await pg.screenshot(path=str(out / 'a0-hardware.png'))
        await pg.keyboard.press('ArrowUp'); await pg.wait_for_timeout(1200)
        await pg.screenshot(path=str(out / 'a01-mid.png'))
        await pg.keyboard.press('ArrowUp'); await pg.wait_for_timeout(6000)
        await pg.screenshot(path=str(out / 'a2-network.png'))
        await pg.keyboard.press('2'); await pg.wait_for_timeout(3000)
        await pg.screenshot(path=str(out / 'a2-exposure.png'))
        info = await pg.evaluate('({arcs: __atlas.W.arcs.list.length, things: __atlas.W.things.items().length, calls: __atlas.stage.renderer.info.render.calls, tris: __atlas.stage.renderer.info.render.triangles, alt: __atlas.W.st.alt, hash: location.hash})')
        print(info)
        print('errors:', len(errs)); [print('  ', e[:300]) for e in errs[:20]]
        await b.close()
asyncio.run(main())
