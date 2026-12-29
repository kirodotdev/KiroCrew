/**
 * Screenshot runner for capture/mcp-start-reason-62458.html (#62458).
 *
 * From website/:
 *   npx vite --host 127.0.0.1 --port 6862 --strictPort
 *   node scripts/capture-mcp-start-reason-62458.mjs http://127.0.0.1:6862 <outdir>
 *
 * Asserts the panel renders six failed rows, each with the reason after the panel's
 * own "Failed to start in this session" label and its "Ask the agent" button, then
 * saves one frame per theme.
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6862'
const OUT = process.argv[3] || '../temp-screenshots/mcp-start-reason-62458'
mkdirSync(OUT, { recursive: true })

const browser = await chromium.launch()
let failed = 0
for (const theme of ['dark', 'light']) {
  const ctx = await browser.newContext({
    viewport: { width: 680, height: 900 },
    deviceScaleFactor: 2,
    colorScheme: theme,
  })
  const page = await ctx.newPage()
  const errors = []
  page.on('pageerror', e => errors.push(String(e)))
  try {
    await page.goto(`${BASE}/capture/mcp-start-reason-62458.html?theme=${theme}`, { waitUntil: 'networkidle' })
    await page.addStyleTag({
      content: '*, *::before, *::after { animation-duration: 0s !important;'
        + ' transition-duration: 0s !important; }',
    })
    await page.waitForSelector('[data-capture-root]')
    const rows = await page.getByText(/^Failed to start in this session: /).count()
    const buttons = await page.getByRole('button', { name: 'Ask the agent', exact: true }).count()
    if (rows !== 6 || buttons !== 6) throw new Error(`expected 6 failed rows, got ${rows} (${buttons} buttons)`)
    if (errors.length) throw new Error(`page errors: ${errors.join(' | ')}`)
    await page.locator('[data-capture-root]').screenshot({ path: `${OUT}/after-${theme}.png` })
    console.log(`${theme}: ${rows} rows — OK`)
  } catch (e) {
    console.error(`${theme}: FAILED — ${e}`)
    failed++
  }
  await ctx.close()
}
await browser.close()
process.exit(failed ? 1 : 0)
