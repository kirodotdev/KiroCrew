/** Real-browser evidence for the conductor mode Milestones sort menu and search.
 *
 * Drives website/capture/conductor-mode-board-long.html (the REAL panel over
 * fixture reads) at 560 px: the heading with its sort control, the open menu,
 * and a search that narrows the list and opens the done fold.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6871 --strictPort    # in another shell (website/)
 *   node scripts/capture-conductor-milestones-sort.mjs http://127.0.0.1:6871 ../temp-screenshots/milestones-sort
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6871'
const OUT = process.argv[3] || '../temp-screenshots/milestones-sort'
mkdirSync(OUT, { recursive: true })

const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv })
const page = await browser.newPage({ viewport: { width: 600, height: 1100 }, deviceScaleFactor: 1 })
page.on('pageerror', e => { console.error('pageerror:', e.message); process.exitCode = 1 })
await page.goto(`${BASE}/capture/conductor-mode-board-long.html?w=560`, { waitUntil: 'networkidle' })
await page.locator('[data-testid="conductor-mode-milestone"][data-state="running"]').first().waitFor({ state: 'visible', timeout: 20000 })
const section = page.getByTestId('conductor-mode-milestones')
const shot = async (name, clipHeight = 520) => {
  const box = await section.boundingBox()
  await page.screenshot({ path: `${OUT}/${name}.png`, clip: { x: box.x - 8, y: box.y - 8, width: box.width + 16, height: Math.min(clipHeight, box.height + 16) } })
  console.log(`${OUT}/${name}.png`)
}
await shot('1-default')
await page.getByTestId('conductor-mode-milestones-sort').click()
await page.getByRole('menuitemradio').first().waitFor()
const menu = page.getByRole('menu')
const mbox = await menu.boundingBox()
const sbox = await section.boundingBox()
await page.screenshot({ path: `${OUT}/2-menu.png`, clip: { x: sbox.x - 8, y: sbox.y - 8, width: sbox.width + 16, height: Math.max(mbox.y + mbox.height - sbox.y + 24, 200) } })
console.log(`${OUT}/2-menu.png`)
await page.getByRole('menuitemradio', { name: 'Updated (Newest)' }).click()
await page.getByTestId('conductor-mode-milestones-search').fill('remote box')
await page.waitForTimeout(300)
await shot('3-search')
console.log('sort now:', await page.getByTestId('conductor-mode-milestones-sort').getAttribute('data-sort'))
console.log('rows shown:', await page.getByTestId('conductor-mode-milestone').count())
await browser.close()
