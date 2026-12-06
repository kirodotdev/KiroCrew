/**
 * Screenshot harness for KiroCrewCaptain/kirocrew-app-ops-mission-control#18: the
 * Ops Mission Control Board after Poll & claim, when one source answered with an
 * error and the cycle found nothing to claim.
 *
 * The after frame has to show the notice naming the source that did not answer
 * under "Polled 0 firing signals; nothing new to claim." Pointed at a build of the
 * base (`--expect quiet`) it must show that line with no notice, so a before frame
 * of the wrong state fails rather than ships.
 *
 * Runs the REAL built SPA behind the shared loopback static server with every
 * /api/** call answered from fixtures: no gateway, no dashboard token.
 *
 * Usage: node scripts/capture-ops-mission-control-poll-claim-errors.mjs [outDir] [--dist <dir>] [--expect named|quiet] [--name <prefix>]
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
const OUT = args[0] && !args[0].startsWith('--') ? args[0] : '../temp-screenshots/ops-mission-control-poll-claim-errors'
const DIST = flag('--dist', undefined)
const EXPECT = flag('--expect', 'named')
const NAME = flag('--name', EXPECT === 'named' ? 'after' : 'before')
if (!['named', 'quiet'].includes(EXPECT)) throw new Error(`--expect must be named or quiet, got ${EXPECT}`)
mkdirSync(OUT, { recursive: true })

const APP = '/api/apps/ops-mission-control'
const SUMMARY = 'Polled 0 firing signals; nothing new to claim.'
const NOTICE = 'CloudWatch did not answer this poll.'

const provider = (id, display_name) => ({
  id,
  display_name,
  roles: ['signal'],
  configured: true,
  config_fields: [],
  secret_fields: [],
  detail: '',
  config: {},
  secrets: {},
})
const BOARD = {
  incidents: [],
  counts: {},
  providers: [provider('cloudwatch', 'CloudWatch')],
  rotation: { on_shift: true, who: '', until: '', unknown: false, roster: null },
  ledger: { total: 0, proven: 0, demoted: 0 },
  webhook_queue: 0,
}
const DISPATCH = {
  claimed: [],
  released: [],
  polled: 0,
  unclaimed_remaining: 0,
  errors: { cloudwatch: 'ExpiredToken: the security token is expired' },
  changed: false,
  skipped_reason: '',
  briefs: {},
  suppressed: 0,
  verifications: {},
}

const { srv, base } = await serveDist(DIST)
const browser = await chromium.launch()
const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 1 })
const page = await context.newPage()
await page.routeWebSocket(/\/api\/ws/, () => {})
const scene = { theme: 'dark' }
await page.route('**/api/**', async route => {
  const path = new URL(route.request().url()).pathname
  if (path === APP) return json(route, { name: 'ops-mission-control', enabled: true })
  if (path === `${APP}/state`) return json(route, BOARD)
  if (path === `${APP}/ledger`) return json(route, { entries: [], stats: { total: 0, proven: 0, demoted: 0 } })
  if (path === `${APP}/incidents`) return json(route, { incidents: [], total: 0, truncated: false })
  if (path === `${APP}/providers`) return json(route, { providers: BOARD.providers })
  if (path === `${APP}/dispatch`) return json(route, DISPATCH)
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
  const button = page.getByRole('button', { name: 'Poll & claim' })
  await button.waitFor({ state: 'visible', timeout: 40000 })
  await button.click()
  await page.getByText(SUMMARY).first().waitFor({ state: 'visible', timeout: 40000 })
  if (EXPECT === 'named') await page.getByText(NOTICE).first().waitFor({ state: 'visible', timeout: 40000 })
  const facts = {
    summary: await page.getByText(SUMMARY).count(),
    notice: await page.getByText(NOTICE).count(),
  }
  console.log(theme.toUpperCase(), JSON.stringify(facts))
  const ok = EXPECT === 'named'
    ? facts.summary === 1 && facts.notice === 1
    : facts.summary === 1 && facts.notice === 0
  if (!ok) throw new Error(`frame does not show the ${EXPECT} state: ${JSON.stringify(facts)}`)
  const file = join(OUT, `ops-mission-control-poll-claim-errors-${NAME}-${theme}.png`)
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
