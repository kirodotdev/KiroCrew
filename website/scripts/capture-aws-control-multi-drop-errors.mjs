/**
 * The aws-control Files pane after ONE drop of several files where more than one
 * fails, for the upload strip under the listing.
 *
 * Serves a built SPA (website/dist by default) with every /api/** call answered
 * from fixtures: no gateway, no dashboard token, no real AWS. The drop carries
 * three files: one name the drive refuses (`Résumé.md`) and two whose upload the
 * stubbed backend answers 502. Before the fix the strip names only the last
 * failure; after it, all three.
 *
 *   multi-drop-errors.png   the Files pane with the strip after the drop
 *
 * Usage: node scripts/capture-aws-control-multi-drop-errors.mjs <outDir> [distDir]
 *   A before/after pair runs it twice, once per build.
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'

import { serveDist } from './lib/serve-dist.mjs'
import { chromiumExecutable } from './lib/chromium-executable.mjs'
import { json, stubDashboardApi, logPageProblems } from './lib/stub-dashboard-api.mjs'

const OUT = process.argv[2] || 'temp-screenshots/aws-control-multi-drop-errors'
const DIST = process.argv[3]
mkdirSync(OUT, { recursive: true })

const ACC = '444455556666'
const APP = '/api/apps/aws-control'
const PROFILE = 'home'
const REGION = 'eu-west-1'
const DROPPED = ['Résumé.md', 'trip-plan.md', 'recipes.md']
/** The first name is refused before any request; the other two reach the upload route. */
const UPLOADS_EXPECTED = DROPPED.length - 1
let uploadsAnswered = 0

const grant = { account: ACC, region: REGION, profile: PROFILE, granted_at: '2026-10-01T08:00:00Z' }
const consentFor = (service) => ({
  service, granted: true, grant, account: ACC, region: REGION, profile: PROFILE,
  serviceLabel: service === 's3' ? 'Amazon S3' : 'AWS Cost Explorer',
  credentialSource: `profile ${PROFILE}`, identityResolved: true, identityDetail: '', reason: '',
  revokedOnAccountChange: false,
})
const accounts = {
  generatedAt: '2026-10-01T08:00:00Z',
  totals: { accounts: 1, profiles: 1, profilesHealthy: 1 },
  accounts: [{
    account: ACC, name: PROFILE, health: 'ok',
    summary: { storage: null, sites: null, tasks: null, costMonthToDate: null },
    profiles: [{ name: PROFILE, region: REGION, kind: 'other', identityOk: true, account: ACC, detail: '', default: true }],
  }],
}
const sectionUsage = (objects, bytes) => ({ objects, bytes })
const drive = {
  exists: true, bucket: `kirocrew-drive-${ACC}`, region: REGION,
  usage: {
    objects: 3, bytes: 9000,
    sections: { drive: sectionUsage(2, 6000), library: sectionUsage(0, 0), backup: sectionUsage(1, 3000) },
  },
}
const listing = {
  folders: ['trips'],
  files: [{ key: 'packing-list.md', size: 2048, modified: '2026-09-28T10:00:00Z' }],
}

/** aws-control routes; anything else falls through to the shared boot stub. */
const appRoutes = async (_path, route) => {
  const url = new URL(route.request().url())
  const p = url.pathname
  if (p === '/api/aws/consent') return json(route, consentFor(url.searchParams.get('service') || 's3')), true
  if (!p.startsWith(APP)) return false
  const sub = p.slice(APP.length)
  if (sub === '/accounts') return json(route, accounts), true
  if (sub === '/profiles/available') return json(route, { profiles: [], registeredCount: 1, max: 10, supported: true }), true
  if (sub === `/drive/${ACC}`) return json(route, drive), true
  if (sub === `/drive/${ACC}/list`) return json(route, listing), true
  if (sub === `/drive/${ACC}/upload`) {
    await json(route, { error: 'SlowDown: please reduce your request rate', code: 'aws_call_failed' }, 502)
    uploadsAnswered += 1
    return true
  }
  if (sub === `/library/${ACC}`) return json(route, { artifacts: [] }), true
  if (sub === `/backup/${ACC}`) return json(route, { nightly: false, runs: {}, remote: { snapshot: [], sessions: [] } }), true
  if (sub === '/shares') return json(route, { shares: [], checked: true }), true
  return false
}

const { srv, base } = await serveDist(DIST)
const browser = await chromium.launch({ executablePath: chromiumExecutable() })
const page = await (await browser.newContext({ viewport: { width: 1280, height: 860 }, deviceScaleFactor: 2 })).newPage()
logPageProblems(page)
await stubDashboardApi(page, { slots: [], theme: 'dark', extra: appRoutes })

await page.goto(`${base}/aws-control/files`, { waitUntil: 'domcontentloaded' })
await page.getByTestId('drive-section').waitFor({ timeout: 20_000 })

// A real DataTransfer carrying real File objects, so the page's own drop
// handler reads `dataTransfer.files` exactly as it does for an OS drag.
await page.evaluate((names) => {
  const dt = new DataTransfer()
  for (const name of names) dt.items.add(new File(['# notes'], name, { type: 'text/markdown' }))
  const target = document.querySelector('[data-testid="drive-section"]')
  for (const type of ['dragenter', 'dragover', 'drop']) {
    target.dispatchEvent(new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt }))
  }
}, DROPPED)

const strip = page.getByTestId('drive-upload-error')
await strip.waitFor({ timeout: 20_000 })
// Every upload reply must have landed before the frame is taken, whichever
// order they come back in; then one paint for the last error to render.
for (let i = 0; uploadsAnswered < UPLOADS_EXPECTED && i < 100; i++) await page.waitForTimeout(200)
if (uploadsAnswered < UPLOADS_EXPECTED) throw new Error(`only ${uploadsAnswered} of ${UPLOADS_EXPECTED} uploads were answered`)
await page.waitForTimeout(500)
const text = (await strip.textContent()) ?? ''
const named = DROPPED.filter((name) => text.includes(name))
console.log(`strip names ${named.length} of ${DROPPED.length}: ${named.join(', ')}`)
await page.screenshot({ path: join(OUT, 'multi-drop-errors.png') })
console.log('captured multi-drop-errors.png')

await browser.close()
srv.close()
