/** Real-browser evidence on the REAL Members page: a Bot's Profile tab has one
 * Credits used row in its own box, and the row pushes a page holding the
 * Credits used and Usage cards; the Goals tab no longer carries them (#46014).
 *
 * Mounts through capture/members-page.html with ?route=/members?member=Radar;
 * the API is route-intercepted, gateway-free. Serves the dev build itself
 * (vite in-process, loopback, ephemeral port).
 *
 * Frames per theme (dark, light), full viewport:
 *   profile-spend-row-<theme>.png    the Profile tab, with the row
 *   profile-spend-page-<theme>.png   the page the row pushes
 *   profile-spend-goals-<theme>.png  the Goals tab
 *   profile-spend-error-<theme>.png  the page when the goals read fails
 *
 * Usage (in website/):
 *   node scripts/capture-46014-profile-spend.mjs <out-dir>
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { routeRadarDm, openRadarDm, makeCheck } from './lib/radar-dm-fixture.mjs'

const OUT = resolve(process.argv[2] || '../temp-screenshots/profile-spend')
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
const state = { failures: 0 }
const check = makeCheck(state)

const NOW = Math.floor(Date.now() / 1000)
const GOALS = {
  slug: 'radar', member: 'Radar',
  goals: [{ id: 'g00000001', number: 1, text: 'Keep CI green and the issue queue triaged', created_at: NOW, updated_at: NOW, updated_by: 'user' }],
  key_results: [{ id: 'k00000001', text: 'Nightly runs green', target: '7 of 7', current: '6 of 7', updated_at: NOW - 3600, readings: [], goal_ids: ['g00000001'] }],
  schedules: { time: '09:00', timezone: '', daily: true, weekly: false, weekday: 1, monthly: false, month_day: 1, heartbeat: true, interval: 60, active_from: 0, active_to: 24 },
  reports: [], removed_key_result: null, removed_goal: null,
  limits: { goal_text_max_chars: 2000, key_result_text_max_chars: 200, key_result_value_max_chars: 40, key_result_reading_max_chars: 120 },
  spend: { status: 'reported', credits: 42.37, partial: false },
}
const USAGE = (days) => ({ slug: 'radar', member: 'Radar', days, usage: { status: 'reported', partial: false, credits: days === 1 ? 6.12 : days === 30 ? 181.4 : 58.9, cost: null, model_calls: 214, input_tokens: 1_204_000, output_tokens: 88_400 } })
const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })

for (const theme of ['dark', 'light']) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 })
  const page = await ctx.newPage()
  // A cold dev server optimises its dependencies on the first load.
  page.setDefaultTimeout(180_000)
  const errors = []; page.on('pageerror', e => errors.push(String(e)))
  await routeRadarDm(page)
  // Registered after the fixture's catch-all, so these answer first.
  await page.route(u => /^\/api\/members\/[^/]+\/(goals|usage)$/.test(new URL(u).pathname), route => {
    const url = new URL(route.request().url())
    if (url.pathname.endsWith('/usage')) return route.fulfill(json(USAGE(Number(url.searchParams.get('days') || 7))))
    return route.fulfill(json(GOALS))
  })
  await openRadarDm(page, BASE, theme)
  await page.getByTestId('member-identity-pill').click()
  const card = page.getByTestId('crew-profile-panel')
  await card.waitFor()
  await card.getByRole('tab', { name: 'Profile' }).click()
  const row = page.getByTestId('crew-profile-spend')
  await row.getByText('42.4 credits').waitFor()
  await page.waitForTimeout(400) // flake-ok: capture script, lets the card's fade settle before the frame
  check(`[${theme}] the row reads the credits`, (await row.textContent()).includes('42.4 credits'))
  check(`[${theme}] no spend cards on the Profile tab itself`, (await page.getByTestId('crew-profile-pane-profile').getByTestId('crew-goals-spend').count()) === 0)
  await page.screenshot({ path: resolve(OUT, `profile-spend-row-${theme}.png`) })

  await row.click()
  const pushed = page.getByTestId('crew-profile-page-spend')
  await pushed.getByTestId('crew-goals-usage-figures').waitFor()
  await page.waitForTimeout(400) // flake-ok: capture script, lets the push slide end before the frame
  check(`[${theme}] the page has Credits used and Usage`, (await pushed.getByTestId('crew-goals-spend').count()) === 1 && (await pushed.getByTestId('crew-goals-usage').count()) === 1)
  await page.screenshot({ path: resolve(OUT, `profile-spend-page-${theme}.png`) })

  await page.getByTestId('crew-profile-back').click()
  await card.getByRole('tab', { name: 'Goals' }).click()
  await page.getByTestId('crew-goals-key-results').waitFor()
  await page.waitForTimeout(400) // flake-ok: capture script, lets the tab switch settle before the frame
  check(`[${theme}] no spend cards on the Goals tab`, (await page.getByTestId('crew-profile-pane-goals').getByTestId('crew-goals-spend').count()) === 0)
  check(`[${theme}] no page errors`, errors.length === 0)
  if (errors.length) console.log(errors.join('\n'))
  await page.screenshot({ path: resolve(OUT, `profile-spend-goals-${theme}.png`) })
  await ctx.close()

  // The spend page when the goals read fails: the notice in the Credits used
  // card's place, Usage still read on its own.
  const failCtx = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 })
  const failPage = await failCtx.newPage()
  failPage.setDefaultTimeout(180_000)
  await routeRadarDm(failPage)
  await failPage.route(u => /^\/api\/members\/[^/]+\/(goals|usage)$/.test(new URL(u).pathname), route => {
    const url = new URL(route.request().url())
    if (url.pathname.endsWith('/usage')) return route.fulfill(json(USAGE(Number(url.searchParams.get('days') || 7))))
    return route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: 'internal' }) })
  })
  await openRadarDm(failPage, BASE, theme)
  await failPage.getByTestId('member-identity-pill').click()
  const failCard = failPage.getByTestId('crew-profile-panel')
  await failCard.waitFor()
  await failCard.getByRole('tab', { name: 'Profile' }).click()
  await failPage.getByTestId('crew-profile-spend').click()
  const failPushed = failPage.getByTestId('crew-profile-page-spend')
  await failPushed.getByTestId('crew-spend-error').waitFor()
  await failPushed.getByTestId('crew-goals-usage-figures').waitFor()
  await failPage.waitForTimeout(400) // flake-ok: capture script, lets the push slide end before the frame
  check(`[${theme}] a failed read shows the notice and Usage`, (await failPushed.getByTestId('crew-goals-spend').count()) === 0)
  await failPage.screenshot({ path: resolve(OUT, `profile-spend-error-${theme}.png`) })
  await failCtx.close()
}
await browser.close()
await server.close()
if (state.failures) { console.error(`${state.failures} check(s) failed`); process.exit(1) }
console.log(`wrote ${OUT}`)
