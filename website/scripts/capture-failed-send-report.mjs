/**
 * Screenshots of the feature-request failure surface
 * (website/capture/failed-send-report.tsx): the transcript with the error row
 * a refused send appends, rendered through the real row registry.
 *
 * Every capture asserts its own marker and the script EXITS NONZERO if one is
 * missing, so it can never quietly emit a screenshot of the wrong state.
 *
 * Usage: node scripts/capture-failed-send-report.mjs <baseUrl> <outDir>
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6807'
const OUT = process.argv[3] || '../temp-screenshots/failed-send-report'
mkdirSync(OUT, { recursive: true })

const run = async () => {
  const browser = await chromium.launch()
  let failed = 0
  for (const theme of ['dark', 'light']) {
    // ── feature-request transcript ──────────────────────────────────────────
    {
      const ctx = await browser.newContext({ viewport: { width: 820, height: 400 }, deviceScaleFactor: 2 })
      const page = await ctx.newPage()
      const errors = []
      page.on('pageerror', e => errors.push(e.message))
      await page.goto(`${BASE}/capture/failed-send-report.html?theme=${theme}`, { waitUntil: 'networkidle' })
      try {
        await page.waitForSelector('text=Send failed: slot agent mismatch', { timeout: 10000 })
        await page.waitForSelector("text=I'd like to request a feature", { timeout: 10000 })
        const root = page.locator('[data-capture-root]')
        await root.screenshot({ path: `${OUT}/feature-request-error-row-${theme}.png` })
        console.log(`ok  feature ${theme}`)
      } catch (e) {
        failed += 1
        console.error(`FAIL feature ${theme}: ${e.message}`, errors)
      }
      await ctx.close()
    }
  }
  await browser.close()
  if (failed) { console.error(`${failed} capture(s) failed`); process.exit(1) }
}

run()
