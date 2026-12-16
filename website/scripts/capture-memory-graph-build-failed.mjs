/**
 * Screenshots of Memory > Graph after a store's first layout build failed
 * (GH #45895), via the capture/memory-graph-build-failed harness. Asserts the
 * notice says the build failed before shooting.
 *
 * Usage: node scripts/capture-memory-graph-build-failed.mjs <viteBase> <outDir>
 */
import { chromium } from 'playwright'

const base = process.argv[2] || 'http://127.0.0.1:5199'
const out = process.argv[3] || '../temp-screenshots/memory-graph-build-failed'

const b = await chromium.launch()
for (const theme of ['dark', 'light']) {
  const ctx = await b.newContext({ viewport: { width: 760, height: 360 }, deviceScaleFactor: 2 })
  const p = await ctx.newPage()
  await p.goto(`${base}/capture/memory-graph-build-failed.html?theme=${theme}`, { waitUntil: 'networkidle' })
  const notice = p.locator('[data-testid="memory-graph-load-error"]')
  await notice.waitFor({ timeout: 20_000 })
  const text = await notice.innerText()
  if (!text.includes('The graph could not be built.')) throw new Error(`notice does not say the build failed: ${text}`)
  const file = `${out}/memory-graph-build-failed-${theme}.png`
  await p.locator('[data-capture-root]').screenshot({ path: file })
  console.log(`captured ${file} :: ${text.replace(/\s+/g, ' ')}`)
  await ctx.close()
}
await b.close()
