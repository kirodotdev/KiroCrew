/**
 * Evidence for #46959: a card that sits on a bigger shape, or inside a section,
 * keeps its connect dots while the pointer reaches for one, and an arrow can be
 * started from them.
 *
 * Drives the isolated entry website/capture/canvas-connect-dots.html (the real
 * CanvasEditor, real layout, real pointer events). Two scenes:
 *  - rect: Queue and Worker sit on a big Platform rectangle; reach Queue's RIGHT dot.
 *  - section: they sit in a Platform section, Queue at its top; reach Queue's TOP
 *    dot, across the section's title tab.
 * The pointer moves off the card in small steps, as a hand does, so it crosses
 * the 8px gap between the card's edge and the dot (14px out), where only the
 * shape below is under it. Then it presses the dot and drags to Worker.
 * Prints who owns the dots and how many connectors were made; exits 1 when the
 * result differs from the expected one (pass = the fix, fail = main before it),
 * so a "before" run that silently did not reproduce is caught.
 *
 * Usage:
 *   npx vite --host 127.0.0.1 --port 6813 --strictPort   # in another shell
 *   node scripts/capture-canvas-connect-dots.mjs http://127.0.0.1:6813 ../temp-screenshots/canvas-connect-dots after pass [--video]
 */
import { chromium } from 'playwright'
import { mkdirSync, renameSync } from 'node:fs'

const BASE = process.argv[2] || 'http://127.0.0.1:6813'
const OUT = process.argv[3] || '../temp-screenshots/canvas-connect-dots'
const PREFIX = process.argv[4] || 'after'
const EXPECT = process.argv[5] || 'pass'
const VIDEO = process.argv.includes('--video')
mkdirSync(OUT, { recursive: true })

// mise's node injects LD_LIBRARY_PATH at its own libstdc++; scrub it for the browser.
const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv })
let ok = true
const VIEW = { width: 900, height: 420 }
// Dot order in the editor: top, right, bottom, left. The step is the way off the edge.
const SIDE = { rect: { dot: 1, dx: 1, dy: 0 }, section: { dot: 0, dx: 0, dy: -1 } }

for (const under of ['rect', 'section']) {
  for (const theme of ['dark', 'light']) {
    const record = VIDEO && theme === 'dark'
    const context = await browser.newContext({ viewport: VIEW, deviceScaleFactor: 2, ...(record ? { recordVideo: { dir: OUT, size: VIEW } } : {}) })
    const page = await context.newPage()
    await page.goto(`${BASE}/capture/canvas-connect-dots.html?theme=${theme}&under=${under}`, { waitUntil: 'networkidle' })
    await page.waitForSelector('[data-testid="canvas-editor"]')
    const box = async (text) => (await page.getByText(text, { exact: true }).first().boundingBox())
    const q = await box('Queue')
    const w = await box('Worker')
    const { dot: n, dx, dy } = SIDE[under]
    // Hover the card first; the chosen dot, 14px past the card's edge, gives that edge.
    await page.mouse.move(q.x + 20, q.y + 40, { steps: 8 })
    const d = await page.getByTestId('connect-dot').nth(n).boundingBox()
    const dotX = d.x + d.width / 2
    const dotY = d.y + d.height / 2
    const edge = (k) => ({ x: dotX - dx * (14 - k), y: dotY - dy * (14 - k) })
    await page.mouse.move(edge(-60).x, edge(-60).y, { steps: 10 })
    await page.mouse.move(edge(4).x, edge(4).y, { steps: 16 })
    await page.mouse.move(edge(14).x, edge(14).y, { steps: 5 })
    if (record) await page.waitForTimeout(600)
    // The dots must still belong to Queue, not to the shape under the pointer.
    const owners = await page.getByTestId('connect-dot').evaluateAll(els => els.map(e => e.getAttribute('data-connect')))
    const dots = owners.filter(o => o === 'queue').length
    await page.screenshot({ path: `${OUT}/${PREFIX}-${under}-${theme}-1-at-dot.png` })
    const stayed = dots === 4
    let connected = 0
    if (stayed) {
      await page.mouse.down()
      await page.mouse.move(w.x + 40, w.y + 50, { steps: 20 })
      await page.screenshot({ path: `${OUT}/${PREFIX}-${under}-${theme}-2-dragging.png` })
      await page.mouse.up()
      connected = await page.getByTestId('canvas-connector').count()
      await page.mouse.move(VIEW.width - 20, VIEW.height - 120, { steps: 8 })
      await page.screenshot({ path: `${OUT}/${PREFIX}-${under}-${theme}-3-connected.png` })
    }
    if (record) await page.waitForTimeout(800)
    console.log(`${under} ${theme}: dot owners at Queue's dot = ${[...new Set(owners)].join(',') || 'none'} (${dots} Queue dots), connectors made = ${connected}`)
    if ((stayed && connected === 1) !== (EXPECT === 'pass')) ok = false
    const video = page.video()
    await context.close()
    if (video) renameSync(await video.path(), `${OUT}/${PREFIX}-${under}.webm`)
  }
}
await browser.close()
if (!ok) { console.error(`result differs from the expected ${EXPECT}`); process.exit(1) }
