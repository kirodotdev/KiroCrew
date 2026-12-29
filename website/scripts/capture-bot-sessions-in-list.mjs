/**
 * Screenshots of a Bot's own switch that keeps its sessions in the person's Sessions list.
 *
 * Drives the isolated capture entry (website/capture/bot-sessions-in-list.html):
 * a Bot's Sessions list with this Bot's own switch (the all-Bots one lives only in
 * Settings), with the all-Bots setting off and on, in a 380px card and at phone
 * width. Each scene asserts the switch's state before writing its file, so a run
 * never emits a frame of the wrong state.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6825 --strictPort   # in another shell
 *   node scripts/capture-bot-sessions-in-list.mjs http://127.0.0.1:6825 ../temp-screenshots/bot-sessions-in-list
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6825'
const OUT = process.argv[3] || '../temp-screenshots/bot-sessions-in-list'
mkdirSync(OUT, { recursive: true })

const THIS = "Show Release Bot's sessions in Sessions"

// [file, query, expected this-Bot state, this-Bot locked]
const SCENES = [
  ['sessions-global-off', 'global=0&own=1', 'true', false],
  ['sessions-global-on', 'global=1&own=0', 'true', true],
  ['phone-sessions-global-off', 'global=0&own=1&phone=1', 'true', false],
  ['phone-sessions-global-on', 'global=1&own=0&phone=1', 'true', true],
]

const browser = await chromium.launch()
const card = await browser.newPage({ viewport: { width: 440, height: 640 }, deviceScaleFactor: 2 })
const phonePage = await browser.newPage({ viewport: { width: 360, height: 640 }, deviceScaleFactor: 3 })
let failed = false
for (const [name, query, thisState, locked] of SCENES) {
  const page = query.includes('phone=1') ? phonePage : card
  await page.goto(`${BASE}/capture/bot-sessions-in-list.html?${query}`)
  await page.addStyleTag({ content: '*, *::before, *::after { transition-duration: 0s !important; animation-duration: 0s !important; }' })
  await page.waitForSelector('[data-capture-root]')
  const own = page.getByRole('switch', { name: THIS })
  await own.waitFor()
  await page.waitForFunction(([n, lockedWant]) => {
    const el = [...document.querySelectorAll('[role="switch"]')].find(e => e.getAttribute('aria-label') === n)
    return el && el.hasAttribute('aria-disabled') === lockedWant
  }, [THIS, locked])
  const got = [await own.getAttribute('aria-checked'), String((await own.getAttribute('aria-disabled')) === 'true'), String(await page.getByRole('switch').count())]
  const want = [thisState, String(locked), '1']
  console.log(`${name}: ${got.join(' ')}`)
  if (got.join() !== want.join()) { failed = true; continue }
  const cut = await page.evaluate(() => [...document.querySelectorAll('[data-testid^="bot-sessions-in-list-"] span.font-semibold')]
    .filter(el => el.scrollWidth > el.clientWidth).length)
  if (cut) { console.log(`${name}: ${cut} label(s) cut off`); failed = true; continue }
  await page.locator('[data-capture-root]').screenshot({ path: `${OUT}/${name}.png` })
}
await browser.close()
if (failed) {
  console.error('a scene did not render the expected switch states')
  process.exit(1)
}
