/**
 * Screenshot harness for #44953: a Shared Crew owner known only by this machine's
 * host name reads "Crew owner" on the session list and the message byline, not
 * as an EC2 private DNS name.
 *
 * Gateway-free, like capture-18153: an in-process vite dev server serves the
 * build-excluded entry `capture/owner-machine-name.html`, which mounts the REAL
 * ChatSidebar and MessageByline over the dashboard's own query client seeded with
 * the mode, People and viewer a relay teammate reads. `machine=0` is the mode
 * body main sends (no `owner_label_is_machine`): the BEFORE frame. `machine=1` is
 * this PR's body: the AFTER frame. Each frame is asserted before it is written.
 *
 * Usage: node scripts/capture-44953-owner-machine-name.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { createServer } from 'vite'
import { chromiumExecutable } from './lib/chromium-executable.mjs'
import { stubDashboardApi, logPageProblems, json } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || 'temp-screenshots/44953-owner-machine-name'
mkdirSync(OUT, { recursive: true })
const HOST = 'ip-172-31-97-93.ec2.internal'
// The same principals the capture entry stamps on its rows.
const principal = (id, name, login = '') => ({ id, kind: 'human', display: { name, login, captured_at: null } })
const OWNER = principal('p_' + 'a'.repeat(32), HOST)
const ANN = principal('p_' + 'b'.repeat(32), 'ann@example.com', 'ann@example.com')
const unavailable = state => ({ state })

/** The Shared Crew answers a relay teammate reads; `machine` adds this PR's field. */
const sharedCrew = machine => ({
  '/api/shared-crew/capabilities': {
    schema_version: 1, attribution: 'available', presence: 'available', queueing: 'unavailable',
    containment: 'unavailable', containment_level: 'none', authoritative_directory: 'unavailable',
    membership_link: '', remote_actions: 'unavailable', protocols: [], reasons: {}, shared_crew_preview: true,
  },
  '/api/shared-crew/viewer': ANN,
  '/api/shared-crew/mode': {
    schema_version: 1, mode: 'network', crew_id: 'crew-capture', viewer: ANN, viewer_ids: [ANN.id],
    team_config: { state: 'not_configured', reason: '', capability: '', cause: '' },
    console: { state: 'not_offered', url: '' }, adapters: {}, workload_identity_ref: 'unavailable',
    viewer_via: 'kiro_login', owner_label: HOST, ...(machine ? { owner_label_is_machine: true, owner_ids: [OWNER.id] } : {}),
  },
  '/api/shared-crew/people': {
    schema_version: 1, viewer: ANN, directory: unavailable('unavailable'), observed_since: 0,
    usage_available: false, usage_off: true,
    people: [
      { principal: OWNER, sources: ['observed', 'session_creator'], is_owner: true, provenance: 'local_operator' },
      { principal: ANN, sources: ['observed'], is_viewer: true, provenance: 'kiro_relay' },
    ],
  },
})

let failed = false
const check = (label, ok, detail) => {
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${label}${detail ? ` — ${detail}` : ''}`)
  if (!ok) failed = true
}

const vite = await createServer({
  configFile: new URL('../vite.config.ts', import.meta.url).pathname,
  server: { port: 0 },
  logLevel: 'error',
})
await vite.listen()
const BASE = `http://127.0.0.1:${vite.httpServer.address().port}`
const browser = await chromium.launch({ executablePath: chromiumExecutable() })

try {
  for (const machine of ['0', '1']) {
    for (const theme of ['light', 'dark']) {
      const context = await browser.newContext({ deviceScaleFactor: 2, viewport: { width: 1000, height: 520 } })
      const page = await context.newPage()
      page.on('pageerror', e => { console.log(`FAIL pageerror — ${e.message}`); failed = true })
      await stubDashboardApi(page, {
        theme,
        folders: [],
        extra: async (path, route) => {
          const body = sharedCrew(machine === '1')[path]
          if (body) { await json(route, body); return true }
          if (path.startsWith('/api/')) return false
          await route.continue()
          return true
        },
      })
      logPageProblems(page)
      await page.goto(`${BASE}/capture/owner-machine-name.html?theme=${theme}&machine=${machine}`, { waitUntil: 'domcontentloaded' })
      await page.waitForSelector('[data-capture-ready]', { timeout: 30_000 })
      await page.waitForSelector('[data-testid="session-creator-byline"]', { timeout: 30_000 })
      await page.waitForSelector('[data-testid="message-byline"]', { timeout: 30_000 })
      await page.waitForTimeout(400)
      const creators = await page.locator('[data-testid="session-creator-byline"]').allInnerTexts()
      const byline = await page.locator('[data-testid="message-byline"]').first().innerText()
      if (machine === '1') {
        check(`after/${theme}: byline reads Crew owner`, byline.trim() === 'Crew owner', byline)
        check(`after/${theme}: no creator names the host`, creators.every(t => !t.includes(HOST)), creators.join(' | '))
        check(`after/${theme}: a creator reads Crew owner`, creators.some(t => t.includes('Crew owner')), creators.join(' | '))
      } else {
        check(`before/${theme}: byline names the host`, byline.includes(HOST), byline)
      }
      const file = `${OUT}/${machine === '1' ? 'after' : 'before'}-${theme}.png`
      await page.screenshot({ path: file })
      console.log(`wrote ${file}`)
      await context.close()
    }
  }
} finally {
  await browser.close()
  await vite.close()
}
console.log(failed ? 'RESULT: FAIL' : 'RESULT: ok')
process.exit(failed ? 1 : 0)
