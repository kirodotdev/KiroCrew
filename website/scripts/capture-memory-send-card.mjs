/**
 * Screenshots of the `memory.send` card and the receiving bot's notice, from
 * `capture/memory-send-card.html`: desktop (720) and phone (360), dark and light,
 * en and zh-CN. Serves the dev build itself (vite in-process, loopback, ephemeral port).
 *
 *   node scripts/capture-memory-send-card.mjs <out-dir>
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'

const OUT = resolve(process.argv[2] || '../temp-screenshots/memory-send-card')
mkdirSync(OUT, { recursive: true })
const server = await createServer({
  configFile: './vite.config.ts',
  server: { host: '127.0.0.1', port: 0, strictPort: false },
  logLevel: 'warn',
})
await server.listen()
const BASE = server.resolvedUrls?.local?.[0]?.replace(/\/$/, '')
const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv })
let failures = 0
for (const lang of ['en', 'zh-CN']) {
  for (const theme of ['dark', 'light']) {
    for (const [device, width] of [['desktop', 720], ['phone', 360]]) {
      const ctx = await browser.newContext({ viewport: { width: width + 32, height: 900 }, deviceScaleFactor: 2 })
      const page = await ctx.newPage()
      const errors = []
      page.on('pageerror', e => errors.push(String(e)))
      for (const scene of ['all', 'unticked', 'applied', 'refused', 'notice']) {
        await page.goto(`${BASE}/capture/memory-send-card.html?scene=${scene}&theme=${theme}&width=${width}&lang=${lang}`, { waitUntil: 'networkidle' })
        await page.waitForSelector('[data-capture-root] > *', { timeout: 60000 })
        if (scene === 'refused') {
          // The press itself: its Start answers with the refusal a real stale Send got.
          await page.locator('[data-capture-root] button').last().click()
          await page.waitForSelector('[data-testid="change-card-error"]', { timeout: 30000 })
        }
        await page.waitForTimeout(400)
        const file = `${OUT}/${scene}-${device}-${theme}-${lang}.png`
        await page.locator('[data-capture-root]').screenshot({ path: file })
        console.log(file)
        if (scene === 'applied') {
          // Details opens onto the rows sent and what the copy did.
          await page.getByTestId('change-card-details').click()
          await page.waitForSelector('[data-testid="change-card-send-outcome"]', { timeout: 30000 })
          const open = `${OUT}/applied-details-${device}-${theme}-${lang}.png`
          await page.locator('[data-capture-root]').screenshot({ path: open })
          console.log(open)
        }
      }
      // The failures Details can show, each with its close control.
      for (const outcome of ['failed', 'stopped', 'deleted', 'undo', 'unread']) {
        await page.goto(`${BASE}/capture/memory-send-card.html?scene=applied&outcome=${outcome}&theme=${theme}&width=${width}&lang=${lang}`, { waitUntil: 'networkidle' })
        await page.waitForSelector('[data-capture-root] > *', { timeout: 60000 })
        await page.getByTestId('change-card-details').click()
        const notice = { failed: 'change-card-send-failed', stopped: 'change-card-send-stopped', deleted: 'change-card-send-stopped', undo: 'change-card-send-undo-stopped', unread: 'change-card-send-read-error' }[outcome]
        await page.waitForSelector(`[data-testid="${notice}"]`, { timeout: 30000 })
        await page.waitForTimeout(300)
        const file = `${OUT}/details-${outcome}-${device}-${theme}-${lang}.png`
        await page.locator('[data-capture-root]').screenshot({ path: file })
        console.log(file)
      }
      // A 37-row card, paged five at a time: page 1, then a middle page (4 of 8),
      // pending and under the applied card's Details.
      for (const scene of ['all', 'applied']) {
        await page.goto(`${BASE}/capture/memory-send-card.html?scene=${scene}&theme=${theme}&width=${width}&lang=${lang}&rows=37`, { waitUntil: 'networkidle' })
        await page.waitForSelector('[data-capture-root] > *', { timeout: 60000 })
        if (scene === 'applied') {
          await page.getByTestId('change-card-details').click()
          await page.waitForSelector('[data-testid="change-card-send-outcome"]', { timeout: 30000 })
        }
        for (const [name, presses] of [['page1', 0], ['page4', 3]]) {
          for (let i = 0; i < presses; i++) await page.getByTestId('change-card-memory-next').click()
          const file = `${OUT}/paged-${scene}-${name}-${device}-${theme}-${lang}.png`
          await page.locator('[data-capture-root]').screenshot({ path: file })
          console.log(file)
        }
      }
      if (errors.length) { failures++; console.log('PAGE ERRORS', errors) }
      await ctx.close()
    }
  }
}
await browser.close()
await server.close()
process.exit(failures ? 1 : 0)
