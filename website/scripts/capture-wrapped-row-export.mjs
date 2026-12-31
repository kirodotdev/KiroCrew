/**
 * The Wrapped share sheet on "All 5 cards", and the files its two save
 * buttons make.
 *
 * Drives website/capture/wrapped-row-export.html, which mounts the REAL
 * WrappedHost on one usage fixture. Every frame asserts what it documents
 * before it is written, in dark and light, at desktop and phone width:
 *   sheet-<theme>-<width>  the row reads "Save all 5" (primary), "Share"; "Save as a row" is on its own line below
 *   menu-<theme>-<width>   the Share menu holds only the sites
 *   zip-<theme>-<width>    "Save all 5" saves one zip and says so
 *   row.png                the export of the offscreen row: 5 cards wide, 1 high
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6841 --strictPort   # in another shell
 *   node scripts/capture-wrapped-row-export.mjs http://127.0.0.1:6841 ../temp-screenshots/wrapped-row-export
 */
import { chromium } from 'playwright'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

const BASE = process.argv[2] || 'http://127.0.0.1:6841'
const OUT = process.argv[3] || '../temp-screenshots/wrapped-row-export'
mkdirSync(OUT, { recursive: true })
// The gateway serves the product logo at /logo.png; the cards draw it.
const LOGO = readFileSync(fileURLToPath(new URL('../../src/kiro_crew/static/kirocrew-logo.png', import.meta.url)))
const WIDTHS = { desktop: { width: 1100, height: 720 }, phone: { width: 390, height: 844 } }

const browser = await chromium.launch()
let failed = false
const check = (ok, what) => { console.log(`${ok ? 'OK' : 'MISMATCH'} ${what}`); if (!ok) failed = true }

for (const theme of ['dark', 'light']) {
  for (const [size, viewport] of Object.entries(WIDTHS)) {
    const tag = `${theme}-${size}`
    const page = await browser.newPage({ viewport, deviceScaleFactor: 2, acceptDownloads: true })
    // The export asks for the logo with a cache-busting query.
    await page.route(url => url.pathname === '/logo.png', route => route.fulfill({ status: 200, contentType: 'image/png', body: LOGO }))
    await page.goto(`${BASE}/capture/wrapped-row-export.html?theme=${theme}`)
    const all = page.getByTestId('wrapped-save-all')
    await all.waitFor()
    await page.waitForFunction(() => !document.querySelector('[data-testid="wrapped-save-all"]')?.hasAttribute('disabled'))
    const row = await page.locator('.kw-acts').last().locator('button').allInnerTexts()
    check(JSON.stringify(row.map(s => s.trim())) === JSON.stringify(['Save all 5', 'Share']), `${tag} button row ${JSON.stringify(row)}`)
    // "Save as a row" sits on its own line, below the button row.
    const more = page.getByTestId('wrapped-save-row')
    const [rowBox, moreBox] = [await page.locator('.kw-acts').last().boundingBox(), await more.boundingBox()]
    check((await more.innerText()).trim() === 'Save as a row' && moreBox.y >= rowBox.y + rowBox.height, `${tag} Save as a row below the row`)
    check(await all.evaluate(b => b.classList.contains('kw-primary')), `${tag} Save all 5 is primary`)
    await page.screenshot({ path: `${OUT}/sheet-${tag}.png` })

    await page.getByTestId('wrapped-share').click()
    const menu = page.getByTestId('wrapped-share-menu')
    await menu.waitFor()
    const items = (await menu.getByRole('menuitem').allInnerTexts()).map(s => s.trim())
    check(JSON.stringify(items) === JSON.stringify(['X', 'LinkedIn', 'Instagram']), `${tag} menu ${JSON.stringify(items)}`)
    await page.screenshot({ path: `${OUT}/menu-${tag}.png` })
    await page.keyboard.press('Escape')
    await menu.waitFor({ state: 'detached' })

    // Five full-size cards are drawn before the zip is built.
    const download = page.waitForEvent('download', { timeout: 120_000 })
    await all.click()
    const zip = await download
    check(zip.suggestedFilename() === 'kiro-crew-wrapped-2026.zip', `${tag} download ${zip.suggestedFilename()}`)
    const toast = page.getByRole('status')
    await toast.waitFor()
    const said = (await toast.innerText()).trim()
    check(said === 'Saved 5 cards (kiro-crew-wrapped-2026.zip)', `${tag} toast "${said}"`)
    await page.screenshot({ path: `${OUT}/zip-${tag}.png` })

    if (tag === 'dark-desktop') {
      const url = await page.evaluate(() => window.rowPng())
      const png = Buffer.from(url.split(',')[1], 'base64')
      const w = png.readUInt32BE(16)
      const h = png.readUInt32BE(20)
      // 5 cards of 360 x 640, 4 gaps of 24, 32 of padding on each side; at 2x.
      check(w === 2 * (5 * 360 + 4 * 24 + 64) && h === 2 * (640 + 64), `row.png ${w}x${h}`)
      writeFileSync(`${OUT}/row.png`, png)
    }
    await page.close()
  }
}

await browser.close()
process.exit(failed ? 1 : 0)
