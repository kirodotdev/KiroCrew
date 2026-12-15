/**
 * The Wrapped share sheet on "All 5 cards", and the PNG its "Save as one
 * image" button makes.
 *
 * Drives website/capture/wrapped-row-export.html, which mounts the REAL
 * WrappedHost on one usage fixture. Every frame asserts what it documents
 * before it is written:
 *   sheet-<theme>  the primary button reads "Save as one image"
 *   menu-<theme>   the Share menu holds "Save all 5"
 *   row.png        the export of the offscreen row: 5 cards wide, 1 high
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

const browser = await chromium.launch()
let failed = false
const check = (ok, what) => { console.log(`${ok ? 'OK' : 'MISMATCH'} ${what}`); if (!ok) failed = true }

for (const theme of ['dark', 'light']) {
  const page = await browser.newPage({ viewport: { width: 1100, height: 720 }, deviceScaleFactor: 2 })
  await page.route('**/logo.png', route => route.fulfill({ status: 200, contentType: 'image/png', body: LOGO }))
  await page.goto(`${BASE}/capture/wrapped-row-export.html?theme=${theme}`)
  const save = page.getByTestId('wrapped-save-row')
  await save.waitFor()
  await page.waitForFunction(() => !document.querySelector('[data-testid="wrapped-save-row"]')?.hasAttribute('disabled'))
  check((await save.innerText()).trim() === 'Save as one image', `${theme} primary button`)
  await page.screenshot({ path: `${OUT}/sheet-${theme}.png` })

  await page.getByTestId('wrapped-share').click()
  const item = page.getByTestId('wrapped-save-all')
  await item.waitFor()
  check((await item.innerText()).trim() === 'Save all 5', `${theme} menu item`)
  await page.screenshot({ path: `${OUT}/menu-${theme}.png` })

  if (theme === 'dark') {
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

await browser.close()
process.exit(failed ? 1 : 0)
