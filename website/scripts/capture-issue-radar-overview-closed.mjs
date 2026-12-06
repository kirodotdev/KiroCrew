/**
 * Screenshot harness for the Issue Radar Overview under a saved Closed filter.
 *
 * Runs the REAL built SPA (website/dist) gateway-free, the same technique as
 * capture-issue-radar-active-forge.mjs: every /api/** call is answered from the
 * fixtures below, with no gateway and no `gh` CLI. The issues route answers by
 * its own `state` query, so the closed and open lists are told apart exactly as
 * the backend tells them apart.
 *
 * WHAT THE FRAMES ARE EVIDENCE OF. The issue list's Open/Closed filter is saved
 * with the page state. The Overview counted whatever list that filter fetched,
 * so after a person looked at closed issues it showed the closed list as the
 * open one. Each scene seeds the saved state the page actually reads.
 *
 * Captures (prefix is the second argument, e.g. `before` or `after`):
 *   <prefix>-overview-closed.png   saved filter Closed, Overview open
 *   <prefix>-overview-open.png     saved filter Open, Overview open
 *
 * Usage: node scripts/capture-issue-radar-overview-closed.mjs <outDir> <prefix>
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'

import { handleBootRoute, json } from './lib/boot-api.mjs'
import { serveDist } from './lib/serve-dist.mjs'

const OUT = process.argv[2]
const PREFIX = process.argv[3]
if (!OUT || !PREFIX) {
  console.error('usage: capture-issue-radar-overview-closed.mjs <outDir> <prefix>')
  process.exit(2)
}
mkdirSync(OUT, { recursive: true })
const { srv: server, base: BASE } = await serveDist()

const REPO = { owner: 'acme', repo: 'widgets', provider: 'github', host: 'github.com' }
const REC = { ...REPO, enabled: true, permissions: { push: true, triage: true } }

// One fixed instant for the fixtures and the page, so every frame shows the same ages.
const NOW = Date.parse('2026-03-01T12:00:00Z')
const issue = (number, title, labels, days, state) => ({
  number, title, url: '#', labels, comments: 0, state, author: 'ada', assignees: [],
  created_at: new Date(NOW - days * 86400000).toISOString(),
  updated_at: new Date(NOW - days * 86400000).toISOString(),
})
const OPEN = [
  issue(412, 'Upload fails on files over 2 GB', ['bug'], 2, 'open'),
  issue(418, 'Add a dark theme to the settings page', ['enhancement'], 12, 'open'),
  issue(421, 'Search ignores accented characters', [], 40, 'open'),
]
const CLOSED = [
  issue(301, 'Crash when the config file is empty', ['bug'], 60, 'closed'),
  issue(305, 'Typo in the install guide', ['docs'], 75, 'closed'),
  issue(309, 'Login button misaligned on narrow screens', ['bug'], 90, 'closed'),
  issue(312, 'Export drops the last row', ['bug'], 120, 'closed'),
  issue(318, 'Old release notes link is broken', ['docs'], 200, 'closed'),
]
const LABELS = [
  { name: 'bug', color: 'd73a4a', description: "Something isn't working" },
  { name: 'enhancement', color: 'a2eeef', description: 'New feature or request' },
  { name: 'docs', color: '0075ca', description: 'Documentation' },
]

const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
const page = await context.newPage()
await page.routeWebSocket(/\/api\/ws/, () => {})

await page.route('**/api/**', async route => {
  const url = new URL(route.request().url())
  const path = url.pathname
  const q = url.searchParams
  if (path.endsWith('/issue-radar/repos')) return json(route, { repos: [REC] })
  if (path.endsWith('/issue-radar/me')) return json(route, { login: 'owner', provider: REPO.provider, host: REPO.host })
  if (path.endsWith('/issue-radar/labels')) return json(route, { ...REPO, from_cache: true, labels: LABELS })
  if (path.endsWith('/issue-radar/members')) return json(route, { ...REPO, members: [{ login: 'ada', role: 'admin' }], source: 'collaborators', from_cache: true })
  if (path.endsWith('/issue-radar/settings')) return json(route, { ...REPO, settings: { triage_labels: [], unlabeled_is_untriaged: true, good_first_issue_labels: [], notify_on_new_issue: false, revision: 1 } })
  if (path.endsWith('/issue-radar/issues')) {
    // The cold-start first page names no state; it is the open list.
    const state = q.get('state') === 'closed' ? 'closed' : 'open'
    return json(route, { ...REPO, state, from_cache: true, issues: state === 'closed' ? CLOSED : OPEN })
  }
  if (path.endsWith('/issue-radar/pulls')) return json(route, { ...REPO, state: 'open', from_cache: true, bulk_max: 50, pulls: [] })
  if (path.endsWith('/issue-radar/pulls/search')) return json(route, { ...REPO, state: 'open', from_cache: true, pulls: [] })
  if (path.endsWith('/issue-radar/recent-repos')) return json(route, { repos: [] })
  if (path.endsWith('/issue-radar/gitlab-groups')) return json(route, { groups: [] })
  return handleBootRoute(route, path, { project: '/tmp/acme-widgets', theme: 'light' })
})

// The sidebar's starred-bots dock reads the roster outside /api.
await page.route('**/v1/crew/owner/bots', route => json(route, { members: [], default_agent: 'kirocrew' }))

await page.clock.setFixedTime(NOW)

page.on('pageerror', err => console.log('PAGEERROR:', (err.stack || String(err)).slice(0, 400)))
await page.addInitScript(() => { localStorage.setItem('mc-onboarded', '1') })

/** Seed the saved page state with this filter and open the Overview. */
async function open(stateFilter) {
  await page.addInitScript((s) => {
    localStorage.setItem('kc:issue-radar:active-repo', JSON.stringify(s.repo))
    localStorage.setItem('kc:issue-radar:ui-state', JSON.stringify({ mainView: 'dashboard', dashboardTab: 'overview', stateFilter: s.stateFilter }))
  }, { repo: REPO, stateFilter })
  await page.goto(`${BASE}/issue-radar`, { waitUntil: 'domcontentloaded' })
  await page.getByText('Open issues', { exact: true }).first().waitFor({ timeout: 15000 })
  await page.getByText('Label distribution', { exact: true }).first().waitFor({ timeout: 15000 })
  await page.waitForLoadState('networkidle')
}

/** The number on the "Open issues" tile, read from the page that is photographed. */
const openTile = () =>
  page.getByText('Open issues', { exact: true }).first().locator('xpath=preceding-sibling::div[1]').innerText()

await open('closed')
console.log(`${PREFIX} closed filter: Open issues tile = ${await openTile()} (open fixtures ${OPEN.length}, closed ${CLOSED.length})`)
await page.screenshot({ path: `${OUT}/${PREFIX}-overview-closed.png` })

await open('open')
console.log(`${PREFIX} open filter: Open issues tile = ${await openTile()} (open fixtures ${OPEN.length})`)
await page.screenshot({ path: `${OUT}/${PREFIX}-overview-open.png` })

await context.close(); await browser.close(); server.close()
console.log('done ->', OUT)
