/**
 * Frames of canvas change playback, from the isolated capture entry
 * (website/capture/canvas-playback.html): the real editor and player playing a
 * change to a kanban board.
 *
 * Runs its own Vite dev server on loopback for the length of the run, so it
 * needs nothing else up. Prints how long each change took to play and fails if
 * the long one ran past the 15 s budget or the short one was stretched.
 *
 * Usage: node scripts/capture-canvas-playback.mjs [out-dir] [chrome]
 *   chrome  use the installed Chrome instead of Playwright's Chromium
 */
import { mkdirSync } from 'node:fs'
import { createServer } from 'vite'
import { chromium } from 'playwright'

const OUT = process.argv[2] || '../temp-screenshots/canvas-playback'
const channel = process.argv[3] === 'chrome' ? 'chrome' : undefined
mkdirSync(OUT, { recursive: true })

const server = await createServer({ server: { host: '127.0.0.1', port: 0, strictPort: false }, logLevel: 'error' })
await server.listen()
const base = server.resolvedUrls.local[0].replace(/\/$/, '')
const browser = await chromium.launch(channel ? { channel } : {})
let failures = 0

async function run(from, label, frames) {
  const page = await browser.newPage({ viewport: { width: 1400, height: 860 } })
  const errors = []
  page.on('pageerror', e => errors.push(String(e)))
  await page.goto(`${base}/capture/canvas-playback.html?from=${from}`, { waitUntil: 'networkidle' })
  await page.waitForSelector('[data-testid="canvas-editor"]')
  const t0 = Date.now()
  const started = await page.evaluate(() => window.__play())
  if (!started) { console.log(`${label}: did not start`); failures++ }
  for (const at of frames) {
    await page.waitForTimeout(at - (Date.now() - t0))
    await page.screenshot({ path: `${OUT}/${label}-${String(at).padStart(5, '0')}ms.png` })
  }
  await page.waitForFunction(() => !window.__state().playing, null, { timeout: 30000, polling: 50 })
  const took = (Date.now() - t0) / 1000
  await page.waitForTimeout(300)
  await page.screenshot({ path: `${OUT}/${label}-end.png` })
  const shapes = await page.locator('[data-testid="canvas-shape"]').count()
  console.log(`${label}: played in ${took.toFixed(1)} s, ${shapes} shapes on the board, errors: ${JSON.stringify(errors)}`)
  if (errors.length) failures++
  await page.close()
  return took
}

// The thinking cursor over a full board, before any change arrives: still, with its status.
{
  const page = await browser.newPage({ viewport: { width: 1400, height: 860 } })
  await page.goto(`${base}/capture/canvas-playback.html?from=board&think=1`, { waitUntil: 'networkidle' })
  await page.waitForSelector('[data-testid="canvas-editor"]')
  await page.waitForSelector('[data-testid="canvas-playback-thinking"]')
  const at = []
  for (let i = 0; i < 3; i++) {
    await page.waitForTimeout(600)
    const box = await page.locator('[data-testid="canvas-playback-cursor"]').boundingBox()
    at.push(box && `${Math.round(box.x)},${Math.round(box.y)}`)
  }
  await page.screenshot({ path: `${OUT}/thinking.png` })
  const still = at.every(p => p && p === at[0])
  console.log(`thinking: cursor ${still ? 'still' : 'moving'} at ${at[0]}`)
  if (!still) { console.log('the thinking cursor should stay put'); failures++ }
  await page.close()
}

const build = await run('empty', 'build', [1500, 5000, 9000])
if (build > 15.3) { console.log('build ran past the 15 s budget'); failures++ }
const short = await run('board', 'short', [900])
if (short > 4) { console.log('the two-move change was stretched'); failures++ }

// Three calls landing 0 s, 5 s and 11 s in, as a conductor's did: each plays when
// it lands, one arriving mid-play queues behind it, and the board ends complete,
// soon after the last one lands.
{
  const page = await browser.newPage({ viewport: { width: 1400, height: 860 } })
  const errors = []
  page.on('pageerror', e => errors.push(String(e)))
  await page.goto(`${base}/capture/canvas-playback.html`, { waitUntil: 'networkidle' })
  await page.waitForSelector('[data-testid="canvas-editor"]')
  const t0 = Date.now()
  await page.evaluate(() => window.__playBatches())
  await page.waitForTimeout(11300)
  await page.waitForFunction(() => !window.__state().playing, null, { timeout: 30000, polling: 50 })
  const took = (Date.now() - t0) / 1000
  const shapes = await page.locator('[data-testid="canvas-shape"]').count()
  await page.screenshot({ path: `${OUT}/batches-end.png` })
  console.log(`batches: last one done ${(took - 11).toFixed(1)} s after it landed, ${shapes} shapes, errors: ${JSON.stringify(errors)}`)
  if (shapes !== 13 || errors.length || took > 16) failures++
  await page.close()
}

await browser.close()
await server.close()
process.exit(failures ? 1 : 0)
