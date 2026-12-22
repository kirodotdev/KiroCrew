/**
 * Screenshot harness: the tool approval, question and elicitation cards an
 * offline remote crew pane holds (OfflineInert), in light and dark, and at
 * 390 px. Checks that every card reads "Answer when back online".
 *
 * Gateway-free: an in-process vite dev server serves the build-excluded capture
 * entry (capture/offline-held-cards.html) inside an iframe, because only an
 * embedded pane reads offline. Every /api/ read gets an empty answer.
 *
 * Usage: node scripts/capture-offline-held-cards.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { createServer } from 'vite'
import { chromiumExecutable } from './lib/chromium-executable.mjs'

const OUT = process.argv[2] || 'temp-screenshots/offline-held-cards'
mkdirSync(OUT, { recursive: true })

const vite = await createServer({
  configFile: new URL('../vite.config.ts', import.meta.url).pathname,
  server: { port: 0, host: '127.0.0.1' },
  logLevel: 'error',
})
await vite.listen()
const BASE = `http://127.0.0.1:${vite.httpServer.address().port}`
const browser = await chromium.launch({ executablePath: chromiumExecutable() })

let failed = false
try {
  for (const [theme, width] of [['light', 640], ['dark', 640], ['dark', 390]]) {
    const context = await browser.newContext({ deviceScaleFactor: 1, viewport: { width, height: 1000 } })
    const page = await context.newPage()
    page.on('pageerror', e => { console.log(`FAIL pageerror: ${e.message}`); failed = true })
    await page.route(`${BASE}/api/**`, route => route.fulfill({ json: {} }))
    await page.goto(`${BASE}/capture/offline-held-cards.html?theme=${theme}`, { waitUntil: 'domcontentloaded' })
    // Re-open the entry inside a frame, so it reads as an embedded pane.
    await page.evaluate(src => {
      document.documentElement.innerHTML = '<body style="margin:0"></body>'
      const f = document.createElement('iframe')
      f.src = src
      f.style.cssText = 'border:0;width:100vw;height:100vh;display:block'
      document.body.appendChild(f)
    }, `${BASE}/capture/offline-held-cards.html?theme=${theme}`)
    const frame = await (await page.waitForSelector('iframe')).contentFrame()
    await frame.waitForSelector('[data-offline-inert]', { timeout: 30_000 })
    await frame.evaluate(() => document.fonts.ready)
    await page.waitForTimeout(800)
    const held = await frame.evaluate(() => document.querySelectorAll('[data-offline-inert]').length)
    const lines = await frame.evaluate(() => (document.body.innerText.match(/Answer when back online/g) || []).length)
    console.log(`${theme} ${width}px: ${held} held regions, ${lines} "Answer when back online" lines`)
    if (held < 3 || lines < 3) failed = true
    await frame.locator('[data-capture-root]').screenshot({ path: `${OUT}/${theme}-${width}.png` })
    console.log(`wrote ${OUT}/${theme}-${width}.png`)
    await context.close()
  }
} finally {
  await browser.close()
  await vite.close()
}
process.exit(failed ? 1 : 0)
