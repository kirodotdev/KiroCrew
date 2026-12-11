/**
 * Screenshot harness for Settings > Remote Crew INSIDE an embedded pane (the
 * full dashboard framed by a host window, as a remote Crew's pane is).
 *
 * Two frames, dark and light, of the whole pane with the Remote Crew tab open.
 * The host page is served from the same static server and frames the
 * dashboard, so `isEmbeddedPane()` is true (`window.self !== window.top`). The
 * desktop bridge (`window.relayCrewAPI`) is stubbed; every /api/** call is
 * answered from fixtures, with made-up names. The relay list answers two Crews,
 * so a build that still reads the list inside a pane shows the Shared Crews
 * cards, and one that does not shows the page without them.
 *
 * Usage: npm run build && node scripts/capture-44956-shared-crews-embedded.mjs [outDir] [distDir] [--expect-cards]
 * `--expect-cards` is the base build's expectation (the pane still reads the list
 * and shows the cards); without it the run fails unless the pane read nothing.
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { serveDist, DEFAULT_DIST } from './lib/serve-dist.mjs'
import { logPageProblems, stubDashboardApi } from './lib/stub-dashboard-api.mjs'

const args = process.argv.slice(2).filter(a => a !== '--expect-cards')
const EXPECT_CARDS = process.argv.includes('--expect-cards')
const OUT = args[0] || '../temp-screenshots/shared-crews-embedded'
const DIST = args[1] || DEFAULT_DIST
mkdirSync(OUT, { recursive: true })

let failures = 0
const fail = (msg) => { console.error(`FAIL: ${msg}`); failures++ }

const SSO = { state: 'ok', seconds_remaining: 72000, expires_at: null, reason: 'valid' }
const CREWS = [
  { endpointId: 'ep-1', name: 'Platform team', crewType: 'TEAM', presence: 'CONNECTED', relayConnectionStatus: 'CONNECTED', crewUrl: 'https://ep-1.relay.example', lastSeenAt: null },
  { endpointId: 'ep-2', name: 'Data pipeline', crewType: 'TEAM', presence: 'GONE', relayConnectionStatus: 'DISCONNECTED', crewUrl: 'https://ep-2.relay.example', lastSeenAt: null },
]
const json = (status, body) => ({ status, contentType: 'application/json', body: JSON.stringify(body) })

const { srv, base } = await serveDist(DIST)
const browser = await chromium.launch()
const HOST_PATH = '/__pane-host.html'
const hostHtml = `<!doctype html><html><body style="margin:0;background:#111">
<iframe data-testid="pane" src="${base}/settings?tab=instances" style="border:0;width:1200px;height:1000px"></iframe>
</body></html>`

for (const theme of ['dark', 'light']) {
  const context = await browser.newContext({ viewport: { width: 1200, height: 1000 }, deviceScaleFactor: 2, colorScheme: theme })
  const page = await context.newPage()
  await page.addInitScript(() => {
    window.relayCrewAPI = { open: async () => ({ ok: true }) }
  })
  await page.route(`${base}${HOST_PATH}`, route => route.fulfill({ status: 200, contentType: 'text/html', body: hostHtml }))
  let listReads = 0
  await stubDashboardApi(page, {
    theme,
    extra: async (path, route) => {
      if (path === '/api/relay-viewer/crews') { listReads++; await route.fulfill(json(200, { crews: CREWS })); return true }
      if (path === '/api/instances') { await route.fulfill(json(200, { active: true, instances: [], warm_set_cap: 5, sso: SSO })); return true }
      if (path === '/api/cloud/launch') { await route.fulfill(json(200, { jobs: [] })); return true }
      if (path.startsWith('/api/cloud/')) { await route.fulfill(json(200, {})); return true }
      return false
    },
  })
  logPageProblems(page)
  await page.goto(`${base}${HOST_PATH}`, { waitUntil: 'domcontentloaded' })
  const pane = page.frameLocator('[data-testid="pane"]')
  // The tab body is up once its Settings section (present in every state) has rendered.
  await pane.getByText('Auto-connect crews').waitFor({ timeout: 20000 })
  if (EXPECT_CARDS) await pane.getByTestId('shared-crews-card').waitFor({ timeout: 20000 })
  else await page.waitForTimeout(500)
  const cards = await pane.getByTestId('shared-crews-card').count()
  console.log(`${theme}: shared-crews-card count=${cards}, list reads=${listReads}`)
  if (EXPECT_CARDS ? cards !== 1 || listReads < 1 : cards !== 0 || listReads !== 0) {
    fail(`${theme}: expected ${EXPECT_CARDS ? 'the cards and a list read' : 'no cards and no list read'} inside the pane`)
  }
  await page.locator('[data-testid="pane"]').screenshot({ path: `${OUT}/${theme}.png` })
  console.log(`wrote ${theme}.png`)
  await context.close()
}

await browser.close()
srv.close()
if (failures) {
  console.error(`${failures} check(s) failed`)
  process.exit(1)
}
