/**
 * Screenshots of a chat send the gateway never recorded (#53865), off the isolated entry
 * (capture/unrecorded-send-check.html), which mounts the REAL ChatPage.
 *
 * Every /api/ call is answered here from fixtures, and any request to a host other than 127.0.0.1
 * is aborted, so nothing reaches a network. `POST /api/chat`
 * is held unanswered so the client's own 10 s deadline fires (`response-late`), and the chat's
 * rows (`GET /api/chat/slots/slot-a`) never hold the send and say the chat is not running. The
 * frame is shot 16 s after the strip appears, past both of the page's reads of those rows (3 s and
 * 13 s after the deadline).
 *
 * The run ASSERTS the state before each frame:
 *   --expect before  the pending bubble, its "Delivery pending" line, the strip and Stop are all
 *                    still there, and the composer is empty
 *   --expect after   the page read the rows twice; Stop is gone, the bubble and the strip stay, the
 *                    strip says the chat has no record of the message yet, and the composer is
 *                    still empty
 *
 * Usage (from website/):
 *   npx vite --host 127.0.0.1 --port 6853 --strictPort     # another shell
 *   node scripts/capture-unrecorded-send-check.mjs http://127.0.0.1:6853 <outDir> --expect after|before
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'

const BASE = process.argv[2] || 'http://127.0.0.1:6853'
const OUT = process.argv[3] || '../temp-screenshots/unrecorded-send-check'
const expectArg = process.argv.indexOf('--expect')
const EXPECT = expectArg > -1 ? process.argv[expectArg + 1] : 'after'
if (!['after', 'before'].includes(EXPECT)) throw new Error(`--expect must be after|before, got ${EXPECT}`)
mkdirSync(OUT, { recursive: true })

const MESSAGE = 'Rerun the Windows unit job on the release branch'
const PENDING_LINE = 'Delivery pending'
const NO_RECORD = 'the chat has no record of this message yet'
/** Byte-equal to the entry's preloaded transcript: the mount refetch replaces it. */
const ROWS = [
  { role: 'user', content: 'Which checks failed on the release branch?', cls: '', ts: '2026-12-15T16:03:41Z' },
  { role: 'assistant', content: 'Two checks failed: the Windows unit job and the i18n gate.', cls: '', ts: '2026-12-15T16:12:30Z' },
]

const browser = await chromium.launch(
  process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE } : undefined,
)
let failed = 0
for (const theme of ['light', 'dark']) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 820 }, deviceScaleFactor: 2, colorScheme: theme })
  const page = await ctx.newPage()
  const errors = []
  page.on('pageerror', e => errors.push(e.message))
  let posted = 0
  let rowReads = 0
  let offHost = 0
  await page.route('**/*', route => {
    const req = route.request()
    const url = new URL(req.url())
    if (url.hostname !== '127.0.0.1') { offHost += 1; return route.abort() }
    if (!url.pathname.startsWith('/api/')) return route.continue()
    const path = url.pathname
    // Held: no receipt ever comes, as when the gateway never records the send.
    if (path === '/api/chat' && req.method() === 'POST') { posted += 1; return }
    if (path === '/api/chat/slots/slot-a') {
      rowReads += 1
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ key: 'slot-a', title: 'Release prep', running: false, has_more: false, total: ROWS.length, messages: ROWS, queue: [] }) })
    }
    if (/\/api\/chat\/(tags|pins|folders|tag-columns)$/.test(path)) return route.fulfill({ status: 200, contentType: 'application/json', body: '[]' })
    const isList = /commands|skills|agents$|sessions|files|history|models|artifacts|folders|slots$/.test(path)
    return route.fulfill({ status: 200, contentType: 'application/json', body: isList ? '[]' : '{}' })
  })
  await page.routeWebSocket(/\/api\/ws/, () => {})
  await page.goto(`${BASE}/capture/unrecorded-send-check.html?theme=${theme}`)
  const fail = msg => { console.error(`  FAIL ${theme}: ${msg}` + (errors.length ? ` (${errors[0]})` : '')); failed += 1 }
  try {
    await page.waitForSelector('[data-capture-root]', { timeout: 20000 })
    await page.getByText('Two checks failed').first().waitFor({ timeout: 20000 })
    const composer = page.getByLabel('Message input').first()
    await composer.fill(MESSAGE)
    await composer.press('Enter')
    const strip = page.getByTestId('delivery-exit-dismiss')
    await strip.waitFor({ state: 'visible', timeout: 20000 })
    const readsAtDeadline = rowReads
    await page.waitForTimeout(16000)
    const shape = {
      posted,
      rowReads: rowReads - readsAtDeadline,
      bubble: await page.locator('.message-bubble', { hasText: MESSAGE }).count(),
      pendingLine: await page.getByText(PENDING_LINE).count(),
      strip: await strip.count(),
      stop: await page.locator('button[aria-label="Stop generation"]').count(),
      // The screen-reader announcement repeats the text; count the drawn line only.
      noRecord: await page.getByText(NO_RECORD).evaluateAll(els => els.filter(e => !e.closest('.sr-only')).length),
      offHost,
      composer: await composer.inputValue(),
    }
    const ok = EXPECT === 'before'
      ? shape.posted === 1 && shape.bubble >= 1 && shape.pendingLine >= 1 && shape.strip === 1 && shape.stop >= 1 && shape.noRecord === 0 && shape.composer === ''
      : shape.posted === 1 && shape.rowReads >= 2 && shape.bubble >= 1 && shape.strip === 1 && shape.stop === 0 && shape.noRecord === 1 && shape.composer === ''
    if (!ok) fail(`--expect ${EXPECT} but saw ${JSON.stringify(shape)}`)
    else {
      await page.screenshot({ path: join(OUT, `${EXPECT}-${theme}.png`) })
      console.log(`  ${theme}/${EXPECT} -> ${JSON.stringify(shape)}`)
    }
  } catch (e) {
    fail(String(e).slice(0, 300))
  }
  await ctx.close()
}
await browser.close()
if (failed) { console.error(`${failed} frame(s) failed`); process.exit(1) }
