/**
 * Screenshots of the Bot editor's Focus section for a Bot with no Focus saved,
 * in dark, light and zh-CN. Run against a base build it shows the removed
 * "Use this in place of the reply style" switch; against the head, the one
 * "Use a focus" switch and, while the text is empty, the default Focus under it
 * (no Focus saved; switch on with no text; switch on with the Bot's own text).
 *
 * Drives the isolated capture entry (website/capture/bot-focus-switch.html) and
 * prints each switch's label and state before writing its file.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6827 --strictPort   # in another shell
 *   node scripts/capture-bot-focus-switch.mjs http://127.0.0.1:6827 ../temp-screenshots/bot-focus-switch head
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6827'
const OUT = process.argv[3] || '../temp-screenshots/bot-focus-switch'
const TAG = process.argv[4] || 'head'
mkdirSync(OUT, { recursive: true })

const SCENES = [
  ['dark', 'theme=dark'],
  ['light', 'theme=light'],
  ['zh-CN', 'theme=dark&lang=zh-CN'],
  ['on-default-dark', 'state=on-default&theme=dark'],
  ['on-default-light', 'state=on-default&theme=light'],
  ['on-text-dark', 'state=on-text&theme=dark'],
  ['on-text-light', 'state=on-text&theme=light'],
  ['off-text-dark', 'state=off-text&theme=dark'],
]

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 760, height: 900 }, deviceScaleFactor: 2 })
for (const [name, query] of SCENES) {
  await page.goto(`${BASE}/capture/bot-focus-switch.html?${query}`)
  await page.addStyleTag({ content: '*, *::before, *::after { transition-duration: 0s !important; animation-duration: 0s !important; }' })
  await page.waitForSelector('[data-testid="next-soul-text"]:not([disabled])')
  await page.waitForTimeout(400)
  const switches = await page.$$eval('[role="switch"]', els => els.map(e => `${e.getAttribute('aria-label')}=${e.getAttribute('aria-checked')}`))
  console.log(`${TAG}-${name}: ${switches.join(', ')}`)
  await page.locator('[data-capture-root]').screenshot({ path: `${OUT}/${TAG}-${name}.png` })
}
await browser.close()
