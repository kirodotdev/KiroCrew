/**
 * Screenshot harness: a conductor's Sessions row line while its worker holds an
 * unanswered person ask (#47488), once with only the worker's sub-agents running
 * and once with its model turn running. Prints each row's line text.
 *
 * Gateway-free: an in-process vite dev server serves the build-excluded capture
 * entry (capture/crew-row-needs-you-background.html); the crew-workers read gets
 * one worker in the `working` group, every other /api/ read an empty object.
 *
 * Usage: node scripts/capture-47488-crew-row-needs-you.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { createServer } from 'vite'
import { chromiumExecutable } from './lib/chromium-executable.mjs'

const OUT = process.argv[2] || 'temp-screenshots/47488-crew-row-needs-you'
mkdirSync(OUT, { recursive: true })

const WORKER = { 'root-bg': 'w-bg', 'root-turn': 'w-turn' }

const vite = await createServer({
  configFile: new URL('../vite.config.ts', import.meta.url).pathname,
  server: { port: 0, host: '127.0.0.1' },
  logLevel: 'error',
})
await vite.listen()
const BASE = `http://127.0.0.1:${vite.httpServer.address().port}`
const browser = await chromium.launch({ executablePath: chromiumExecutable() })

let failed = false
try {
  for (const theme of ['light', 'dark']) {
    const context = await browser.newContext({ deviceScaleFactor: 2, viewport: { width: 520, height: 400 } })
    const page = await context.newPage()
    page.on('pageerror', e => { console.log(`FAIL pageerror: ${e.message}`); failed = true })
    await page.route(`${BASE}/api/**`, route => {
      const m = /\/api\/chat\/slots\/([^/]+)\/crew-workers/.exec(route.request().url())
      if (!m) return route.fulfill({ json: {} })
      const root = decodeURIComponent(m[1])
      return route.fulfill({ json: { root, workers: [{ key: WORKER[root], title: 'Worker', agent: '', status: 'working', group: 'working', last_activity: '', ledger_item: 'it_q', created_by: root }] } })
    })
    await page.goto(`${BASE}/capture/crew-row-needs-you-background.html?theme=${theme}`, { waitUntil: 'domcontentloaded' })
    await page.waitForFunction(() => document.querySelectorAll('[data-testid="crew-root-summary"]').length === 2, null, { timeout: 30_000 })
    await page.evaluate(() => document.fonts.ready)
    await page.waitForTimeout(800)
    const lines = await page.evaluate(() => Array.from(document.querySelectorAll('[data-capture-row]')).map(row => `${row.getAttribute('data-capture-row')}: ${row.querySelector('[data-testid="crew-root-summary"]')?.textContent ?? ''}`))
    for (const line of lines) console.log(`${theme} ${line}`)
    await page.locator('[data-capture-root]').screenshot({ path: `${OUT}/${theme}.png` })
    console.log(`wrote ${OUT}/${theme}.png`)
    await context.close()
  }
} finally {
  await browser.close()
  await vite.close()
}
process.exit(failed ? 1 : 0)
