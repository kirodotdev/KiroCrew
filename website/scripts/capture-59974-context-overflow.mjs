/** Stills of the two oversized-chat notices, drawn by the real transcript code
 * on capture/context-overflow-notice.html (rows fabricated, no gateway).
 *
 * Frames: context-overflow-<desktop|phone>-<dark|light>.png
 *
 * Usage (in website/):
 *   node scripts/capture-59974-context-overflow.mjs <outDir>
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'

const OUT = resolve(process.argv[2] || '../temp-screenshots/59974')
mkdirSync(OUT, { recursive: true })
const server = await createServer({
  configFile: './vite.config.ts',
  server: { host: '127.0.0.1', port: 5199, strictPort: false },
  logLevel: 'warn',
})
await server.listen()
const BASE = server.resolvedUrls?.local?.[0]?.replace(/\/$/, '') || `http://127.0.0.1:${server.config.server.port}`
const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv })
let failures = 0
const check = (label, ok) => {
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${label}`)
  if (!ok) failures++
}
const DEVICES = {
  desktop: { viewport: { width: 800, height: 900 }, deviceScaleFactor: 2, width: 760 },
  phone: { viewport: { width: 390, height: 844 }, deviceScaleFactor: 3, isMobile: true, hasTouch: true, width: 390 },
}
for (const [device, { width, ...opts }] of Object.entries(DEVICES)) {
  for (const theme of ['dark', 'light']) {
    const ctx = await browser.newContext({ ...opts, colorScheme: theme })
    const page = await ctx.newPage()
    const errors = []
    page.on('pageerror', e => errors.push(String(e)))
    await page.goto(`${BASE}/capture/context-overflow-notice.html?theme=${theme}&width=${width}`, { waitUntil: 'networkidle' })
    await page.waitForSelector('[data-capture-root] [data-scene="cancelled"]', { timeout: 60000 })
    await page.waitForTimeout(500)
    const text = (await page.locator('[data-capture-root]').innerText()).replace(/\s+/g, ' ')
    check(`[${device} ${theme}] removing-images line`, text.includes('This chat got too big to send. Removing its images and continuing automatically…'))
    check(`[${device} ${theme}] compacting line`, text.includes('This chat got too big to send. Compacting it and continuing automatically…'))
    check(`[${device} ${theme}] cancelled line`, text.includes('Making this chat smaller was cancelled. Nothing was run.'))
    check(`[${device} ${theme}] no page errors`, errors.length === 0)
    if (errors.length) console.log(errors.join('\n'))
    await page.locator('[data-capture-root]').screenshot({ path: resolve(OUT, `context-overflow-${device}-${theme}.png`) })
    await ctx.close()
  }
}
await browser.close()
await server.close()
if (failures) {
  console.error(`${failures} check(s) failed`)
  process.exit(1)
}
console.log(`wrote ${OUT}`)
