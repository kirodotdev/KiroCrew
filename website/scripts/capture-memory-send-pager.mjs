/**
 * Proof that a paged memory card's range and Previous / Next stay put on a phone:
 * a 12-row card inside a window-tall scroller (`capture/memory-send-card.html?chat=1`),
 * 390x844 with touch, dark and light. For each theme it frames page 1, presses
 * Next, frames page 2, presses Next again (page 3 holds 2 rows) and frames it,
 * reading the pager's on-screen top each time. Fails when the top moves by a
 * pixel or more. Serves the dev build itself (vite in-process, loopback, ephemeral port).
 *
 *   node scripts/capture-memory-send-pager.mjs <out-dir> [webkit|chromium]
 */
import { chromium, webkit } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'

const OUT = resolve(process.argv[2] || '../temp-screenshots/memory-send-pager')
const engine = process.argv[3] === 'webkit' ? webkit : chromium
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
let failed = false
for (const theme of ['dark', 'light']) {
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, hasTouch: true, isMobile: engine === chromium })
  const page = await ctx.newPage()
  await page.goto(`${BASE}/capture/memory-send-card.html?scene=all&theme=${theme}&width=390&lang=en&chat=1&rows=12`, { waitUntil: 'networkidle' })
  await page.waitForSelector('[data-testid="change-card-memory-pager"]', { timeout: 60000 })
  const top = () => page.getByTestId('change-card-memory-pager').evaluate(el => el.getBoundingClientRect().top)
  const tops = []
  for (const [at, name] of [[0, 'page1'], [1, 'page2'], [2, 'page3']]) {
    if (at > 0) {
      // A finger on the button where it is now. Locator.tap() may first scroll
      // the button to the top of the scroller (its actionability retry), which
      // moves the pager before the press and reads as the page turn moving it.
      const box = await page.getByTestId('change-card-memory-next').boundingBox()
      await page.touchscreen.tap(box.x + box.width / 2, box.y + box.height / 2)
      await page.waitForFunction(n => document.querySelector('[data-testid="change-card-memory-range"]')?.textContent?.startsWith(n), String(at * 5 + 1))
    }
    tops.push(await top())
    // The buttons fade to their disabled look (`transition-all`); frame it settled.
    await page.waitForTimeout(400)
    await page.screenshot({ path: `${OUT}/pager-${name}-${theme}.png` })
  }
  console.log(theme, 'pager top on pages 1, 2, 3:', tops.map(t => t.toFixed(1)).join(', '))
  if (tops.some(t => Math.abs(t - tops[0]) >= 1)) failed = true
  await ctx.close()
}
await browser.close()
await server.close()
console.log(failed ? 'FAIL' : 'PASS')
process.exit(failed ? 1 : 0)
