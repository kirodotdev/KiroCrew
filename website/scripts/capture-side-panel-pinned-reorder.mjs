/**
 * Drags the side panel's pinned Artifacts tab ahead of Changes on the REAL
 * ChatPage (capture/pinned-memory-panel.html, its fixture chat), then checks
 * that the new order outlives a reload. Desktop width, both themes.
 *
 *   01-before    the panel open, pinned tabs in their first order
 *   02-dragging  Artifacts held over Changes
 *   03-after     Artifacts first, Changes and Files after it
 *   04-reset-menu   after a reload, the pinned tab's menu with Reset tab order
 *   05-after-reset  the default order back
 *
 * Chips are found by role and label, never by a test id this change adds, so
 * the same command shows a base build (the drag does nothing) and a head build.
 * Exit 1 when the drag does not land or does not persist.
 *
 * Usage (from website/): node scripts/capture-side-panel-pinned-reorder.mjs <outDir>
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { chromiumExecutable } from './lib/chromium-executable.mjs'
import { pinnedMemoryCaptureMessages, pinnedMemoryCapturePins } from '../capture/pinned-memory-panel.fixture.mjs'

const out = process.argv[2]
if (!out) throw new Error('Pass the screenshot output directory')
mkdirSync(out, { recursive: true })

const PINNED = ['Changes', 'Artifacts', 'Files']
const ORDER_KEY = 'mc-side-panel-pinned-order'

const server = await createServer({ configFile: './vite.config.ts', server: { host: '127.0.0.1', port: 0 }, logLevel: 'warn' })
let browser
let failed = 0
try {
  await server.listen()
  const origin = new URL(server.resolvedUrls.local[0]).origin
  browser = await chromium.launch({ executablePath: chromiumExecutable(), env: { ...process.env, LD_LIBRARY_PATH: '' } })

  for (const theme of ['dark', 'light']) {
    const context = await browser.newContext({ viewport: { width: 1280, height: 820 } })
    const page = await context.newPage()
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    // Loopback only: anything off this server is refused, and the API answers
    // from the fixture chat.
    await page.route('**/*', route => {
      const url = new URL(route.request().url())
      if (url.origin !== origin) return route.abort()
      if (!url.pathname.startsWith('/api/')) return route.continue()
      if (url.pathname.endsWith('/slot-a/pinned-memory')) return route.fulfill({ json: { enabled: true, pins: pinnedMemoryCapturePins('one') } })
      if (url.pathname.endsWith('/slots/slot-a')) {
        const messages = pinnedMemoryCaptureMessages('one')
        return route.fulfill({ json: { key: 'slot-a', title: 'Release checklist', running: false, has_more: false, total: messages.length, messages } })
      }
      return route.fulfill({ json: /s$/.test(url.pathname) ? [] : {} })
    })
    const strip = page.getByTestId('side-panel-strip')
    const chip = label => strip.locator(`[role="tab"][aria-label="${label}"]`)
    const order = () => strip.locator('[role="tab"][aria-label]').evaluateAll(
      (els, pinned) => els.map(el => el.getAttribute('aria-label')).filter(l => pinned.includes(l)), PINNED)
    const openPanel = async () => {
      await page.goto(`${origin}/capture/pinned-memory-panel.html?theme=${theme}&scene=one`)
      await page.waitForSelector('[data-capture-root]')
      await page.evaluate(() => window.__openPinnedMemory())
      await chip('Changes').waitFor()
      await page.evaluate(() => document.fonts.ready)
      // The dock grows to its width over a few frames.
      await page.waitForTimeout(700)
    }
    const shot = name => page.screenshot({ path: `${out}/${name}-${theme}.png` })

    await openPanel()
    const before = await order()
    await shot('01-before')
    const from = await chip('Artifacts').boundingBox()
    const to = await chip('Changes').boundingBox()
    const y = from.y + from.height / 2
    await page.mouse.move(from.x + from.width / 2, y)
    await page.mouse.down()
    // Small steps to the centre of Changes, so framer sees the pointer cross its midpoint.
    for (let i = 1; i <= 20; i++) {
      await page.mouse.move(from.x + from.width / 2 + (to.x + to.width / 2 - from.x - from.width / 2) * (i / 20), y)
      await page.waitForTimeout(16)
    }
    await shot('02-dragging')
    await page.mouse.up()
    await page.mouse.move(1, 1)
    await page.waitForTimeout(500)
    const after = await order()
    await shot('03-after')

    await openPanel()
    const reloaded = await order()
    const stored = await page.evaluate(key => localStorage.getItem(key), ORDER_KEY)

    // The way back: right-click a pinned tab, then Reset tab order.
    await chip('Files').click({ button: 'right' })
    const resetItem = page.getByRole('menuitem', { name: 'Reset tab order' })
    await resetItem.waitFor()
    await page.waitForTimeout(200)
    await shot('04-reset-menu')
    await resetItem.click()
    await page.waitForTimeout(500)
    const reset = await order()
    const storedAfterReset = await page.evaluate(key => localStorage.getItem(key), ORDER_KEY)
    await shot('05-after-reset')

    console.log(theme, JSON.stringify({ before, after, reloaded, reset, stored, storedAfterReset }))
    if (after[0] !== 'Artifacts' || JSON.stringify(after) !== JSON.stringify(reloaded)) { console.error(`${theme}: the drag did not land or did not persist`); failed++ }
    if (JSON.stringify(reset) !== JSON.stringify(PINNED) || storedAfterReset !== null) { console.error(`${theme}: Reset tab order did not bring back the default order`); failed++ }
    if (errors.length) { console.error(theme, errors); failed++ }
    await context.close()
  }
} finally {
  await browser?.close()
  await server.close()
}
process.exit(failed ? 1 : 0)
