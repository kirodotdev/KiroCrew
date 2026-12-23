/**
 * Screenshot runner for capture/harness-sign-in-again.html.
 *
 * From website/:
 *   npx vite --host 127.0.0.1 --port 6832 --strictPort
 *   node scripts/capture-harness-sign-in-again.mjs http://127.0.0.1:6832 <outdir>
 *
 * Asserts each AFTER episode drew the sign-in card (the command on this
 * machine, the account sign-in and Share again on a runner) before capturing
 * both themes, then presses Share again and captures the shared line.
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6832'
const OUT = process.argv[3] || '../temp-screenshots/harness-sign-in-again'
mkdirSync(OUT, { recursive: true })

// PW_CHROMIUM points at a preinstalled browser when this checkout pins another Playwright.
const browser = await chromium.launch(process.env.PW_CHROMIUM ? { executablePath: process.env.PW_CHROMIUM, args: ['--no-sandbox'] } : {})
let failed = 0
for (const theme of ['light', 'dark']) {
  const ctx = await browser.newContext({ viewport: { width: 820, height: 1400 }, deviceScaleFactor: 2, colorScheme: theme })
  const page = await ctx.newPage()
  const errors = []
  page.on('pageerror', e => errors.push(String(e)))
  try {
    await page.goto(`${BASE}/capture/harness-sign-in-again.html?theme=${theme}`, { waitUntil: 'networkidle' })
    await page.locator('[data-episode="after-local"] [data-testid="harness-sign-in-command"]').waitFor({ timeout: 10000 })
    await page.locator('[data-episode="after-server"] [data-testid="remote-sign-in-start"]').waitFor({ timeout: 10000 })
    await page.locator('[data-episode="after-server-key"] [data-testid="harness-sign-in-share"]').waitFor({ timeout: 10000 })
    if (await page.locator('[data-episode="after-server-key"] [data-testid="harness-sign-in-account"]').count()) {
      throw new Error('the key-only harness unexpectedly shows the account sign-in')
    }
    if (errors.length) throw new Error(`page errors: ${errors.join(' | ')}`)
    await page.locator('[data-capture-root]').screenshot({ path: `${OUT}/harness-sign-in-again-${theme}.png` })
    await page.locator('[data-episode="after-server"] [data-testid="remote-sign-in-start"]').click()
    await page.locator('[data-episode="after-server"] [data-testid="remote-sign-in-url"]').waitFor({ timeout: 10000 })
    await page.locator('[data-episode="after-server"]').screenshot({ path: `${OUT}/harness-sign-in-open-${theme}.png` })
    await page.locator('[data-episode="after-server"] [data-testid="remote-sign-in-cancel"]').click()
    await page.locator('[data-episode="after-server"] [data-testid="harness-sign-in-share"]').click()
    const shared = page.locator('[data-episode="after-server"] [data-testid="harness-sign-in-shared"]')
    await shared.waitFor({ timeout: 10000 })
    await page.locator('[data-episode="after-server"]').screenshot({ path: `${OUT}/harness-sign-in-shared-${theme}.png` })
    console.log(`${theme}: OK`)
  } catch (e) {
    console.error(`${theme}: FAILED — ${e}`)
    failed++
  } finally {
    await ctx.close()
  }
}
await browser.close()
process.exit(failed ? 1 : 0)
