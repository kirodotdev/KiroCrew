/**
 * Screenshot harness for the Auto Improvement setup panel while a run is stopping.
 *
 * Runs the REAL built SPA behind `serveDist` with every /api/** call answered
 * from fixtures. No gateway, no dashboard auth, no model. GET /run answers
 * `stopping`, the status the run supervisor reports after Stop until the current
 * candidate finishes, so the shot shows what the panel offers in that window.
 *
 * Usage: node scripts/capture-auto-improvement-stopping.mjs [outDir] [prefix] [--dist=path]
 *   Build main's dist and this branch's dist, then run once per dist with
 *   prefix `before` and `after`.
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { chromiumExecutable } from './lib/chromium-executable.mjs'
import { serveDist, DEFAULT_DIST } from './lib/serve-dist.mjs'
import { installApiFixtures, json, logPageFailures } from './lib/api-fixtures.mjs'

const args = process.argv.slice(2)
const positional = args.filter(a => !a.startsWith('--'))
const OUT = positional[0] || '../temp-screenshots/auto-improvement-stopping'
const PREFIX = positional[1] || 'after'
const DIST = (args.find(a => a.startsWith('--dist=')) || '').slice('--dist='.length) || DEFAULT_DIST
mkdirSync(OUT, { recursive: true })

const API = '**/api/apps/auto-improvement'
const CONFIG = { clone: { path: '/srv/work/clone' }, target_display: 'owner/repo', branch: 'main', directCommit: false }
const RUN = {
  status: 'stopping', cycle: 2, kept: 1, drafted: 1,
  activity: [{ t: 1785469717, stage: 'measure', cycle: 2 }],
}

const { srv, base } = await serveDist(DIST)
const browser = await chromium.launch({ executablePath: chromiumExecutable() })
const context = await browser.newContext({ viewport: { width: 1300, height: 900 } })
const page = await context.newPage()
await installApiFixtures(page)
await page.route('**/v1/crew/owner/bots', route => json(route, { members: [], default_agent: 'kirocrew' }))
// Registered after the fixture router, so these are consulted first.
await page.route(`${API}/config`, route => json(route, CONFIG))
await page.route(`${API}/run`, route => json(route, RUN))
await page.route(`${API}/branches`, route => json(route, { branches: ['main'] }))
await page.route(`${API}/ruler`, route => json(route, { status: 'none' }))
await page.route(`${API}/findings`, route => json(route, { findings: [] }))
logPageFailures(page)
await page.addInitScript(() => {
  localStorage.setItem('mc-onboarded', '1')
  localStorage.setItem('mc-lang', 'en')
})
await page.goto(`${base}/auto-improvement`, { waitUntil: 'domcontentloaded' })
// Before the fix the panel offers Start run; after it, the stopping button. Either proves the card rendered.
await page.getByRole('button', { name: /^(Start run|Stopping…)$/ }).first().waitFor({ state: 'visible', timeout: 30000 })
const out = `${OUT}/${PREFIX}-stopping.png`
await page.screenshot({ path: out })
console.log('wrote', out)
await context.close()
await browser.close()
srv.close()
