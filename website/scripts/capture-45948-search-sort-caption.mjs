/**
 * Screenshot probe: the sort menu's caption while a sidebar search ranks the list.
 *
 * Runs the REAL built SPA (website/dist) behind the in-process static server and
 * answers every /api/** call from fixtures (gateway-free). Two chats match the
 * word "deploy": the older one carries it in its title, so the server ranks it
 * first, while the saved sort is Newest. Every frame is asserted before it is
 * written: the drawn order must be the one the frame is about, and the caption
 * must be on screen (or absent) as the frame claims, or the run fails instead of
 * shipping a picture of the wrong state.
 *
 * Frames written (light and dark):
 *   01-menu-no-search   the control: Newest checked, no caption under "Sort sessions by"
 *   02-search-ranked    the list under "2 matches, best first", the older chat first
 *   03-menu-searching   the menu during that search: Newest still checked, the
 *                       caption under "Sort sessions by"
 *
 * Usage: node scripts/capture-45948-search-sort-caption.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { serveDist } from './lib/serve-dist.mjs'
import { KIROCREW_CONFIG_FIXTURE, json, logPageProblems, stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/search-sort-caption'
mkdirSync(OUT, { recursive: true })

const slots = [
  { key: 'k-new', title: 'Deploy check today', messages: 3, running: false, agent: 'kirocrew', created: '2026-12-01T09:00:00Z', last_ts: '2026-12-01T09:00:00Z', last_message: 'deploy', folder_id: '' },
  { key: 'k-old', title: 'Deploy notes from October', messages: 3, running: false, agent: 'kirocrew', created: '2026-10-01T09:00:00Z', last_ts: '2026-10-01T09:00:00Z', last_message: 'deploy', folder_id: '' },
]
const RANKED = {
  sessions: [
    { key: 'k-old', title: 'Deploy notes from October', snippet: '…deploy notes for the October release…' },
    { key: 'k-new', title: 'Deploy check today', snippet: '…ran the deploy check…' },
  ],
}
const CAPTION = 'While you search, matches are listed best first. The sort you chose applies again when you clear the search.'
const MENU_BTN = 'button[aria-label="Sort and filter sessions"]'



async function drawnOrder(page) {
  return page.$$eval('[data-session-row]', els => els.map(el => el.getAttribute('data-session-row')))
}

/** Wait for the rows to settle into `expected`; a different order after the wait fails the run. */
async function assertOrder(page, expected, label) {
  await page.waitForFunction(
    want => [...document.querySelectorAll('[data-session-row]')].map(el => el.getAttribute('data-session-row')).join(',') === want,
    expected.join(','),
    { timeout: 15000 },
  ).catch(() => {})
  const got = await drawnOrder(page)
  if (got.join(',') !== expected.join(',')) throw new Error(`${label}: drawn order ${JSON.stringify(got)}, expected ${JSON.stringify(expected)}`)
}

/** Open the menu and wait for its rows and their open animation to finish before a frame is taken. */
async function openMenu(page) {
  await page.click(MENU_BTN)
  const custom = page.getByTestId('folder-order-custom')
  await custom.waitFor({ state: 'visible', timeout: 5000 })
  await custom.evaluate(el => Promise.all(el.closest('[role="menu"]').getAnimations({ subtree: true }).map(a => a.finished)))
}

async function checkedSort(page) {
  const rows = page.getByRole('menuitemradio')
  const n = await rows.count()
  for (let i = 0; i < n; i++) {
    const row = rows.nth(i)
    if ((await row.textContent())?.includes('Newest')) return row.getAttribute('aria-checked')
  }
  return null
}

async function shot(page, name) {
  await page.screenshot({ path: join(OUT, `${name}.png`) })
  console.log(`  → ${name}.png`)
}

async function captureTheme(browser, base, theme) {
  const context = await browser.newContext({ viewport: { width: 1100, height: 760 }, deviceScaleFactor: 2 })
  const page = await context.newPage()
  await stubDashboardApi(page, {
    slots, theme,
    localStorageEntries: { 'mc-session-stale-collapse-ms': '0' },
    extra: async (path, route) => {
      if (path === '/api/sessions/search') { await json(route, RANKED); return true }
      if (path !== '/api/config/kirocrew' || route.request().method() !== 'GET') return false
      await json(route, { ...KIROCREW_CONFIG_FIXTURE, dashboard: { ...(KIROCREW_CONFIG_FIXTURE.dashboard || {}), session_sort: 'date-desc' } })
      return true
    },
  })
  logPageProblems(page)
  await page.goto(base + '/chat', { waitUntil: 'domcontentloaded' })
  await assertOrder(page, ['k-new', 'k-old'], `${theme}: newest first before any search`)

  await openMenu(page)
  if (await page.locator('[data-testid="sidebar-search-sort-caption"]').count()) throw new Error(`${theme}: the caption must not show before any search`)
  if ((await checkedSort(page)) !== 'true') throw new Error(`${theme}: Newest must be checked before any search`)
  await shot(page, `${theme}-01-menu-no-search`)
  await page.keyboard.press('Escape')
  await page.waitForSelector('[role="menu"]', { state: 'detached', timeout: 5000 })

  await page.getByPlaceholder(/search sessions/i).fill('deploy')
  await page.getByTestId('sidebar-search-count').filter({ hasText: '2 matches, best first' }).waitFor({ timeout: 8000 })
  await assertOrder(page, ['k-old', 'k-new'], `${theme}: the server's order during the search`)
  await shot(page, `${theme}-02-search-ranked`)

  await openMenu(page)
  const caption = page.getByTestId('sidebar-search-sort-caption')
  if ((await caption.textContent())?.trim() !== CAPTION) throw new Error(`${theme}: caption reads ${JSON.stringify(await caption.textContent())}`)
  if ((await checkedSort(page)) !== 'true') throw new Error(`${theme}: Newest must stay checked during the search`)
  await shot(page, `${theme}-03-menu-searching`)
  await context.close()
}

async function run() {
  const { srv, base } = await serveDist()
  const browser = await chromium.launch()
  try {
    for (const theme of ['dark', 'light']) {
      console.log(`Capturing (${theme})…`)
      await captureTheme(browser, base, theme)
    }
  } finally {
    await browser.close()
    srv.close()
  }
  console.log(`Done. Frames in ${OUT}`)
}

run().catch(err => { console.error(err); process.exit(1) })
