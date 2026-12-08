/**
 * Proof that a `memory.send` card's rows scroll with the chat on a phone: WebKit,
 * a 390x844 touch viewport, the card inside a window-tall scroller
 * (`capture/memory-send-card.html?chat=1`). Fails when any element inside the
 * card scrolls on its own, or when scrolling the chat does not move the rows.
 * Frames go to <out-dir>. Serves the dev build itself (vite in-process, loopback,
 * ephemeral port).
 *
 *   node scripts/capture-memory-send-scroll.mjs <out-dir> [webkit|chromium]
 */
import { chromium, webkit } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'

const OUT = resolve(process.argv[2] || '../temp-screenshots/memory-send-scroll')
const engine = process.argv[3] === 'chromium' ? chromium : webkit
mkdirSync(OUT, { recursive: true })
const server = await createServer({
  configFile: './vite.config.ts',
  server: { host: '127.0.0.1', port: 0, strictPort: false },
  logLevel: 'warn',
})
await server.listen()
const BASE = server.resolvedUrls?.local?.[0]?.replace(/\/$/, '')
const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await engine.launch({ env: browserEnv })
const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: engine === chromium ? true : undefined, hasTouch: true })
const page = await ctx.newPage()
let failed = false
await page.goto(`${BASE}/capture/memory-send-card.html?scene=all&theme=dark&width=390&lang=en&chat=1`, { waitUntil: 'networkidle' })
await page.waitForSelector('[data-testid="change-card-memory-rows"]', { timeout: 60000 })
// Every element inside the card that could scroll on its own.
const inner = await page.evaluate(() => {
  const card = document.querySelector('[data-capture-chat] > *:nth-child(2)')
  return [...(card?.querySelectorAll('*') ?? [])].filter(el => {
    const s = getComputedStyle(el)
    return /(auto|scroll)/.test(s.overflowY) && el.scrollHeight > el.clientHeight + 1
  }).map(el => `${el.tagName.toLowerCase()}[data-testid=${el.getAttribute('data-testid')}]`)
})
console.log('inner scrollers:', JSON.stringify(inner))
if (inner.length) failed = true
await page.screenshot({ path: `${OUT}/phone-top.png` })
const before = await page.getByTestId('change-card-memory-row').last().boundingBox()
await page.evaluate(() => { document.querySelector('[data-capture-chat]').scrollTop += 200 })
await page.waitForTimeout(300)
const after = await page.getByTestId('change-card-memory-row').last().boundingBox()
console.log('last row y before/after a 200px chat scroll:', before?.y, after?.y)
if (!before || !after || Math.round(before.y - after.y) !== 200) failed = true
await page.screenshot({ path: `${OUT}/phone-scrolled.png` })
await browser.close()
await server.close()
console.log(failed ? 'FAIL' : 'PASS')
process.exit(failed ? 1 : 0)
