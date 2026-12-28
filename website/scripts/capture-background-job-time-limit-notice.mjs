/** Real-browser evidence on capture/background-job-time-limit-notice.html: the
 * chat rows of a background job Kiro Crew stops at its 2-hour limit, and of a
 * stop the engine refused, drawn by the real transcript.
 *
 * Serves the dev build itself (vite in-process, loopback, ephemeral port).
 *
 * Frames per theme (dark, light), element-scoped:
 *   time-limit-notice-<theme>.png
 *
 * Usage (in website/):
 *   node scripts/capture-background-job-time-limit-notice.mjs ../temp-screenshots/time-limit
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'

const OUT = resolve(process.argv[2] || '../temp-screenshots/time-limit')
mkdirSync(OUT, { recursive: true })
// Playwright's bundled Chromium must not load the host's mise library path.
const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv })
const vite = await createServer({ configFile: './vite.config.ts', logLevel: 'warn', server: { host: '127.0.0.1', port: 0 } })
await vite.listen()
const origin = vite.resolvedUrls.local[0].replace(/\/$/, '')
const failed = []
function expect(label, ok) {
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${label}`)
  if (!ok) failed.push(label)
}

for (const theme of ['dark', 'light']) {
  const ctx = await browser.newContext({ viewport: { width: 800, height: 1000 }, deviceScaleFactor: 2 })
  const page = await ctx.newPage()
  const errors = []
  page.on('pageerror', e => errors.push(String(e)))
  await page.goto(`${origin}/capture/background-job-time-limit-notice.html?theme=${theme}`, { waitUntil: 'networkidle' })
  await page.waitForSelector('[data-scene="refused"]', { timeout: 60000 })
  await page.waitForTimeout(500)
  const text = async id => (await page.locator(`[data-scene="${id}"]`).innerText()).trim()
  const stopped = await text('stopped')
  const refused = await text('refused')
  expect(`[${theme}] the stop row names the job and the 2-hour limit`, /background job "nightly export" in this chat: it ran for 2 hours/.test(stopped))
  expect(`[${theme}] the reply after it reads`, /Kiro stops any job at 2 hours/.test(stopped))
  expect(`[${theme}] a refused stop says the job keeps running`, /could not stop the background job "nightly export".*keeps running/s.test(refused))
  expect(`[${theme}] no page errors`, errors.length === 0)
  if (errors.length) console.log(errors.join('\n'))
  await page.locator('[data-capture-root]').screenshot({ path: resolve(OUT, `time-limit-notice-${theme}.png`) })
  await ctx.close()
}
await browser.close()
await vite.close()
if (failed.length) {
  console.error(`${failed.length} check(s) failed`)
  process.exit(1)
}
console.log(`wrote ${OUT}`)
