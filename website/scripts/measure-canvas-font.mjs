/**
 * Measures the board's own font in a real browser and prints the per-character advance
 * widths (in em, weights 400 and 700) as Python, for kiro_crew/surfaces/canvas_metrics.py.
 * The backend sizes text boxes from this table, so a box fits the words the editor draws.
 *
 * Usage: node scripts/measure-canvas-font.mjs <any .canvas file> [chrome]
 */
import { resolve } from 'node:path'
import { createServer } from 'vite'
import { chromium } from 'playwright'

const SRC = resolve(process.argv[2])
const dir = resolve(SRC, '..')
const server = await createServer({
  server: { host: '127.0.0.1', port: 0, strictPort: false, fs: { allow: [process.cwd(), dir] } },
  logLevel: 'error',
})
await server.listen()
const base = server.resolvedUrls.local[0].replace(/\/$/, '')
const browser = await chromium.launch(process.argv[3] === 'chrome' ? { channel: 'chrome' } : {})
const page = await browser.newPage({ viewport: { width: 1400, height: 900 } })
await page.goto(`${base}/capture/canvas-board.html?src=${encodeURIComponent(`/@fs${SRC}`)}`, { waitUntil: 'networkidle' })
await page.waitForFunction(() => window.__ready === true, null, { timeout: 15000 })

const out = await page.evaluate(async () => {
  const family = getComputedStyle(document.querySelector('[data-testid="canvas-shape"]') ?? document.body).fontFamily
  for (const w of [400, 700]) await document.fonts.load(`${w} 100px ${family}`)
  const ctx = document.createElement('canvas').getContext('2d')
  const em = 1000
  const table = {}
  for (const weight of [400, 700]) {
    ctx.font = `${weight} ${em}px ${family}`
    table[weight] = {}
    for (let c = 32; c < 127; c++) table[weight][c] = +(ctx.measureText(String.fromCharCode(c)).width / em).toFixed(4)
  }
  // How far the per-character sum is from the whole string, kerning included.
  const samples = ['Where the power comes from', 'Substation → campus', 'The token never reaches agent commands.', 'Wind, solar, hydro 27%']
  const drift = samples.map(s => {
    ctx.font = `400 ${em}px ${family}`
    const whole = ctx.measureText(s).width / em
    const sum = [...s].reduce((a, ch) => a + (table[400][ch.charCodeAt(0)] ?? table[400][110]), 0)
    return +((sum / whole - 1) * 100).toFixed(2)
  })
  const resolved = family
  return { table, drift, resolved }
})
console.error(`font: ${out.resolved}; per-character sum vs whole string, percent: ${out.drift.join(', ')}`)
for (const w of [400, 700]) {
  const row = Object.entries(out.table[w]).map(([c, v]) => `${c}: ${v}`).join(', ')
  console.log(`ADVANCE_${w} = {${row}}`)
}
await browser.close()
await server.close()
