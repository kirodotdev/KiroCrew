/** Real-browser evidence on the REAL Members page (#61294): in a Bot's chat on
 * a Shared Crew, the queued line and Start now sit under the send the waiting
 * turn runs on (`admission_row_mid`), and are gone once the turn starts.
 * Mounts capture/members-page.html?route=/members?member=Radar, gateway-free,
 * with vite in-process on loopback.
 *
 * Frames per theme (dark, light): queued-<theme>.png, started-<theme>.png.
 * Usage (in website/): node scripts/capture-bot-chat-queued-start-now.mjs [out-dir]
 */
import { chromium } from 'playwright'
import { createServer } from 'vite'
import { mkdirSync } from 'node:fs'
import { resolve } from 'node:path'
import { THREAD, routeRadarDm, openRadarDm, makeCheck } from './lib/radar-dm-fixture.mjs'

const OUT = resolve(process.argv[2] || '../temp-screenshots/bot-chat-queued-start-now')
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

const WAITING = 'Rerun shard 1 and tell me if it flakes again.'
const WAIT_THREAD = [...THREAD, { role: 'user', content: WAITING, ts: '2026-10-05T08:30:00Z', meta: { mid: 'm-wait' } }]
const CAPABILITIES = {
  schema_version: 1, attribution: 'unavailable', presence: 'unavailable', queueing: 'available',
  containment: 'unavailable', containment_level: 'none', authoritative_directory: 'unavailable',
  membership_link: '', remote_actions: 'unavailable', protocols: [], reasons: {},
}
const CAPACITY = {
  schema_version: 1,
  principal: { active: 0, queued: 1, active_limit: 2, queue_limit: 3 },
  crew: { active: 4, queued: 1, active_limit: 4, queue_limit: 4 },
  enforcement: 'hard', limiting_scope: 'crew', reason: null, retry_after_seconds: 5,
  queue_expiry_seconds: 600, run_deadline_seconds: null,
}
const json = (body) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })

/** The Shared Crew reads the queued line makes, over the Radar DM's routes. */
async function routeSharedCrew(page, scene) {
  await page.route(u => /^\/api\/(shared-crew\/|auth\/me$|members\/[^/]+\/dashboard\/refresh$)/.test(new URL(u).pathname), route => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/auth/me') return route.fulfill(json({ owner_ok: true }))
    // The owner's view also mounts the crewmate's dashboard refresh bar.
    if (path.endsWith('/dashboard/refresh')) return route.fulfill(json({ sources: [] }))
    if (path === '/api/shared-crew/capabilities') return route.fulfill(json(CAPABILITIES))
    if (path === '/api/shared-crew/capacity') return route.fulfill(json(CAPACITY))
    if (path.startsWith('/api/shared-crew/work')) {
      const queued = scene.step === 'queued'
      return route.fulfill(json({ items: [{
        work_id: 'w-wait', session_key: 'member-radar', operation: 'chat_turn', state: queued ? 'queued' : 'running', revision: 3,
        accepted_at: 1, expires_at: 2, deadline_at: null, reason: queued ? 'crew_active_limit' : null,
      }] }))
    }
    return route.fulfill(json({}))
  })
}

/** Index of the last user row before the queued line, or -1 with no line. */
const lineRow = page => page.evaluate(() => {
  const line = document.querySelector('[data-testid="queued-send"]')
  if (!line) return -1
  const users = [...document.querySelectorAll('[data-role="user"]')]
  let at = -1
  users.forEach((u, i) => { if (u.contains(line) || (u.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING)) at = i })
  return at
})

for (const theme of ['dark', 'light']) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 720 }, deviceScaleFactor: 2 })
  const page = await ctx.newPage()
  const errors = []; page.on('pageerror', e => errors.push(String(e)))
  const scene = { step: 'queued' }
  await routeRadarDm(page, { thread: WAIT_THREAD })
  await routeSharedCrew(page, scene)
  await openRadarDm(page, BASE, theme)
  await page.getByText(WAITING).waitFor()
  const users = await page.locator('[data-role="user"]').count()
  // The side panel's Sessions tab: the Dashboard tab has no page in this harness.
  await page.getByRole('tab', { name: 'Sessions' }).click()
  await page.waitForTimeout(400)

  const fire = (kind) => page.evaluate(k => window.dispatchEvent(new CustomEvent('capture:frame', {
    detail: { kind: k, slot: 'member-radar', workId: 'w-wait', rowMid: 'm-wait' },
  })), kind)

  await fire('admission')
  await page.locator('[data-testid="queued-send"]').first().waitFor({ timeout: 10000 }).catch(() => {})
  await page.waitForTimeout(600)
  check(`[${theme}] queued: one queued line`, (await page.locator('[data-testid="queued-send"]').count()) === 1)
  check(`[${theme}] queued: the line follows the waiting send (user row ${users - 1})`, (await lineRow(page)) === users - 1)
  check(`[${theme}] queued: Start now is drawn`, (await page.locator('[data-testid="queued-send"] button', { hasText: 'Start now' }).count()) === 1)
  check(`[${theme}] queued: Cancel is named Cancel`, (await page.locator('[data-testid="queued-send"]').getByRole('button', { name: 'Cancel', exact: true }).count()) === 1)
  check(`[${theme}] queued: the cost is one sentence on the line`, (await page.getByTestId('queued-send-start-now-cost').innerText()).startsWith('Starts this turn, with any messages grouped into it, past the Crew limit;'))
  await page.screenshot({ path: resolve(OUT, `queued-${theme}.png`) })

  scene.step = 'started'
  await fire('admitted')
  await page.waitForTimeout(800)
  check(`[${theme}] started: no queued line`, (await page.locator('[data-testid="queued-send"]').count()) === 0)
  check(`[${theme}] started: no Start now`, (await page.locator('button', { hasText: 'Start now' }).count()) === 0)
  check(`[${theme}] started: the waiting send still draws`, (await page.getByText(WAITING).count()) === 1)
  await page.screenshot({ path: resolve(OUT, `started-${theme}.png`) })

  check(`[${theme}] no page errors`, errors.length === 0)
  if (errors.length) console.log(errors.join('\n'))
  await ctx.close()
}
await browser.close()
await server.close()
if (state.failures) { console.error(`${state.failures} check(s) failed`); process.exit(1) }
console.log(`wrote ${OUT}`)
