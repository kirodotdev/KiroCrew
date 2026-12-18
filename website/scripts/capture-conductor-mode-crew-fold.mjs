/**
 * Browser harness for a conductor mode root's crew fold in the folder view.
 *
 * Loads the REAL built SPA with canned slots: a "Q4 launch" folder holding a
 * conductor mode root (stamped `crew_mode_root`, as the gateway stamps it) and
 * an ordinary session, the root's three crew members (stamped `crew_root`,
 * filed in no folder, as conductor mode files them), and one unfiled session.
 * For each theme, at the default 260px sidebar, it checks and shoots:
 *
 *   - collapsed (the default): the root row carries a fold naming its crew,
 *     and no crew member is a row;
 *   - expanded: every crew member shows under the root, on the sidebar's one
 *     content column, and the fold persists across a reload.
 *
 * Usage: node scripts/capture-conductor-mode-crew-fold.mjs [outDir] [--dist <dir>] [--expect-bug]
 *   --dist        serve this build instead of website/dist (a base build).
 *   --expect-bug  exit 0 only if some check FAILS (run it against a build
 *                 without the fold, to prove the harness can see it).
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { serveDist, DEFAULT_DIST } from './lib/serve-dist.mjs'
import { logPageProblems, stubDashboardApi, json } from './lib/stub-dashboard-api.mjs'

const args = process.argv.slice(2)
const EXPECT_BUG = args.includes('--expect-bug')
const distAt = args.indexOf('--dist')
const DIST = distAt >= 0 ? resolve(args[distAt + 1]) : DEFAULT_DIST
const OUT = args.find((a, i) => !a.startsWith('--') && args[i - 1] !== '--dist') || '../temp-screenshots/conductor-mode-crew-fold'
mkdirSync(OUT, { recursive: true })

const now = Date.now()
const iso = ago => new Date(now - ago * 1000).toISOString()
const FOLDER = 'f-launch'
const ROOT = 'chat-root'
const row = (key, title, ago, extra = {}) => ({
  key, title, running: false, messages: 4, agent: 'kirocrew', agent_kind: 'template', mode: '', origin: 'user',
  memory_mode: 'persistent', last_ts: iso(ago), last_turn_ts: iso(ago), created: iso(ago), folder_id: '',
  workspace: 'default', last_message: 'Done for now.', source_links: [], source_links_total: 0, ...extra,
})
const member = (key, title, ago, extra = {}) => row(key, title, ago, {
  agent: 'kirocrew-worker', crew_root: ROOT, created_by: ROOT, last_message: 'Working through the checklist item.', ...extra,
})
const MEMBERS = ['Draft the launch blog post', 'Update the pricing page', 'Write the release notes']
const SLOTS = [
  row(ROOT, 'Ship the Q4 launch checklist', 60, { agent: 'kirocrew-conductor', crew_mode_root: true, folder_id: FOLDER, running: true }),
  member('chat-m1', MEMBERS[0], 90, { running: true }),
  member('chat-m2', MEMBERS[1], 150, { pending_approval: true, running: true, last_message: 'approve git push' }),
  member('chat-m3', MEMBERS[2], 300),
  row('chat-plan', 'Plan the Q4 roadmap', 600, { folder_id: FOLDER }),
  row('chat-survey', 'Review the onboarding survey', 900),
]
const FOLDERS = [{ id: FOLDER, name: 'Q4 launch', order: 0 }]
const CATALOG = {
  agents: ['kirocrew', 'kirocrew-conductor', 'kirocrew-worker'].map(name => ({ name, selection_kind: 'template', kiro_agent: '', workspace: 'default', memory_store: 'default', source: 'builtin' })),
  default_agent: 'kirocrew', crew_mode_agent: 'kirocrew-conductor', conductor_agents: ['kirocrew-conductor'],
}
const WORKERS = {
  root: ROOT,
  workers: [
    { key: 'chat-m1', title: MEMBERS[0], agent: 'kirocrew-worker', status: 'running', group: 'working', last_activity: iso(90), created_by: ROOT, dispatched_by: ROOT },
    { key: 'chat-m2', title: MEMBERS[1], agent: 'kirocrew-worker', status: 'needs_approval', group: 'approval', last_activity: iso(150), created_by: ROOT, dispatched_by: ROOT },
    { key: 'chat-m3', title: MEMBERS[2], agent: 'kirocrew-worker', status: 'idle', group: 'done', last_activity: iso(300), created_by: ROOT, dispatched_by: ROOT },
  ],
}
const detail = { running: false, has_more: false, total: 0, queue: [], messages: [] }
const extra = async (path, route) => {
  if (path === '/api/agents/catalog') { await json(route, CATALOG); return true }
  if (path === `/api/chat/slots/${ROOT}/crew-workers`) { await json(route, WORKERS); return true }
  if (path === `/api/chat/slots/${ROOT}/crew-timeline`) { await json(route, { root: ROOT, lanes: [], gaps: [] }); return true }
  if (path.startsWith('/api/chat/slots/')) { await json(route, detail); return true }
  return false
}

const failures = []
function check(label, cond, detailText = '') {
  if (!cond) failures.push(`${label}${detailText ? ` (${detailText})` : ''}`)
}
const rowOf = (page, title) => page.locator('.session-row').filter({ has: page.locator('[data-session-title]', { hasText: title }) })

async function load(browser, base, { theme, storage }) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2, storageState: storage })
  const page = await context.newPage()
  logPageProblems(page)
  const entries = {
    'mc-active-slot': 'chat-survey', 'mc-privacy-notice-v1': '1', 'mc-session-stale-collapse-ms': '0',
    'mc-sidebar-lane': 'tree', 'mc-sidebar-pinned': 'true', 'mc-sidebar-width': '260',
  }
  await stubDashboardApi(page, { slots: SLOTS, folders: FOLDERS, theme, extra, localStorageEntries: entries, preserveStorage: !!storage })
  await page.goto(base + '/chat', { waitUntil: 'domcontentloaded' })
  await page.locator('.session-row').first().waitFor({ state: 'visible', timeout: 20_000 })
  await page.waitForTimeout(1500)
  await page.mouse.move(1000, 890)
  return { context, page }
}

async function shootLane(page, path) {
  const boxes = await page.locator('.session-row').evaluateAll(els => els.map(el => el.getBoundingClientRect().toJSON()))
  const head = await page.getByText('Q4 launch', { exact: true }).first().boundingBox().catch(() => null)
  const x = Math.max(0, Math.floor(Math.min(...boxes.map(b => b.x)) - 8))
  const y = Math.max(0, Math.floor(Math.min(head ? head.y : Infinity, ...boxes.map(b => b.y)) - 8))
  const right = Math.ceil(Math.max(...boxes.map(b => b.right)) + 8)
  const bottom = Math.ceil(Math.max(...boxes.map(b => b.bottom)) + 8)
  await page.screenshot({ path, clip: { x, y, width: right - x, height: bottom - y } })
}

const titleX = async (page, title) => {
  const r = rowOf(page, title)
  if (await r.count() !== 1) return null
  return r.locator('[data-session-title]').first().evaluate(el => el.getBoundingClientRect().left)
}

async function scene(browser, base, theme) {
  const where = theme
  // Collapsed, the default.
  {
    const { context, page } = await load(browser, base, { theme })
    const root = rowOf(page, 'Ship the Q4 launch checklist')
    check(`${where}: root row shows`, await root.count() === 1)
    for (const m of MEMBERS) check(`${where}: crew member "${m}" is no row by default`, await rowOf(page, m).count() === 0)
    const toggle = root.getByTestId('code-channel-crew-toggle')
    check(`${where}: the root row carries a fold naming its 3 crew members`,
      (await toggle.count()) === 1 && (await toggle.getAttribute('aria-label')) === 'Show 3 worker sessions')
    check(`${where}: the fold draws no count, as an Ultra Mode row draws no session total`,
      (await toggle.count()) === 1 && (await toggle.innerText()).trim() === '')
    check(`${where}: the fold is collapsed`, (await toggle.getAttribute('aria-expanded').catch(() => null)) === 'false')
    if (await toggle.count()) {
      const box = await toggle.boundingBox()
      const rowBox = await root.boundingBox()
      check(`${where}: the fold sits inside its row`, !!box && !!rowBox && box.x >= rowBox.x && box.x + box.width <= rowBox.x + rowBox.width + 0.5)
    }
    await shootLane(page, join(OUT, `crew-fold-collapsed-260px-${theme}.png`))
    await context.close()
  }
  // Expanded by a click, then persisted across a reload.
  {
    const { context, page } = await load(browser, base, { theme })
    const toggle = rowOf(page, 'Ship the Q4 launch checklist').getByTestId('code-channel-crew-toggle')
    if (await toggle.count()) {
      await toggle.click()
      await page.waitForTimeout(600)
      await page.mouse.move(1000, 890)
      // Let the row's hover controls finish fading out before the shot.
      await page.waitForTimeout(600)
    }
    const rootX = await titleX(page, 'Ship the Q4 launch checklist')
    const siblingX = await titleX(page, 'Plan the Q4 roadmap')
    for (const m of MEMBERS) {
      const r = rowOf(page, m)
      check(`${where}: crew member "${m}" shows once expanded`, await r.count() === 1)
      if (await r.count() !== 1) continue
      check(`${where}: crew member "${m}" sits in the crew under its root`, await r.evaluate(el => !!el.closest('[data-code-channel-crew="chat-root"]')))
      const x = await titleX(page, m)
      check(`${where}: crew member "${m}" content aligns with its root and sibling rows`,
        x !== null && rootX !== null && siblingX !== null && Math.abs(x - rootX) <= 0.5 && Math.abs(x - siblingX) <= 0.5,
        `member ${x}, root ${rootX}, sibling ${siblingX}`)
    }
    // The open crew sits inside the root's folder, above the folder's next row.
    const order = await page.locator('[data-folder-drop="f-launch"] [data-session-title]').allTextContents()
    check(`${where}: the crew draws right under its root, inside its folder`,
      JSON.stringify(order) === JSON.stringify(['Ship the Q4 launch checklist', ...MEMBERS, 'Plan the Q4 roadmap']), JSON.stringify(order))
    await page.evaluate(() => { if (document.activeElement instanceof HTMLElement) document.activeElement.blur() })
    const state = await context.storageState()
    await shootLane(page, join(OUT, `crew-fold-expanded-260px-${theme}.png`))
    await context.close()
    const again = await load(browser, base, { theme, storage: state })
    check(`${where}: the open fold persists across a reload`, await rowOf(again.page, MEMBERS[2]).count() === 1)
    await again.context.close()
  }
}

async function main() {
  const { srv, base } = await serveDist(DIST)
  const browser = await chromium.launch()
  try {
    for (const theme of ['dark', 'light']) await scene(browser, base, theme)
  } finally {
    await browser.close()
    srv.close()
  }
  for (const f of failures) console.log(`FAIL ${f}`)
  if (EXPECT_BUG) {
    if (failures.length === 0) {
      console.error('expected the harness to see no fold, but every check passed')
      process.exit(1)
    }
    console.log(`\nOK (expect-bug) — ${failures.length} check(s) failed as expected; screenshots in ${OUT}`)
    return
  }
  if (failures.length) {
    console.error(`\n${failures.length} check(s) failed`)
    process.exit(1)
  }
  console.log(`\nOK — screenshots in ${OUT}`)
}

main().catch(err => {
  console.error(err)
  process.exit(1)
})
