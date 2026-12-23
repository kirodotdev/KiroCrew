/**
 * Screenshots of shared chats and folders in the sidebar's sessions list.
 *
 * Runs the built SPA (website/dist) behind the shared loopback static server with
 * every /api/** call answered from fixtures. The harness fails when a shared row,
 * folder or mark the frame is about is not on screen.
 *
 * Usage: node scripts/capture-sidebar-shared.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { serveDist } from './lib/serve-dist.mjs'
import { chromiumExecutable } from './lib/chromium-executable.mjs'
import { logPageProblems, stubDashboardApi, json } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/sidebar-shared'
mkdirSync(OUT, { recursive: true })

const now = Math.floor(Date.now() / 1000)
const SID = 'ps-aaaaaaaaaaaa'
const SITE = 'f-aaaaaaaaaaaaaaaa'
const LAUNCH = 'f-bbbbbbbbbbbbbbbb'
const person = name => ({ id: `m-${name}`, name, email: `${name.toLowerCase()}@corp.example` })
const session = (id, folder_id, title, by, ago) => ({
  id, folder_id, title, created_by: person(by), last_sender: person(by), last_active_at: now - ago, turns: 3,
})
const shared = over => ({
  mine: false, can_manage: false, can_open: true, pool_id: 'p-x', pool_name: 'Build', lease_id: null, lease_state: null, runner_name: null, ...over,
})
const launch = session('fs-launch', LAUNCH, 'Plan the launch', 'Ada', 700)

const folders = [
  { id: 'websiteF', name: 'Website', order: 0, collapsed: false },
  { id: 'researchF', name: 'Research', order: 1, collapsed: false },
]
const slot = (key, title, folder_id, ago) => {
  const ts = new Date((now - ago) * 1000).toISOString()
  return { key, title, running: false, messages: 4, agent: 'kirocrew', folder_id, last_ts: ts, last_turn_ts: ts, last_message: 'Done. Summary posted.' }
}
const slots = [
  slot('chat-1-100', 'Make the header sticky', 'websiteF', 600),
  slot('chat-2-200', 'Compare vector stores', 'researchF', 3600),
  slot('chat-3-300', 'Draft the release notes', '', 300),
  slot('chat-4-400', 'Rota handover', '', 1800),
]

const answers = {
  '/api/connected-servers': { servers: [{ id: SID, url: 'https://crew.corp.example', name: 'Corp', signedIn: true, member: person('Me') }] },
  '/api/connected-servers/shares': {
    enabled: true, folders: ['websiteF'], sessions: ['chat-4-400'],
    joined: { 'chat-4-400': { server: SID, folder: 'f-own', session: 'fs-own' } },
  },
  '/api/connected-servers/shares/chats': {
    folders: { websiteF: { serverId: SID, folderId: 'f-web', sessions: [session('fs-mate', 'f-web', 'Tidy the footer links', 'Bea', 900)] } },
  },
  [`/api/connected-servers/${SID}/folders`]: {
    pools: [],
    folders: [
      shared({ id: SITE, name: 'Mobile app', owner: person('Cy') }),
      shared({ id: LAUNCH, name: launch.title, owner: person('Ada'), kind: 'session', session: launch }),
    ],
  },
  [`/api/connected-servers/${SID}/folders/${SITE}/sessions`]: {
    sessions: [session('fs-1', SITE, 'Crash on cold start', 'Cy', 1200), session('fs-2', SITE, 'Push notification copy', 'Bea', 5400)],
  },
}
const extra = (path, route) => (path in answers ? (json(route, answers[path]), true) : false)

const { srv, base } = await serveDist()
const browser = await chromium.launch({ executablePath: chromiumExecutable() })
try {
  for (const [name, options, theme, entries] of [
    ['folders-dark', { viewport: { width: 1200, height: 860 } }, 'dark', {}],
    ['folders-light', { viewport: { width: 1200, height: 860 } }, 'light', {}],
    ['flat-light', { viewport: { width: 1200, height: 860 } }, 'light', { 'mc-sidebar-lane': 'flat' }],
    ['phone-dark', { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true }, 'dark', {}],
  ]) {
    const context = await browser.newContext({ deviceScaleFactor: 2, ...options })
    const page = await context.newPage()
    logPageProblems(page)
    const phone = name.startsWith('phone')
    await stubDashboardApi(page, {
      slots, folders, theme, extra,
      localStorageEntries: { ...(phone ? {} : { 'mc-active-slot': 'chat-3-300' }), 'mc-privacy-notice-v1': '1', 'mc-sidebar-pinned': 'true', ...entries },
    })
    await page.goto(base + '/chat', { waitUntil: 'domcontentloaded' })
    if (phone) await page.getByRole('button', { name: /sessions/i }).first().click()
    for (const title of ['Plan the launch', 'Tidy the footer links', 'Crash on cold start', 'Make the header sticky']) {
      await page.getByText(title).first().waitFor({ state: 'visible', timeout: 15000 })
    }
    if (await page.getByText('Shared with you').count()) throw new Error(`${name}: the old section is still drawn`)
    await page.waitForTimeout(1000)
    const marks = await page.getByRole('img', { name: 'Shared', exact: true }).count()
    if (marks < 6) throw new Error(`${name}: ${marks} shared marks on screen`)
    const box = await page.locator('.sidebar').first().boundingBox()
    await page.screenshot({ path: `${OUT}/${name}.png`, clip: phone ? undefined : { x: box.x, y: box.y, width: box.width, height: Math.min(box.height, 820) } })
    console.log(`${name}: ${marks} marks`)
    await context.close()
  }
} finally {
  await browser.close()
  srv.close()
}
