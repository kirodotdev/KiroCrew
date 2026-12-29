/** Real-browser evidence on the REAL Members page: a crewmate's chat draws no
 * turn stats line (model, credits, elapsed) under a reply whose turn was
 * stamped with `turn_stats` (#45202).
 *
 * Mounts through capture/members-page.html with ?route=/members?member=Radar;
 * the API is route-intercepted, gateway-free. Serves the dev build itself
 * (vite in-process, loopback, ephemeral port).
 *
 * Frames per theme (dark, light), full viewport:
 *   crewmate-turn-stats-<theme>.png
 *
 * Usage (in website/):
 *   node scripts/capture-45202-crewmate-turn-stats.mjs <out-dir> [--expect-stats]
 * `--expect-stats` runs the checks the other way round, for a "before" frame
 * taken on a tree that still draws the line.
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { THREAD, routeRadarDm, openRadarDm, makeCheck } from './lib/radar-dm-fixture.mjs'

const OUT = resolve(process.argv[2] || '../temp-screenshots/crewmate-turn-stats')
const EXPECT_STATS = process.argv.includes('--expect-stats')
mkdirSync(OUT, { recursive: true })
const server = await createServer({
  configFile: './vite.config.ts',
  server: { host: '127.0.0.1', port: 5198, strictPort: false },
  logLevel: 'warn',
})
await server.listen()
const BASE = server.resolvedUrls?.local?.[0]?.replace(/\/$/, '') || `http://127.0.0.1:${server.config.server.port}`
const { LD_LIBRARY_PATH: _mise, ...browserEnv } = process.env
const browser = await chromium.launch({ env: browserEnv })
const state = { failures: 0 }
const check = makeCheck(state)

/** Every reply is the last row of a stamped turn, as the runner leaves them. */
const STAMPED_THREAD = THREAD.map(row =>
  row.role === 'assistant'
    ? { ...row, meta: { ...row.meta, turn_stats: { elapsed_ms: 59_000, credits: 1.98, model: 'some-model' } } }
    : row,
)

for (const theme of ['dark', 'light']) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 720 }, deviceScaleFactor: 2 })
  const page = await ctx.newPage()
  const errors = []; page.on('pageerror', e => errors.push(String(e)))
  await routeRadarDm(page, { thread: STAMPED_THREAD })
  await openRadarDm(page, BASE, theme)
  await page.getByText('it no longer mints an owner token').waitFor()

  const stats = await page.locator('[data-testid="turn-stats"]').count()
  check(`[${theme}] turn stats lines drawn: ${stats}`, EXPECT_STATS ? stats > 0 : stats === 0)
  check(`[${theme}] the crewmate's reply still draws`, (await page.getByText('it no longer mints an owner token').count()) === 1)
  check(`[${theme}] no page errors`, errors.length === 0)
  if (errors.length) console.log(errors.join('\n'))

  await page.screenshot({ path: resolve(OUT, `crewmate-turn-stats-${theme}.png`) })
  await ctx.close()
}
await browser.close()
await server.close()
if (state.failures) { console.error(`${state.failures} check(s) failed`); process.exit(1) }
console.log(`wrote ${OUT}`)
