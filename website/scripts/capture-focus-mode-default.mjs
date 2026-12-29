/**
 * Screenshots of Settings -> General -> Controls with the Start in Focus Mode
 * switch (#58072), off (the default) and on, in dark and light, plus zh-CN.
 *
 * Drives the isolated capture entry (website/capture/focus-mode-default.html).
 * Each scene asserts the switch's label and state in the DOM before writing its
 * file, so a run never emits a frame of the wrong state.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6826 --strictPort   # in another shell
 *   node scripts/capture-focus-mode-default.mjs http://127.0.0.1:6826 ../temp-screenshots/focus-mode-default
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6826'
const OUT = process.argv[3] || '../temp-screenshots/focus-mode-default'
mkdirSync(OUT, { recursive: true })

// [file, query, switch label, expected aria-checked]
const SCENES = [
  ['general-off-dark', 'theme=dark', 'Start in Focus Mode', 'false'],
  ['general-on-dark', 'on=1&theme=dark', 'Start in Focus Mode', 'true'],
  ['general-on-light', 'on=1&theme=light', 'Start in Focus Mode', 'true'],
  ['general-on-zh-CN', 'on=1&theme=dark&lang=zh-CN', '以专注模式启动', 'true'],
]

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 900, height: 900 }, deviceScaleFactor: 2 })
let failed = false
for (const [name, query, label, want] of SCENES) {
  await page.goto(`${BASE}/capture/focus-mode-default.html?${query}`)
  await page.addStyleTag({ content: '*, *::before, *::after { transition-duration: 0s !important; animation-duration: 0s !important; }' })
  await page.waitForSelector('[data-capture-root]')
  const sw = page.getByRole('switch', { name: label })
  await sw.waitFor()
  await page.waitForFunction(n => {
    const el = [...document.querySelectorAll('[role="switch"]')].find(e => e.getAttribute('aria-label') === n)
    return el && !el.hasAttribute('aria-disabled')
  }, label)
  const got = await sw.getAttribute('aria-checked')
  console.log(`${name}: aria-checked=${got}`)
  if (got !== want) { failed = true; continue }
  await page.locator('[data-capture-root]').screenshot({ path: `${OUT}/${name}.png` })
}
await browser.close()
if (failed) {
  console.error('a scene did not render the expected switch state')
  process.exit(1)
}
