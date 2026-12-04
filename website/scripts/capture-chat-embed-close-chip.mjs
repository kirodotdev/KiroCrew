/**
 * Screenshots of ChatEmbed's close chip (#47301), driving capture/chat-embed-close-chip.html.
 * Asserts the host-named neutral and danger chips (dark, light) and the default neutral
 * "Close" chip show with `onCloseOffer`, only danger carries the danger tone, one click hands
 * the label to the host once with no write request and the host shows its own feedback, and
 * `?host=0` shows none. `EXPECT_NONE=1` (a base build) asserts no chip even with the callback set.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6814 --strictPort   # in another shell
 *   node scripts/capture-chat-embed-close-chip.mjs http://127.0.0.1:6814 ../temp-screenshots/chat-embed-close-chip
 */
import { chromium } from 'playwright'
import { mkdirSync, statSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6814'
const OUT = process.argv[3] || '../temp-screenshots/chat-embed-close-chip'
const EXPECT_NONE = process.env.EXPECT_NONE === '1'
const LABEL = 'Release is tagged'
const CASES = {
  default: { name: `Close — ${LABEL}`, tone: 'neutral', feedback: 'Chat closed' },
  neutral: { name: `Hide chat — ${LABEL}`, tone: 'neutral', feedback: 'Chat hidden' },
  danger: { name: `End session — ${LABEL}`, tone: 'danger', feedback: 'Session ended' },
}
mkdirSync(OUT, { recursive: true })

const browser = await chromium.launch()
const pageErrors = []
let failures = 0
const fail = msg => { console.error(`FAIL: ${msg}`); failures++ }

async function open(query) {
  const page = await browser.newPage({ viewport: { width: 624, height: 540 }, deviceScaleFactor: 1 })
  page.on('pageerror', e => pageErrors.push(String(e)))
  await page.goto(`${BASE}/capture/chat-embed-close-chip.html?${query}`, { waitUntil: 'networkidle' })
  await page.getByText('Show the release notes').waitFor()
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

const anyChip = page => page.locator('[data-option-action="close"]')

async function offerAndPick(tone, theme) {
  const want = CASES[tone]
  const tag = `${tone}-${theme}`
  const page = await open(`theme=${theme}&tone=${tone}`)
  const chip = page.getByRole('button', { name: want.name })
  if ((await chip.count()) !== 1) fail(`${tag}: no "${want.name}" chip`)
  else if ((await chip.getAttribute('data-tone')) !== want.tone) fail(`${tag}: chip tone is ${await chip.getAttribute('data-tone')}`)
  await shot(page, `offer-${tag}`)
  const before = await page.evaluate(() => window.__writes)
  await chip.click()
  await page.waitForTimeout(600)
  const after = await page.evaluate(() => ({ offers: window.__closeOffers, writes: window.__writes }))
  if (JSON.stringify(after.offers) !== JSON.stringify([LABEL])) fail(`picked ${tag}: host got ${JSON.stringify(after.offers)}`)
  if (after.writes !== before) fail(`picked ${tag}: ${after.writes - before} write request(s) on the click`)
  if (!(await page.getByText(want.feedback).count())) fail(`picked ${tag}: host feedback "${want.feedback}" not shown`)
  console.log(`picked ${tag}: ${JSON.stringify(after.offers)}, writes on click ${after.writes - before}`)
  await shot(page, `picked-${tag}`)
  await page.close()
}

if (EXPECT_NONE) {
  for (const theme of ['dark', 'light']) {
    const page = await open(`theme=${theme}`)
    if (await anyChip(page).count()) fail(`base ${theme}: a close chip is shown`)
    await shot(page, `base-${theme}`)
    await page.close()
  }
} else {
  for (const tone of ['neutral', 'danger']) {
    for (const theme of ['dark', 'light']) await offerAndPick(tone, theme)
  }
  await offerAndPick('default', 'dark')

  {
    const page = await open('theme=dark&host=0')
    if (await anyChip(page).count()) fail('no host: a close chip is shown')
    await shot(page, 'no-host-dark')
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
