/** Real-browser evidence for a valid .json file longer than the read cap (#47403).
 *
 * Starts Vite in-process on loopback and drives the ISOLATED capture entry
 * (website/capture/capped-json-47403.html, the REAL `MarkdownPanel` with a
 * buffer cut at the gateway's cap and `partial: 'truncated'`). It records
 * whether the panel called the file "Invalid JSON": on main it does, with the
 * fix it draws the cut prefix as its source under the partial-read notice.
 *
 * Usage (from website/):
 *   node scripts/capture-47403-capped-json.mjs [outFile.png]
 * Set PW_LD_LIBRARY_PATH when the host lacks the browser's shared libraries.
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { dirname } from 'node:path'

const OUT = process.argv[2] || '../temp-screenshots/47403/capped-json.png'
mkdirSync(dirname(OUT), { recursive: true })

const server = await createServer({ server: { host: '127.0.0.1', port: 0 } })
await server.listen()
const base = server.resolvedUrls.local[0].replace(/\/$/, '')
const { LD_LIBRARY_PATH: _mise, ...env } = process.env
if (process.env.PW_LD_LIBRARY_PATH) env.LD_LIBRARY_PATH = process.env.PW_LD_LIBRARY_PATH
const browser = await chromium.launch({ env })

try {
  const page = await browser.newPage({ viewport: { width: 760, height: 520 }, deviceScaleFactor: 2 })
  page.on('pageerror', e => console.error('pageerror:', e.message))
  await page.goto(`${base}/capture/capped-json-47403.html?theme=dark`, { waitUntil: 'networkidle', timeout: 180000 })
  await page.getByTestId('markdown-panel-partial-notice').waitFor({ timeout: 60000 })
  await page.waitForTimeout(800)
  console.log('invalid JSON notice shown:', (await page.getByTestId('json-viewer-error').count()) > 0)
  await page.screenshot({ path: OUT })
  console.log('wrote', OUT)
} finally {
  await browser.close()
  await server.close()
}
