/**
 * Screenshot harness for Issue Radar's page when its repository list cannot be
 * read (KiroCrewCaptain/kirocrew-app-issue-radar#19).
 *
 * Serves the REAL built SPA (website/dist) gateway-free: every /api/** answer
 * comes from the shared fixture router, and the app's `/repos` read is answered
 * per scene. Build the dist from the tree you want to photograph first:
 * serve-dist serves whatever is on disk.
 *
 * Scenes:
 *   <prefix>-repos-503.png    `/repos` answers 503 and nothing is cached: the
 *                             page must say the read failed, not show the
 *                             first-run welcome
 *   <prefix>-first-run.png    `/repos` loads an empty list: the welcome still
 *                             shows
 *
 * Usage: node scripts/capture-issue-radar-repos-load-failure.mjs <outDir> <prefix>
 */
import { chromium } from 'playwright'
import { mkdirSync } from 'node:fs'
import { chromiumExecutable } from './lib/chromium-executable.mjs'
import { serveDist } from './lib/serve-dist.mjs'
import { installApiFixtures, json, logPageFailures } from './lib/api-fixtures.mjs'

const OUT = process.argv[2] || '../temp-screenshots/issue-radar-repos-load-failure'
const PREFIX = process.argv[3] || 'after'
mkdirSync(OUT, { recursive: true })

const SCENES = {
  'repos-503': route => json(route, { error: 'Issue Radar backend unavailable (503)' }, 503),
  'first-run': route => json(route, { repos: [] }),
}

async function shootScene(browser, base, scene) {
  const context = await browser.newContext({ viewport: { width: 1300, height: 800 } })
  const page = await context.newPage()
  await installApiFixtures(page)
  // The starred-bots dock reads this; unanswered, it shows a load-failed toast.
  await page.route('**/v1/crew/owner/bots', route => json(route, { members: [], default_agent: 'kirocrew' }))
  // Registered after the fixture router, so it is consulted first.
  await page.route('**/api/apps/issue-radar/repos', SCENES[scene])
  logPageFailures(page)
  await page.addInitScript(() => {
    localStorage.setItem('mc-onboarded', '1')
    localStorage.setItem('mc-lang', 'en')
    localStorage.removeItem('kc:issue-radar:active-repo')
  })
  await page.goto(`${base}/issue-radar`, { waitUntil: 'domcontentloaded' })
  // Whichever the page settles on: the failure notice, or the welcome's Next
  // button. The host's query client may retry the failed read first.
  await page.getByText('unavailable (503)').or(page.getByRole('button', { name: 'Next' }))
    .first().waitFor({ state: 'visible', timeout: 30000 })
  const out = `${OUT}/${PREFIX}-${scene}.png`
  await page.screenshot({ path: out })
  console.log('wrote', out)
  await context.close()
}

const { srv, base } = await serveDist()
const browser = await chromium.launch({ executablePath: chromiumExecutable() })
for (const scene of Object.keys(SCENES)) await shootScene(browser, base, scene)
await browser.close()
srv.close()
