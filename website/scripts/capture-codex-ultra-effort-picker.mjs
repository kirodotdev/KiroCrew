/** Real-browser evidence on capture/codex-ultra-effort-picker.html (#63765): the
 * Codex model picker when a model reports an effort level Crew does not name.
 *
 * The page groups a codex-acp `<model>[<effort>]` list with the REAL pair-id
 * grouping and mounts the REAL ModelEffortDropdown. Each frame checks the row
 * count before it is written, so a frame cannot document the wrong state.
 *
 * Serves the dev build itself (vite in-process, loopback, ephemeral port).
 *
 * Frames per theme (dark, light):
 *   codex-ultra-effort-picker-after-<theme>.png    one row per model
 *   codex-ultra-effort-picker-before-<theme>.png   (--before) the ultra pair keeps its own row
 *
 * Usage (in website/):
 *   node scripts/capture-codex-ultra-effort-picker.mjs ../temp-screenshots/codex-ultra [--before]
 * `--before` runs the checks the other way round, for a frame taken on a tree
 * whose hooks/useInteractiveModels.ts still groups only low..max: there the
 * ultra pair keeps its own row, so the picker lists three.
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'

const args = process.argv.slice(2)
const OUT = resolve(args.find(arg => !arg.startsWith('--')) || '../temp-screenshots/codex-ultra-effort-picker')
const BEFORE = args.includes('--before')
const MODE = BEFORE ? 'before' : 'after'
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

for (const theme of ['dark', 'light']) {
  const ctx = await browser.newContext({ viewport: { width: 420, height: 640 }, deviceScaleFactor: 2 })
  const page = await ctx.newPage()
  const errors = []
  page.on('pageerror', e => errors.push(String(e)))
  // Gateway-free: answer every API call the mounted picker makes.
  await page.route(u => new URL(u).pathname.startsWith('/api/'), route => {
    const isList = /commands|skills|agents|sessions|files|history|models/.test(new URL(route.request().url()).pathname)
    return route.fulfill({ status: 200, contentType: 'application/json', body: isList ? '[]' : '{}' })
  })
  await page.goto(`${BASE}/capture/codex-ultra-effort-picker.html?theme=${theme}`, { waitUntil: 'networkidle' })
  await page.waitForSelector('[data-capture-root] [role="dialog"]', { timeout: 60000 })
  await page.waitForTimeout(500)

  const rows = await page.locator('[data-capture-root] [role="listbox"] [role="option"]').count()
  console.log(theme, MODE, JSON.stringify({ rows }))
  check(`[${theme}] ${MODE}: ${BEFORE ? 'astra and its ultra pair are separate rows' : 'one row per model'}`, rows === (BEFORE ? 3 : 2))
  check(`[${theme}] no page errors`, errors.length === 0)
  if (errors.length) console.log(errors.join('\n'))

  if (!failures) await page.locator('[data-capture-root]').screenshot({ path: resolve(OUT, `codex-ultra-effort-picker-${MODE}-${theme}.png`) })
  await ctx.close()
}
await browser.close()
await server.close()
if (failures) {
  console.error(`${failures} check(s) failed`)
  process.exit(1)
}
