/**
 * Screenshots of ChatEmbed's note chip (#46570).
 *
 * Drives website/capture/chat-embed-note-chip.html: the REAL ChatEmbed under the
 * REAL AppApiProvider, with a reply that offers an option and a note.
 *
 * Asserted: the note chip shows beside the option chip (dark, light); a click
 * posts ONE note and NO chat send, the bar is gone afterwards and the next poll
 * shows the note row in the chat (dark, light); with
 * `?refuse=1` the failure notice shows and the chip stays. With `EXPECT_NONE=1`
 * (a base build) it asserts the chip is absent and captures that frame.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6813 --strictPort   # in another shell
 *   node scripts/capture-chat-embed-note-chip.mjs http://127.0.0.1:6813 ../temp-screenshots/chat-embed-note-chip
 */
import { chromium } from 'playwright'
import { mkdirSync, statSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6813'
const OUT = process.argv[3] || '../temp-screenshots/chat-embed-note-chip'
const EXPECT_NONE = process.env.EXPECT_NONE === '1'
const NOTE = 'Wait for CI'
const CHIP = `Add to chat as a note: ${NOTE}`
mkdirSync(OUT, { recursive: true })

const browser = await chromium.launch()
const pageErrors = []
let failures = 0
const fail = msg => { console.error(`FAIL: ${msg}`); failures++ }

async function open(query) {
  const page = await browser.newPage({ viewport: { width: 624, height: 520 }, deviceScaleFactor: 1 })
  page.on('pageerror', e => pageErrors.push(String(e)))
  await page.goto(`${BASE}/capture/chat-embed-note-chip.html?${query}`, { waitUntil: 'networkidle' })
  await page.getByText('Show the failing job log').waitFor()
  await page.waitForTimeout(600)
  return page
}

async function shot(page, name) {
  const file = `${OUT}/${name}.png`
  await page.locator('[data-capture-root]').screenshot({ path: file })
  const bytes = statSync(file).size
  if (bytes < 4000) fail(`${name} capture is only ${bytes} bytes`)
  console.log(`${name}: captured ${bytes} bytes`)
}

const chip = page => page.getByRole('button', { name: CHIP })

if (EXPECT_NONE) {
  const page = await open('theme=dark')
  if (await chip(page).count()) fail('base: the note chip is shown')
  await shot(page, 'base-dark')
  await page.close()
} else {
  for (const theme of ['dark', 'light']) {
    const page = await open(`theme=${theme}`)
    if ((await chip(page).count()) !== 1) fail(`${theme}: no note chip`)
    await shot(page, `offer-${theme}`)
    await page.close()
  }

  for (const theme of ['dark', 'light']) {
    const page = await open(`theme=${theme}`)
    await chip(page).click()
    await page.waitForTimeout(600)
    const posts = await page.evaluate(() => ({ note: window.__notePosts, chat: window.__chatPosts }))
    if (posts.note !== 1 || posts.chat !== 0) fail(`picked ${theme}: expected one note and no send, got ${JSON.stringify(posts)}`)
    if (await chip(page).count()) fail(`picked ${theme}: the note chip is still shown`)
    if (await page.getByText('Show the failing job log').count()) fail(`picked ${theme}: the option chip is still shown`)
    // The idle poll runs every 5s; the stub appends the note row on the POST.
    const noteRow = await page.getByText(NOTE, { exact: true }).waitFor({ timeout: 12000 }).then(() => true, () => false)
    if (!noteRow) fail(`picked ${theme}: the note row did not appear in the chat`)
    console.log(`picked ${theme}: ${JSON.stringify(posts)}, note row ${noteRow ? 'shown' : 'missing'}`)
    await shot(page, `picked-${theme}`)
    await page.close()
  }

  {
    const page = await open('theme=dark&refuse=1')
    await chip(page).click()
    await page.getByText('The note was not saved. Try again.').waitFor({ timeout: 5000 })
    if ((await chip(page).count()) !== 1) fail('refused: the note chip is gone')
    const posts = await page.evaluate(() => ({ note: window.__notePosts, chat: window.__chatPosts }))
    if (posts.note !== 1 || posts.chat !== 0) fail(`refused: expected one note and no send, got ${JSON.stringify(posts)}`)
    await shot(page, 'refused-dark')
    await page.close()
  }
}

await browser.close()
if (pageErrors.length) { console.error('page errors:', pageErrors); failures++ }
if (failures) {
  console.error(`${failures} assertion failure(s)`)
  process.exit(1)
}
console.log('ALL GREEN')
