/**
 * Screenshots of the close row in two all-tabs menus: "Close other tabs" on
 * the session tab strip, and "Close all tabs" in the side panel.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6844 --strictPort   # in another shell
 *   node capture/shoot-session-tabs-close-others.mjs http://127.0.0.1:6844 ../temp-screenshots/session-tabs-close-others
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6844'
const OUT = process.argv[3] || '../temp-screenshots/session-tabs-close-others'
mkdirSync(OUT, { recursive: true })

const browser = await chromium.launch()
let failed = 0
const check = (ok, msg) => { if (!ok) { console.error(msg); failed++ } }

for (const theme of ['dark', 'light']) {
  const ctx = await browser.newContext({ viewport: { width: 800, height: 470 }, deviceScaleFactor: 2, colorScheme: theme })
  const page = await ctx.newPage()
  const errors = []
  page.on('pageerror', e => errors.push(e.message))

  // Session tab strip: seven chats, one pinned, the third active.
  await page.goto(`${BASE}/capture/session-tabs-close-others.html?theme=${theme}`, { waitUntil: 'networkidle' })
  await page.getByTestId('session-tab-strip').waitFor({ timeout: 20000 })
  await page.getByTestId('all-tabs-trigger').click()
  const others = page.getByRole('menuitem', { name: 'Close other tabs' })
  await others.waitFor({ timeout: 5000 })
  await others.hover()
  await page.screenshot({ path: `${OUT}/01-session-menu-${theme}.png` })
  await others.click()
  // The other five tabs leave the strip; wait for that, not for a fixed time.
  await page.locator('[data-testid="session-tab-chat-7"]').waitFor({ state: 'detached', timeout: 5000 })
  const left = await page.locator('[data-testid^="session-tab-chat-"]').count()
  check(left === 2, `session strip: expected 2 tabs left in ${theme}, got ${left}`)
  await page.screenshot({ path: `${OUT}/02-session-after-${theme}.png`, clip: { x: 0, y: 0, width: 800, height: 90 } })

  // Side panel: three views open beside the fixed Changes, Artifacts and Files.
  // The panel keeps room for a chat beside it, so it needs a desktop-wide window.
  await page.setViewportSize({ width: 1360, height: 470 })
  await page.goto(`${BASE}/capture/side-panel-tabs-close-all.html?theme=${theme}`, { waitUntil: 'networkidle' })
  await page.getByRole('tab', { name: /Preview/ }).waitFor({ timeout: 20000 })
  await page.getByTestId('all-tabs-trigger').click()
  const all = page.getByRole('menuitem', { name: 'Close all tabs' })
  await all.waitFor({ timeout: 5000 })
  await all.hover()
  await page.screenshot({ path: `${OUT}/03-side-panel-menu-${theme}.png`, clip: { x: 760, y: 0, width: 600, height: 470 } })
  await all.click()
  await page.getByRole('tab', { name: /Preview/ }).waitFor({ state: 'detached', timeout: 5000 })
  const tabs = await page.getByRole('tab').count()
  check(tabs === 3, `side panel: expected the 3 fixed views left in ${theme}, got ${tabs}`)
  await page.screenshot({ path: `${OUT}/04-side-panel-after-${theme}.png`, clip: { x: 760, y: 0, width: 600, height: 90 } })

  check(errors.length === 0, `${theme} page errors: ${errors.join(' | ')}`)
  await ctx.close()
  // The next theme starts with the session strip again, at its own width.
}
await browser.close()
process.exit(failed ? 1 : 0)
