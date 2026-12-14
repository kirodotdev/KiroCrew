/**
 * Screenshot harness for the auto-improvement Discuss buttons when the chat cannot
 * be started (KiroCrewCaptain/kirocrew-app-auto-improvement#57).
 *
 * The chat folder list answers 503, so every Discuss press fails before a slot is
 * made. Three frames: the page after a press on the ruler card's Discuss and on the
 * pull request row's Discuss (each failure names its reason beside the button that
 * was pressed, with a ✕ to dismiss it; on main the page shows nothing); a finding
 * row's Discuss failing under that row; and the pull request row after its notice's
 * ✕ is pressed, back at its normal height.
 *
 * Runs the REAL built SPA behind the shared loopback static server with every
 * /api/** call answered from fixtures: no gateway, no dashboard token.
 *
 * Usage: node scripts/capture-auto-improvement-discuss-failure.mjs [outDir] [distDir]
 */
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { chromium } from 'playwright'
import { DEFAULT_DIST, serveDist } from './lib/serve-dist.mjs'
import { json, logPageProblems, stubDashboardApi } from './lib/stub-dashboard-api.mjs'
import { chromiumExecutable } from './lib/chromium-executable.mjs'

const OUT = process.argv[2] || '../temp-screenshots/auto-improvement-discuss-failure'
const DIST = process.argv[3] || DEFAULT_DIST
mkdirSync(OUT, { recursive: true })

const API = '/api/apps/auto-improvement'
const FINDINGS = [
  { fp: 'f1', kind: 'bug', target: 'src/cache.py::get', status: 'filed', pr: 'https://github.com/zzq/fabric/pull/9' },
  { fp: 'f2', kind: 'perf', target: 'src/index.py::scan', status: 'filed' },
]
const APP = { name: 'auto-improvement', displayName: 'Auto-Improvement', installed: true, enabled: true, version: '1.0.0', origin: 'builtin' }
const REFUSAL = { error: 'chat folders are unavailable right now', code: 'service_unavailable' }

async function extra(path, route) {
  if (path === '/api/apps') return json(route, [APP]), true
  if (path === `/api/apps/${APP.name}`) return json(route, APP), true
  if (path === '/api/chat/folders') return json(route, REFUSAL, 503), true
  if (path.startsWith(`${API}/sessions/`)) return json(route, { session: null }), true
  if (path === `${API}/pr-status`) {
    return json(route, { ok: true, url: FINDINGS[0].pr, number: 9, title: 'Tune the cache', verdict: 'READY', checks: { label: '12/12 green' } }), true
  }
  if (path === `${API}/findings`) return json(route, { findings: FINDINGS }), true
  if (path === `${API}/ruler`) return json(route, { status: 'calibrated', primary: { label: 'p95 latency' }, noiseBand: { value: 3, unit: '%' } }), true
  if (path === `${API}/config`) {
    return json(route, { target_display: 'zzq/fabric', target_url: 'https://github.com/zzq/fabric', branch: 'origin/main' }), true
  }
  if (path.startsWith(API)) return json(route, {}), true
  return false
}

const { srv, base } = await serveDist(DIST)
const browser = await chromium.launch({ executablePath: chromiumExecutable() })
try {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 1 })
  logPageProblems(page)
  await stubDashboardApi(page, { theme: 'dark', extra })
  await page.goto(`${base}/auto-improvement`, { waitUntil: 'domcontentloaded' })
  // The folder name comes from /config and the buttons from /ruler and /pr-status:
  // wait for each by what it renders, never by elapsed time.
  await page.getByText('zzq/fabric', { exact: true }).first().waitFor({ state: 'visible', timeout: 40000 })
  await page.getByText(/p95 latency/).waitFor({ state: 'visible', timeout: 20000 })
  const prDiscuss = page.getByRole('button', { name: 'Discuss this pull request' })
  await prDiscuss.waitFor({ state: 'visible', timeout: 20000 })
  const prRow = prDiscuss.locator('xpath=ancestor::tr[1]')
  // The row's height before any notice, so the dismissed frame can be compared to it.
  const prRowHeightBeforePress = (await prRow.boundingBox())?.height ?? null
  await page.getByRole('button', { name: 'Discuss the ruler' }).click()
  await prDiscuss.click()
  // The fixed page shows the reason twice (ruler card, pull request row). The page
  // on main shows nothing, so on main this wait ends at its ceiling and the frame
  // records the silent page.
  const notices = page.getByText(REFUSAL.error)
  await notices.nth(1).waitFor({ state: 'visible', timeout: 15000 }).catch(() => {})
  const facts = { notices: await notices.count() }
  await page.screenshot({ path: join(OUT, 'discuss-failure.png'), fullPage: true })
  // A finding row's Discuss: the shared hook's failure moves from the ruler card to
  // under the pressed row.
  const finding = page.getByRole('button', { name: 'Discuss this finding' }).last()
  await finding.click()
  const row = finding.locator('xpath=ancestor::li[1]')
  await row.getByText(REFUSAL.error).waitFor({ state: 'visible', timeout: 15000 }).catch(() => {})
  facts.findingRowNotices = await row.getByText(REFUSAL.error).count()
  await row.scrollIntoViewIfNeeded()
  await page.screenshot({ path: join(OUT, 'discuss-failure-finding.png'), fullPage: true })
  // Press ✕ on the pull request row's inline notice: the row goes back to its normal
  // height with no notice.
  // This frame needs the row's notice, so a missing one fails the run here.
  await prRow.getByText(REFUSAL.error).waitFor({ state: 'visible', timeout: 15000 })
  facts.prRowHeightBeforePress = prRowHeightBeforePress
  facts.prRowHeightWithNotice = (await prRow.boundingBox())?.height ?? null
  await prRow.getByRole('button', { name: 'Dismiss', exact: true }).click()
  await prRow.getByText(REFUSAL.error).waitFor({ state: 'detached', timeout: 15000 })
  facts.prRowHeightAfterDismiss = (await prRow.boundingBox())?.height ?? null
  await prRow.scrollIntoViewIfNeeded()
  await page.screenshot({ path: join(OUT, 'discuss-failure-dismissed.png'), fullPage: true })
  console.log(JSON.stringify(facts))
} finally {
  await browser.close()
  srv.close()
}
