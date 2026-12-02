import sys, asyncio
from playwright.async_api import async_playwright
import pathlib
URL = (pathlib.Path(__file__).resolve().parent.parent / 'preview' / 'index.html').as_uri()
async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch()
        pg = await b.new_page(viewport={'width': 1360, 'height': 900}, device_scale_factor=1)
        errs = []
        pg.on('console', lambda m: errs.append(m.text) if m.type == 'error' else None)
        pg.on('pageerror', lambda e: errs.append(str(e)))
        await pg.goto(URL + '#queue'); await pg.wait_for_timeout(1500)
        await pg.screenshot(path=str(pathlib.Path(__file__).resolve().parent.parent / 'shots') + '/1-queue.png', full_page=True)
        await pg.goto(URL + '#signoff'); await pg.reload(); await pg.wait_for_timeout(1200)
        await pg.screenshot(path=str(pathlib.Path(__file__).resolve().parent.parent / 'shots') + '/2-signoff.png', full_page=True)
        await pg.goto(URL + '#rules'); await pg.reload(); await pg.wait_for_timeout(1000)
        await pg.screenshot(path=str(pathlib.Path(__file__).resolve().parent.parent / 'shots') + '/3-rules.png', full_page=True)
        await pg.goto(URL + '#team'); await pg.reload(); await pg.wait_for_timeout(1000)
        await pg.screenshot(path=str(pathlib.Path(__file__).resolve().parent.parent / 'shots') + '/4-team.png', full_page=True)
        await pg.goto(URL + '#queue'); await pg.reload(); await pg.wait_for_timeout(1200)
        await pg.click('tr[data-open] >> nth=0'); await pg.wait_for_timeout(900)
        await pg.screenshot(path=str(pathlib.Path(__file__).resolve().parent.parent / 'shots') + '/5-request.png')
        await pg.keyboard.press('Escape')
        await pg.click('#newBtn'); await pg.wait_for_timeout(300)
        await pg.fill('input[name=company]', 'Atlas Freight Co')
        await pg.fill('input[name=deal_size_usd]', '75000000'); await pg.fill('input[name=risk_rating]', '7')
        await pg.wait_for_timeout(800)
        await pg.screenshot(path=str(pathlib.Path(__file__).resolve().parent.parent / 'shots') + '/6-new.png')
        print('ERRORS:', errs)
        await b.close()
asyncio.run(main())
