/**
 * Screenshot harness for "Bots on your other crews" with crews that cannot be
 * reached (#61357).
 *
 * Runs the REAL built SPA (website/dist) gateway-free (stubDashboardApi): the
 * Bots page with one readable crew, one crew whose roster read failed while its
 * tunnel stays connected, two crews whose tunnel is in the error state, and one
 * that is offline. Each unreachable crew shows one short "Couldn't reach this
 * crew" notice with no raw cause on screen and an "Ask the agent" hand-off.
 *
 * Frames: 01-other-crews-unreachable-<theme>.png
 *
 * Usage: node scripts/capture-61357-other-crews-unreachable.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { serveDist } from './lib/serve-dist.mjs'
import { MEMBERS } from './lib/members-fixtures.mjs'
import { logPageProblems, stubDashboardApi, json } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/61357-other-crews-unreachable'
mkdirSync(OUT, { recursive: true })

const crew = (id, name, state, error = '') => ({
  id, name, ssh_host: id, remote_port: 0, local_port: 0, ttl: '', remote_bin: '',
  connection_method: 'ssh', ssm_target: '', aws_profile: '', aws_region: '', ssm_run_as: '',
  was_connected: true, status: { instance_id: id, state, ...(error ? { error } : {}) },
})
const INSTANCES = {
  active: true,
  warm_set_cap: 0,
  sso: {},
  instances: [
    crew('lab', 'Lab box', 'connected'),
    crew('cloud', 'Cloud box', 'connected'),
    crew('test1', 'Test box 1', 'error', 'ssh: connect to host test1 port 22: Connection refused'),
    crew('test2', 'Test box 2', 'error', 'ssh: Could not resolve hostname test2: Name or service not known'),
    crew('spare', 'Spare box', 'disconnected'),
  ],
}
const BOTS = {
  crews: [
    { id: 'lab', bots: [{ name: 'scout', display_name: 'Scout' }, { name: 'ledger', display_name: '' }], error: '', omitted: 0 },
    { id: 'cloud', bots: [], error: 'capability_unreachable', omitted: 0 },
  ],
}

// No DM thread to open, so the roster (and the section under it) is the page.
const ROSTER = MEMBERS.map(m => ({ ...m, bound: false, slot_key: '', running: false }))

const { srv, base } = await serveDist()
const browser = await chromium.launch()
for (const theme of ['light', 'dark']) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 1 })
  logPageProblems(page)
  await stubDashboardApi(page, {
    theme,
    // The roster column pinned beside the open chat, where the section lives.
    localStorageEntries: { 'mc-members-roster-pinned': '1', 'mc-members-panel-open': '0' },
    extra: async (path, route) => {
      if (path === '/api/instances/bots') { await json(route, BOTS); return true }
      if (path === '/api/instances') { await json(route, INSTANCES); return true }
      if (path === '/api/members' || path === '/v1/crew/owner/bots') { await json(route, { members: ROSTER, default_agent: 'kirocrew' }); return true }
      if (path === '/api/teams') { await json(route, { teams: [] }); return true }
      const thread = path.match(/^\/api\/members\/([^/]+)\/thread$/)
      if (thread) { await json(route, { slot_key: `member-${thread[1]}`, slug: thread[1], member: thread[1], created: false }); return true }
      if (/^\/api\/chat\/slots\/member-[^/]+$/.test(path)) { await json(route, { key: path.split('/').pop(), title: 'radar', running: false, messages: [] }); return true }
      return false
    },
  })
  await page.goto(base + '/members')
  await page.locator('[data-testid="other-crew-group"]').first().waitFor({ state: 'attached', timeout: 20000 })
  const notices = page.locator('[data-testid="other-crew-error"]')
  await notices.nth(2).waitFor({ state: 'attached', timeout: 10000 })
  const n = await notices.count()
  if (n !== 3) throw new Error(`expected 3 unreachable notices, saw ${n}`)
  const body = await page.locator('body').innerText()
  for (const raw of ['capability_unreachable', 'Connection refused', 'Could not resolve']) {
    if (body.includes(raw)) throw new Error(`raw cause on screen: ${raw}`)
  }
  await notices.last().scrollIntoViewIfNeeded()
  await page.screenshot({ path: `${OUT}/01-other-crews-unreachable-${theme}.png` })
  console.log(`01-other-crews-unreachable-${theme}: ${n} notices, no raw cause on screen`)
  await page.close()
}
await browser.close()
srv.close()
