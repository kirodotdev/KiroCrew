/**
 * Screenshot probe: session search rows found by meaning (RFC session semantic
 * search, phase 3 UI).
 *
 * Runs the REAL built SPA (website/dist) behind the in-process static server and
 * answers every /api/** call from fixtures (gateway-free). The search reply holds
 * one keyword row and one row found by meaning (`match: "meaning"`), and says the
 * meaning index is still being built (`semantic: {complete: false}`). Every frame
 * is asserted before it is written, or the run fails instead of shipping a
 * picture of the wrong state.
 *
 * Frames written (dark and light):
 *   01-search-lane      the sidebar search lane: the meaning row's "Related" chip
 *                       and plain passage on its status line, the indexing note
 *   02-older-sessions   Older Sessions: the chip after the agent name on both
 *                       meaning rows (the passage is in its tooltip), each row
 *                       still two lines, the indexing note under the list
 *   03-palette          the command bar's Search Sessions view (Ctrl+K): the
 *                       "Related" chip leading each meaning row's passage
 *   04-older-sessions-tooltip  the hovered chip's tooltip with the passage, drawn
 *                       from its `title` (headless Chromium paints no native one)
 *   05-command-palette  the command palette's Sessions tab, with the command bar
 *                       setting off: the chip beside each meaning row's title
 *
 * Usage: node scripts/capture-session-search-related.mjs [outDir]
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { serveDist } from './lib/serve-dist.mjs'
import { KIROCREW_CONFIG_FIXTURE, json, logPageProblems, stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || '../temp-screenshots/session-search-related'
mkdirSync(OUT, { recursive: true })

const NOW = Date.parse('2026-12-07T15:00:00Z') / 1000
const NOTE = 'Meaning search is still indexing some sessions.'
const PASSAGE = 'the canary stage failed, so we rolled the release back and paused the pipeline'

const slots = [
  { key: 'k-deploy', title: 'Rollback plan for the release', messages: 6, running: false, agent: 'kirocrew', created: '2026-12-06T09:00:00Z', last_ts: '2026-12-06T09:00:00Z', last_message: 'rollback plan', folder_id: '' },
  { key: 'k-canary', title: 'Why did Tuesday go wrong', messages: 9, running: false, agent: 'kirocrew', created: '2026-12-05T09:00:00Z', last_ts: '2026-12-05T09:00:00Z', last_message: 'thanks', folder_id: '' },
  { key: 'k-other', title: 'Weekly status draft', messages: 3, running: false, agent: 'kirocrew', created: '2026-12-07T09:00:00Z', last_ts: '2026-12-07T09:00:00Z', last_message: 'draft', folder_id: '' },
]
const history = [
  { key: 'dashboard_chat-31', title: 'Weekly status draft from last month', modified: NOW - 86400 * 20, agent: 'kirocrew' },
  { key: 'dashboard_chat-30', title: 'Rollback runbook review', modified: NOW - 86400 * 25, agent: 'kirocrew' },
  { key: 'dashboard_chat-29', title: 'Tuesday incident notes', modified: NOW - 86400 * 30, agent: 'kirocrew' },
]
const SEARCH = {
  sessions: [
    { key: 'k-deploy', title: 'Rollback plan for the release', modified: NOW - 86400, agent: 'kirocrew', snippet: '…the rollback plan for the release…', match: 'text' },
    { key: 'k-canary', title: 'Why did Tuesday go wrong', modified: NOW - 86400 * 2, agent: 'kirocrew', snippet: PASSAGE, match: 'meaning' },
    { key: 'dashboard_chat-30', title: 'Rollback runbook review', modified: NOW - 86400 * 25, agent: 'kirocrew', snippet: '…the rollback runbook…', match: 'text' },
    { key: 'dashboard_chat-29', title: 'Tuesday incident notes', modified: NOW - 86400 * 30, agent: 'kirocrew', snippet: PASSAGE, match: 'meaning' },
  ],
  semantic: { complete: false },
}

async function shot(page, name) {
  await page.screenshot({ path: join(OUT, `${name}.png`) })
  console.log(`  -> ${name}.png`)
}

async function expectText(locator, text, label) {
  await locator.first().waitFor({ state: 'visible', timeout: 8000 })
  const got = (await locator.first().textContent())?.trim()
  if (!got?.includes(text)) throw new Error(`${label}: reads ${JSON.stringify(got)}, expected ${JSON.stringify(text)}`)
}

async function captureTheme(browser, base, theme) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 960 }, deviceScaleFactor: 2 })
  const page = await context.newPage()
  await stubDashboardApi(page, {
    slots, theme, folders: [],
    localStorageEntries: { 'mc-session-stale-collapse-ms': '0' },
    extra: async (path, route) => {
      if (path === '/api/sessions/search') { await json(route, SEARCH); return true }
      if (path === '/api/sessions') { await json(route, { sessions: history, has_more: false }); return true }
      return false
    },
  })
  logPageProblems(page)
  await page.goto(base + '/chat', { waitUntil: 'domcontentloaded' })

  // 1. The sidebar search lane.
  await page.getByPlaceholder(/search sessions/i).fill('rollback')
  await expectText(page.getByTestId('sidebar-search-semantic-note'), NOTE, `${theme}: lane note`)
  const laneChips = page.locator('[data-session-row] [data-testid="session-search-related"]')
  await laneChips.first().waitFor({ timeout: 8000 })
  if (await laneChips.count() !== 1) throw new Error(`${theme}: lane shows ${await laneChips.count()} Related chips, expected 1`)
  await expectText(page.locator('[data-session-row="k-canary"]'), 'rolled the release back', `${theme}: lane passage`)
  await shot(page, `${theme}-01-search-lane`)
  await page.getByPlaceholder(/search sessions/i).fill('')

  // 2. Older Sessions.
  await page.getByRole('button', { name: 'Older sessions', exact: true }).click()
  await page.getByPlaceholder(/search older sessions/i).fill('rollback')
  await expectText(page.getByTestId('history-search-semantic-note'), NOTE, `${theme}: history note`)
  const historyChip = page.locator('.session-agent-label [data-testid="session-search-related"]')
  await historyChip.first().waitFor({ timeout: 8000 })
  // Older Sessions lists every search hit, the open chats included, so both meaning rows carry the chip.
  if (await historyChip.count() !== 2) throw new Error(`${theme}: Older Sessions shows ${await historyChip.count()} Related chips, expected 2`)
  if (!(await historyChip.first().getAttribute('title'))?.includes(PASSAGE)) throw new Error(`${theme}: the chip's tooltip lacks the passage`)
  await expectText(page.getByTestId('history-search-semantic-note'), NOTE, `${theme}: history note`)
  await page.getByTestId('history-search-semantic-note').scrollIntoViewIfNeeded()
  await shot(page, `${theme}-02-older-sessions`)
  await page.getByPlaceholder(/search older sessions/i).fill('')

  // 3. The command bar's Search Sessions view.
  await page.keyboard.press('Control+k')
  await page.getByRole('combobox').fill('rollback')
  // The All view matches titles only; the content search is the Sessions scope.
  await page.getByRole('option').filter({ hasText: /Search sessions for/ }).first().click()
  const meaningRow = page.getByRole('option').filter({ hasText: 'Why did Tuesday go wrong' })
  await expectText(meaningRow.getByTestId('command-bar-result-badge'), 'Related', `${theme}: command bar badge`)
  const badges = page.getByTestId('command-bar-result-badge')
  if (await badges.count() !== 2) throw new Error(`${theme}: command bar shows ${await badges.count()} Related chips, expected 2`)
  await shot(page, `${theme}-03-palette`)
  await page.keyboard.press('Escape')
  await page.keyboard.press('Escape')

  // 4. The Older Sessions chip's tooltip. Headless Chromium does not paint a native
  // `title` tooltip, so the frame draws one from the chip's own `title` attribute,
  // read off the page, under the hovered chip; the overlay is marked as drawn.
  await page.getByPlaceholder(/search older sessions/i).fill('rollback')
  const chip = page.locator('.session-agent-label [data-testid="session-search-related"]').first()
  await chip.waitFor({ timeout: 8000 })
  await chip.hover()
  const tip = await chip.getAttribute('title')
  if (!tip?.includes(PASSAGE)) throw new Error(`${theme}: the hovered chip's title lacks the passage`)
  await chip.evaluate((el, text) => {
    const r = el.getBoundingClientRect()
    const box = document.createElement('div')
    box.setAttribute('data-capture-overlay', 'native-title-tooltip')
    box.textContent = text
    Object.assign(box.style, {
      position: 'fixed', left: `${r.left}px`, top: `${r.bottom + 6}px`, maxWidth: '320px',
      whiteSpace: 'pre-line', font: '12px system-ui, sans-serif', padding: '4px 7px',
      background: '#ffffe1', color: '#000', border: '1px solid #767676', zIndex: '2147483647',
    })
    document.body.appendChild(box)
  }, tip)
  await shot(page, `${theme}-04-older-sessions-tooltip`)
  await page.evaluate(() => document.querySelector('[data-capture-overlay]')?.remove())
  await context.close()

  // 5. The command palette, which Ctrl+K opens with the command bar setting off.
  const palette = await browser.newContext({ viewport: { width: 1280, height: 960 }, deviceScaleFactor: 2 })
  const p2 = await palette.newPage()
  await stubDashboardApi(p2, {
    slots, theme, folders: [],
    localStorageEntries: { 'mc-session-stale-collapse-ms': '0' },
    extra: async (path, route) => {
      if (path === '/api/sessions/search') { await json(route, SEARCH); return true }
      if (path === '/api/sessions') { await json(route, { sessions: history, has_more: false }); return true }
      if (path !== '/api/config/kirocrew' || route.request().method() !== 'GET') return false
      await json(route, { ...KIROCREW_CONFIG_FIXTURE, dashboard: { ...(KIROCREW_CONFIG_FIXTURE.dashboard || {}), command_bar_enabled: false } })
      return true
    },
  })
  logPageProblems(p2)
  await p2.goto(base + '/chat', { waitUntil: 'domcontentloaded' })
  await p2.getByPlaceholder(/search sessions/i).waitFor({ timeout: 15000 })
  await p2.keyboard.press('Control+k')
  const input = p2.getByRole('textbox', { name: 'Search everywhere' })
  await input.waitFor({ timeout: 8000 })
  // A scope prefix then Tab enters the Sessions tab, as the palette's own hint says.
  await input.fill('sess')
  await p2.keyboard.press('Tab')
  await input.fill('rollback')
  const paletteRow = p2.getByRole('option').filter({ hasText: 'Why did Tuesday go wrong' })
  await expectText(paletteRow.getByTestId('palette-result-badge'), 'Related', `${theme}: palette badge`)
  const paletteBadges = p2.getByTestId('palette-result-badge')
  if (await paletteBadges.count() !== 2) throw new Error(`${theme}: palette shows ${await paletteBadges.count()} Related chips, expected 2`)
  if (await p2.getByTestId('command-bar-result-badge').count()) throw new Error(`${theme}: the command bar opened, not the palette`)
  await shot(p2, `${theme}-05-command-palette`)
  await palette.close()
}

async function run() {
  const { srv, base } = await serveDist()
  const browser = await chromium.launch()
  try {
    for (const theme of ['dark', 'light']) {
      console.log(`Capturing (${theme})...`)
      await captureTheme(browser, base, theme)
    }
  } finally {
    await browser.close()
    srv.close()
  }
  console.log(`Done. Frames in ${OUT}`)
}

run().catch(err => { console.error(err); process.exit(1) })
