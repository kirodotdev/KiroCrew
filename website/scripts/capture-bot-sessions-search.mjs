/**
 * Screenshots of a Bot's Sessions search: the box over the list, a query that
 * filters the rows and lists the sessions whose messages hold it, a query nothing
 * matches, and a one-character query.
 *
 * Drives the isolated capture entry (website/capture/bot-sessions-search.html) in a
 * 380px card and at phone width. Each scene asserts what it shows before writing its
 * file, so a run never emits a frame of the wrong state.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6826 --strictPort   # in another shell
 *   node scripts/capture-bot-sessions-search.mjs http://127.0.0.1:6826 ../temp-screenshots/bot-sessions-search
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6826'
const OUT = process.argv[3] || '../temp-screenshots/bot-sessions-search'
mkdirSync(OUT, { recursive: true })

// [file, query, rows the filter shows, conversation hits, "nothing matches" shown]
const SCENES = [
  ['search-box', '', 6, 0, false],
  ['search-pr-4711', 'q=4711', 1, 3, false],
  ['search-no-match', 'q=walrus', 0, 0, true],
  ['search-short', 'q=7', 1, 0, false],
  ['search-done-unfolded', 'q=review', 3, 1, false],
  ['search-reading', 'q=4711&hold=1', 1, 0, false],
  ['search-failed', 'q=4711&fail=1', 1, 0, false],
  ['search-pr-4711-light', 'q=4711&theme=light', 1, 3, false],
  ['search-cut-short', 'q=4711&cut=1', 1, 3, false],
  ['search-pr-4711-zh', 'q=4711&lang=zh-CN', 1, 3, false],
  ['phone-search-pr-4711', 'q=4711&phone=1', 1, 3, false],
]

const browser = await chromium.launch()
const card = await browser.newPage({ viewport: { width: 440, height: 760 }, deviceScaleFactor: 2 })
const phonePage = await browser.newPage({ viewport: { width: 360, height: 760 }, deviceScaleFactor: 3 })
let failed = false
for (const [name, query, rows, hits, empty] of SCENES) {
  const page = query.includes('phone=1') ? phonePage : card
  await page.goto(`${BASE}/capture/bot-sessions-search.html?${query}`)
  await page.addStyleTag({ content: '*, *::before, *::after { transition-duration: 0s !important; animation-duration: 0s !important; }' })
  await page.waitForSelector('[data-testid="mate-sessions-search"]')
  if (hits) await page.waitForSelector('[data-testid="mate-sessions-search-hit"]')
  if (empty) await page.waitForSelector('[data-testid="mate-sessions-search-empty"]')
  if (name === 'search-cut-short') await page.waitForSelector('[data-testid="mate-sessions-search-cut"]')
  if (name === 'search-reading') await page.waitForSelector('[data-testid="mate-sessions-search-reading"]')
  if (name === 'search-failed') await page.waitForSelector('[role="alert"]')
  if (name === 'search-done-unfolded') await page.waitForSelector('[data-testid="mate-sessions-done"][open]')
  if (name === 'search-short') await page.waitForSelector('[data-testid="mate-sessions-search-short"]')
  if (!query.includes('q=')) await page.waitForSelector('[data-testid="mate-session-open"]')
  const got = [
    await page.getByTestId('mate-session-open').count(),
    await page.getByTestId('mate-sessions-search-hit').count(),
    (await page.getByTestId('mate-sessions-search-empty').count()) > 0,
  ]
  console.log(`${name}: ${got.join(' ')}`)
  if (got.join() !== [rows, hits, empty].join()) { failed = true; continue }
  await page.locator('[data-capture-root]').screenshot({ path: `${OUT}/${name}.png` })
}
await browser.close()
if (failed) {
  console.error('a scene did not render the expected rows')
  process.exit(1)
}
