/**
 * Screenshots of Settings -> Chat -> Side Panel with the File Preview Size row
 * (#58346): the default, a raised value with the choice list open, in dark and
 * light, plus ja.
 *
 * Drives the isolated capture entry (website/capture/file-preview-size.html).
 * Each scene asserts the row's label and selected value in the DOM before
 * writing its file, so a run never emits a frame of the wrong state.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6827 --strictPort   # in another shell
 *   node scripts/capture-file-preview-size.mjs http://127.0.0.1:6827 ../temp-screenshots/file-preview-size
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6827'
const OUT = process.argv[3] || '../temp-screenshots/file-preview-size'
mkdirSync(OUT, { recursive: true })

// [file, query, row label, expected trigger text, open the list]
const SCENES = [
  ['sidepanel-default-dark', 'theme=dark', 'File Preview Size', '0.5 MB (default)', false],
  ['sidepanel-raised-dark', 'kb=5120&theme=dark', 'File Preview Size', '5 MB', false],
  ['sidepanel-choices-light', 'kb=5120&theme=light', 'File Preview Size', '5 MB', true],
  ['sidepanel-raised-ja', 'kb=5120&theme=dark&lang=ja', 'ファイルプレビューのサイズ', '5 MB', false],
]

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1100, height: 1000 }, deviceScaleFactor: 2 })
let failed = false
for (const [name, query, label, want, open] of SCENES) {
  await page.goto(`${BASE}/capture/file-preview-size.html?${query}`)
  await page.addStyleTag({ content: '*, *::before, *::after { transition-duration: 0s !important; animation-duration: 0s !important; }' })
  await page.waitForSelector('[data-capture-root]')
  const trigger = page.getByRole('combobox', { name: label })
  await trigger.waitFor()
  await page.waitForFunction(n => {
    const el = [...document.querySelectorAll('[role="combobox"]')].find(e => e.getAttribute('aria-label') === n)
    return el && !el.hasAttribute('disabled') && el.getAttribute('aria-disabled') !== 'true' && (el.textContent || '').trim() !== '—'
  }, label)
  const got = ((await trigger.textContent()) || '').trim()
  console.log(`${name}: selected=${JSON.stringify(got)}`)
  if (got !== want) { failed = true; continue }
  if (open) {
    await trigger.click()
    const options = await page.getByRole('option').allTextContents()
    console.log(`${name}: options=${JSON.stringify(options.map(o => o.trim()))}`)
    if (options.length !== 5) { failed = true; continue }
  }
  await page.locator('[data-capture-root]').screenshot({ path: `${OUT}/${name}.png` })
}
await browser.close()
if (failed) {
  console.error('a scene did not render the expected row state')
  process.exit(1)
}
