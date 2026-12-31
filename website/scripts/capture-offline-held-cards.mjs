/**
 * Screenshot harness for an offline remote crew pane, in light and dark, and
 * at 390 px:
 *   - cards: the tool approval, question and elicitation cards held
 *     (OfflineInert), each reading "Answer when back online";
 *   - composer: the idle composer with "Offline – showing what's loaded" (no
 *     connection banner), and the busy composer with Stop, steer and queue
 *     held (OfflineHold).
 *
 * Gateway-free: an in-process vite dev server serves the build-excluded capture
 * entries (capture/offline-held-cards.html, capture/offline-composer-states.html)
 * inside an iframe, because only an embedded pane reads offline. List reads get
 * an empty list, every other /api/ read an empty object.
 *
 * Usage: node scripts/capture-offline-held-cards.mjs [outDir]
 *   writes <outDir>/cards-<theme>-<width>.png and composer-<theme>-<width>.png
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import { chromiumExecutable } from './lib/chromium-executable.mjs'

const OUT = process.argv[2] || 'temp-screenshots/offline-held-cards'
mkdirSync(OUT, { recursive: true })

const PAGES = {
  cards: {
    entry: 'offline-held-cards',
    ready: '[data-offline-inert]',
    check: () => {
      const held = document.querySelectorAll('[data-offline-inert]').length
      const lines = (document.body.innerText.match(/Answer when back online/g) || []).length
      return { ok: held >= 3 && lines >= 3, note: `${held} held regions, ${lines} "Answer when back online" lines` }
    },
  },
  composer: {
    entry: 'offline-composer-states',
    ready: '[data-testid="capture-busy"] [data-offline-inert]',
    check: () => {
      const strip = /Offline – showing what's loaded/.test(document.body.innerText)
      const held = document.querySelectorAll('[data-testid="capture-busy"] [data-offline-inert]').length
      return { ok: strip && held >= 1, note: `no-banner strip ${strip}, held busy controls ${held}` }
    },
  },
}

const vite = await createServer({
  configFile: fileURLToPath(new URL('../vite.config.ts', import.meta.url)),
  server: { port: 0, host: '127.0.0.1' },
  logLevel: 'error',
})
await vite.listen()
const BASE = `http://127.0.0.1:${vite.httpServer.address().port}`
const browser = await chromium.launch({ executablePath: chromiumExecutable() })

let failed = false
try {
  for (const [name, spec] of Object.entries(PAGES)) {
    for (const [theme, width] of [['light', 640], ['dark', 640], ['dark', 390]]) {
      const context = await browser.newContext({ deviceScaleFactor: 1, viewport: { width, height: 1000 } })
      const page = await context.newPage()
      page.on('pageerror', e => { console.log(`FAIL pageerror: ${e.message}`); failed = true })
      await page.route(`${BASE}/api/**`, route => route.fulfill({ json: /commands|agents|models|skills|projects|prompts/.test(route.request().url()) ? [] : {} }))
      const src = `${BASE}/capture/${spec.entry}.html?theme=${theme}`
      await page.goto(src, { waitUntil: 'domcontentloaded' })
      // Re-open the entry inside a frame, so it reads as an embedded pane.
      await page.evaluate(url => {
        document.documentElement.innerHTML = '<body style="margin:0"></body>'
        const f = document.createElement('iframe')
        f.src = url
        f.style.cssText = 'border:0;width:100vw;height:100vh;display:block'
        document.body.appendChild(f)
      }, src)
      const frame = await (await page.waitForSelector('iframe')).contentFrame()
      await frame.waitForSelector(spec.ready, { timeout: 30_000 })
      await frame.evaluate(() => document.fonts.ready)
      await page.waitForTimeout(800)
      const { ok, note } = await frame.evaluate(spec.check)
      console.log(`${name} ${theme} ${width}px: ${note}`)
      if (!ok) failed = true
      await frame.locator('[data-capture-root]').screenshot({ path: `${OUT}/${name}-${theme}-${width}.png` })
      await context.close()
    }
  }
} finally {
  await browser.close()
  await vite.close()
}
process.exit(failed ? 1 : 0)
