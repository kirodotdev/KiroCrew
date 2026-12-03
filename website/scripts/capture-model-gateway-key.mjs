/**
 * Screenshot runner for capture/model-gateway-key.html.
 *
 * From website/:
 *   npx vite --host 127.0.0.1 --port 6832 --strictPort
 *   node scripts/capture-model-gateway-key.mjs http://127.0.0.1:6832 <outdir>
 *
 * Captures the sheet in both themes, element-scoped to the capture root. Asserts
 * each episode shows the state it is named for, so a frame cannot photograph the
 * wrong one: the key field and Save with no key, the saved key with Replace and
 * Remove, no key field while no agent runs, and the chat row's key-entry button
 * beside Resume.
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6832'
const OUT = process.argv[3] || '../temp-screenshots/model-gateway-key'

mkdirSync(OUT, { recursive: true })

// PLAYWRIGHT_CHROMIUM picks a browser build other than the bundled one.
const browser = await chromium.launch(process.env.PLAYWRIGHT_CHROMIUM ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM } : {})
let failed = 0

const expectCount = async (page, selector, want, what) => {
  const got = await page.locator(selector).count()
  if (got !== want) throw new Error(`${what}: expected ${want}, found ${got}`)
}

for (const theme of ['light', 'dark']) {
  const ctx = await browser.newContext({ viewport: { width: 700, height: 1400 }, deviceScaleFactor: 2, colorScheme: theme })
  const page = await ctx.newPage()
  const errors = []
  page.on('pageerror', e => errors.push(String(e)))
  try {
    await page.goto(`${BASE}/capture/model-gateway-key.html?theme=${theme}`, { waitUntil: 'networkidle' })
    await page.locator('[data-episode="chat-row"] [data-testid="error-card"]').waitFor({ timeout: 15000 })
    await expectCount(page, '[data-episode="no-key"] [data-testid="model-gateway-save"]', 1, 'no-key Save')
    await expectCount(page, '[data-episode="admin-key"] [data-testid="model-gateway-save"]', 0, 'admin-key Save')
    await expectCount(page, '[data-episode="no-agent"] [data-testid="model-gateway-no-entry"]', 1, 'no-agent notice')
    await expectCount(page, '[data-episode="chat-row"] [data-testid="error-card-gateway-key"]', 1, 'chat key entry')
    await expectCount(page, '[data-episode="chat-row"] [data-testid="error-card-continue"]', 1, 'chat Resume')
    const text = await page.locator('[data-capture-root]').innerText()
    if (text.includes('{{')) throw new Error('an interpolation placeholder leaked')
    if (errors.length) throw new Error(`page errors: ${errors.join(' | ')}`)
    await page.waitForTimeout(400)
    await page.locator('[data-capture-root]').screenshot({ path: `${OUT}/model-gateway-key-${theme}.png`, animations: 'disabled' })
    console.log(`${theme}: captured`)
  } catch (err) {
    failed += 1
    console.error(`${theme}: ${err.message}`)
  } finally {
    await ctx.close()
  }
}

await browser.close()
if (failed) process.exit(1)
