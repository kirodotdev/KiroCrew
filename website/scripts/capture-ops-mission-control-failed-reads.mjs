/**
 * Screenshot harness for KiroCrewCaptain/kirocrew-app-ops-mission-control#15: the
 * Ops Mission Control page when its own board read (`GET /state`) and ledger read
 * (`GET /ledger`) both fail with no earlier answer.
 *
 * The frame has to show each read's error on the Board and Knowledge ledger cards,
 * and none of the empty copy ("No incidents claimed", "Nothing is firing", the
 * empty-ledger line) that tells an on-call person the shift is quiet. Pointed at a
 * build of the base (`--expect empty`) it must show that empty copy instead, so a
 * before frame of the wrong state fails rather than ships.
 *
 * Runs the REAL built SPA behind the shared loopback static server with every
 * /api/** call answered from fixtures: no gateway, no dashboard token.
 *
 * Usage: node scripts/capture-ops-mission-control-failed-reads.mjs [outDir] [--dist <dir>] [--expect error|empty] [--name <prefix>]
 */
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { chromium } from 'playwright'
import { serveDist } from './lib/serve-dist.mjs'
import { json, handleBootRoute } from './lib/boot-api.mjs'

const args = process.argv.slice(2)
const flag = (name, fallback) => {
  const i = args.indexOf(name)
  return i >= 0 ? args[i + 1] : fallback
}
const OUT = args[0] && !args[0].startsWith('--') ? args[0] : '../temp-screenshots/ops-mission-control-failed-reads'
const DIST = flag('--dist', undefined)
const EXPECT = flag('--expect', 'error')
const NAME = flag('--name', EXPECT === 'error' ? 'after' : 'before')
if (!['error', 'empty'].includes(EXPECT)) throw new Error(`--expect must be error or empty, got ${EXPECT}`)
mkdirSync(OUT, { recursive: true })

const APP = '/api/apps/ops-mission-control'
const STATE_ERROR = 'state backend unavailable'
const LEDGER_ERROR = 'ledger backend unavailable'

const { srv, base } = await serveDist(DIST)
const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 1 })
const page = await context.newPage()
await page.routeWebSocket(/\/api\/ws/, () => {})
const scene = { theme: 'dark' }
await page.route('**/api/**', async route => {
  const path = new URL(route.request().url()).pathname
  if (path === APP) return json(route, { name: 'ops-mission-control', enabled: true })
  if (path === `${APP}/state`) return json(route, { error: STATE_ERROR }, 503)
  if (path === `${APP}/ledger`) return json(route, { error: LEDGER_ERROR }, 503)
  if (path === `${APP}/incidents`) return json(route, { incidents: [] })
  if (path === `${APP}/providers`) return json(route, { providers: [] })
  if (path.startsWith(`${APP}/`)) return json(route, {})
  return handleBootRoute(route, path, { project: '/srv/demo', theme: scene.theme })
})
// The sidebar's starred-bots roster is read outside /api; an empty roster keeps its
// own load error off the frame.
await page.route('**/v1/crew/owner/bots', route => json(route, { members: [] }))
page.on('pageerror', err => console.log('PAGEERROR:', String(err).slice(0, 300)))

async function shoot(theme) {
  scene.theme = theme
  await page.addInitScript(t => {
    localStorage.clear()
    localStorage.setItem('mc-theme', t)
    localStorage.setItem('mc-onboarded', '1')
    localStorage.setItem('mc-privacy-notice-v1', '1')
  }, theme)
  await page.goto(base + '/ops-mission-control', { waitUntil: 'domcontentloaded' })
  const board = page.getByText('Knowledge ledger', { exact: false }).first()
  await board.waitFor({ state: 'visible', timeout: 40000 })
  const settledOn = EXPECT === 'error'
    ? [page.getByText(STATE_ERROR).first(), page.getByText(LEDGER_ERROR).first()]
    : [page.getByText('No incidents claimed').first(), page.getByText(/^Empty\. Each investigation/).first()]
  for (const marker of settledOn) await marker.waitFor({ state: 'visible', timeout: 40000 })
  const facts = {
    stateError: await page.getByText(STATE_ERROR).count(),
    ledgerError: await page.getByText(LEDGER_ERROR).count(),
    noIncidentsClaimed: await page.getByText('No incidents claimed').count(),
    nothingFiring: await page.getByText('Nothing is firing').count(),
    emptyLedger: await page.getByText(/^Empty\. Each investigation/).count(),
  }
  console.log(theme.toUpperCase(), JSON.stringify(facts))
  const ok = EXPECT === 'error'
    ? facts.stateError === 1 && facts.ledgerError === 1 && facts.noIncidentsClaimed === 0
      && facts.nothingFiring === 0 && facts.emptyLedger === 0
    : facts.stateError === 0 && facts.ledgerError === 0 && facts.noIncidentsClaimed === 1 && facts.emptyLedger === 1
  if (!ok) throw new Error(`frame does not show the ${EXPECT} state: ${JSON.stringify(facts)}`)
  const file = join(OUT, `ops-mission-control-failed-reads-${NAME}-${theme}.png`)
  await page.screenshot({ path: file, fullPage: true })
  console.log('SHOT', file)
}

try {
  await shoot('dark')
  await shoot('light')
} finally {
  await context.close()
  await browser.close()
  srv.close()
}
