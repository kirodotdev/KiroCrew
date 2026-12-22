/**
 * Screenshot harness: two offline composer states of a remote crew pane, in
 * light and dark, and at 390 px: the idle composer with "Offline – showing
 * what's loaded" (no connection banner), and the busy composer with Stop,
 * steer and queue held (OfflineHold). Checks both states render.
 *
 * Gateway-free: an in-process vite dev server serves the build-excluded capture
 * entry (capture/offline-composer-states.html) inside an iframe, because only an
 * embedded pane reads offline. Every /api/ read gets an empty answer.
 *
 * Usage: node scripts/capture-offline-composer-states.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { createServer } from 'vite'
import { chromiumExecutable } from './lib/chromium-executable.mjs'

const OUT = process.argv[2] || 'temp-screenshots/offline-composer-states'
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
    // List reads (slash commands, agents, models) get an empty list; the rest an empty object.
    await page.route(`${BASE}/api/**`, route => route.fulfill({ json: /commands|agents|models|skills|projects|prompts/.test(route.request().url()) ? [] : {} }))
    await page.goto(`${BASE}/capture/offline-composer-states.html?theme=${theme}`, { waitUntil: 'domcontentloaded' })
    // Re-open the entry inside a frame, so it reads as an embedded pane.
    await page.evaluate(src => {
      document.documentElement.innerHTML = '<body style="margin:0"></body>'
      const f = document.createElement('iframe')
      f.src = src
      f.style.cssText = 'border:0;width:100vw;height:100vh;display:block'
      document.body.appendChild(f)
    }, `${BASE}/capture/offline-composer-states.html?theme=${theme}`)
    const frame = await (await page.waitForSelector('iframe')).contentFrame()
    await frame.waitForSelector('[data-testid="capture-busy"] [data-offline-inert]', { timeout: 30_000 })
    await frame.evaluate(() => document.fonts.ready)
    await page.waitForTimeout(800)
    const strip = await frame.evaluate(() => /Offline – showing what's loaded/.test(document.body.innerText))
    const held = await frame.evaluate(() => document.querySelectorAll('[data-testid="capture-busy"] [data-offline-inert]').length)
    console.log(`${theme} ${width}px: no-banner strip ${strip}, held busy controls ${held}`)
    if (!strip || held < 1) failed = true
    await frame.locator('[data-capture-root]').screenshot({ path: `${OUT}/${theme}-${width}.png` })
    console.log(`wrote ${OUT}/${theme}-${width}.png`)
    await context.close()
  }
} finally {
  await browser.close()
  await vite.close()
}
process.exit(failed ? 1 : 0)
