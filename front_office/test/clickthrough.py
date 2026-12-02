import asyncio
from playwright.async_api import async_playwright
import pathlib
URL = (pathlib.Path(__file__).resolve().parent.parent / 'preview' / 'index.html').as_uri()
async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch()
        pg = await b.new_page(viewport={'width': 1360, 'height': 900})
        errs = []
        pg.on('pageerror', lambda e: errs.append(str(e)))
        pg.on('console', lambda m: errs.append(m.text) if m.type == 'error' and 'ERR_TUNNEL' not in m.text else None)
        await pg.goto(URL + '#signoff'); await pg.wait_for_timeout(1200)
        # 1. confirm Meridian as proposed
        await pg.click('[data-gate="VR-2026-0005"] [data-act="approve"]'); await pg.wait_for_timeout(800)
        print('toast1:', await pg.locator('.toast').last.inner_text())
        # 2. Bluepeak: override with the new rating 7 + reason
        await pg.click('[data-gate="VR-2026-0006"] [data-toggle]')
        await pg.fill('#ov-VR-2026-0006 [data-f="risk_rating"]', '7')
        await pg.click('#ov-VR-2026-0006 [data-act="override"]'); await pg.wait_for_timeout(400)
        print('toast2 (no reason):', await pg.locator('.toast').last.inner_text())
        await pg.fill('#ov-VR-2026-0006 [data-f="reason"]', 'Requester confirmed rating moved to 7')
        await pg.click('#ov-VR-2026-0006 [data-act="override"]'); await pg.wait_for_timeout(800)
        print('toast3:', await pg.locator('.toast').last.inner_text())
        # 2b. Northgate came from the mailbox without deal data: enter it, approve with no reason
        await pg.fill('#ov-VR-2026-0008 [data-f="deal_size_usd"]', '60000000')
        await pg.fill('#ov-VR-2026-0008 [data-f="risk_rating"]', '5')
        await pg.click('#ov-VR-2026-0008 [data-act="override"]'); await pg.wait_for_timeout(800)
        print('toast2b:', await pg.locator('.toast').last.inner_text())
        await pg.screenshot(path=str(pathlib.Path(__file__).resolve().parent.parent / 'shots') + '/7-signoff-empty.png')
        # 3. Tidewater: requester replied -> back to sign-off
        await pg.goto(URL + '#queue'); await pg.wait_for_timeout(300)
        await pg.click('tr[data-open="VR-2026-0004"]'); await pg.wait_for_timeout(500)
        await pg.click('#sheet [data-act="reply"]'); await pg.fill('#rForm textarea', 'Exposure is actually $14M, rating 5.')
        await pg.click('#rForm button[type=submit]'); await pg.wait_for_timeout(800)
        await pg.goto(URL + '#signoff'); await pg.wait_for_timeout(500)
        await pg.screenshot(path=str(pathlib.Path(__file__).resolve().parent.parent / 'shots') + '/8-reply.png', full_page=True)
        # 4. view as Drew (reviewer): sign-off is read-only
        await pg.select_option('#viewAs', 'drew@example.com'); await pg.wait_for_timeout(900)
        print('reviewer sees approve buttons:', await pg.locator('[data-act="approve"]').count())
        await pg.goto(URL + '#queue'); await pg.wait_for_timeout(500)
        await pg.click('tr[data-open="VR-2026-0009"]'); await pg.wait_for_timeout(600)
        await pg.click('#sheet [data-act="deliver"]'); await pg.wait_for_timeout(800)
        print('toast4:', await pg.locator('.toast').last.inner_text())
        await pg.screenshot(path=str(pathlib.Path(__file__).resolve().parent.parent / 'shots') + '/9-reviewer.png')
        print('ERRORS:', errs)
        await b.close()
asyncio.run(main())
