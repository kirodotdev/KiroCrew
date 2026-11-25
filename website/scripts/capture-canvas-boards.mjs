/**
 * Screenshots of stored canvases in the real editor (website/capture/canvas-board.html),
 * one per .canvas file in a directory: the laid-out reference boards for
 * kiro_crew.surfaces.canvas_layout, judged by eye.
 *
 * Runs its own Vite dev server on loopback for the length of the run.
 *
 * Usage: node scripts/capture-canvas-boards.mjs <dir of .canvas files> [out-dir] [chrome]
 */
import { mkdirSync, readdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { createServer } from 'vite'
import { chromium } from 'playwright'

const SRC = resolve(process.argv[2])
const OUT = resolve(process.argv[3] || SRC)
const channel = process.argv[4] === 'chrome' ? 'chrome' : undefined
mkdirSync(OUT, { recursive: true })

const server = await createServer({
  server: { host: '127.0.0.1', port: 0, strictPort: false, fs: { allow: [process.cwd(), SRC] } },
  logLevel: 'error',
})
await server.listen()
const base = server.resolvedUrls.local[0].replace(/\/$/, '')
const browser = await chromium.launch(channel ? { channel } : {})
let failures = 0

for (const file of readdirSync(SRC).filter(f => f.endsWith('.canvas')).sort()) {
  const page = await browser.newPage({ viewport: { width: 1400, height: 900 } })
  const errors = []
  page.on('pageerror', e => errors.push(String(e)))
  await page.goto(`${base}/capture/canvas-board.html?src=${encodeURIComponent(`/@fs${SRC}/${file}`)}`, { waitUntil: 'networkidle' })
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 })
  await page.waitForTimeout(200)
  const name = file.replace(/\.canvas$/, '')
  await page.screenshot({ path: `${OUT}/${name}.png` })
  const shapes = await page.locator('[data-testid="canvas-shape"]').count()
  console.log(`${name}: ${shapes} shapes, errors: ${JSON.stringify(errors)}`)
  if (errors.length || !shapes) failures++
  await page.close()
}

await browser.close()
await server.close()
process.exit(failures ? 1 : 0)
